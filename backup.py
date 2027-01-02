#!/usr/bin/env python3
"""
backup.py: the DB backup bundle and its restore (design §11.1, §11.3; phase 5c step B1 of
docs/phase5c_plan.md).

A bundle is one file, afclaude-backup-<install_id[:8]>-<utc, ms>.tar.gz (afclaude-move-... for kind "move"), with
the members below (and, with `create --with-wal-archive`, the WAL archive's files as `wal-archive/...` members, each in
the manifest's files):

  - manifest.json: format + format_version (2; version 1, which every daily bundle made before phase 5c B6 has, is
    still read), install_id and install_epoch, app_version, schema_version, created_at, kind ("backup", or "move": the
    bundle of a move to another server, phase 5c B6), row_counts (every table except sqlite_*, Litestream's _litestream_*
    and virtual tables, whose rows live in their shadow tables), files {name: {sha256, size}},
    master_key (null when the DB has no master_key_check; else {key_id, member, sha256, size} and the member
    `keys/master.key`: the key as the install stores it, so a restore on another server starts: a DB restored without
    its key refuses to start, masterkey.find_key; version 2 only) and wal_archive (null, or {files, bytes,
    oldest_restorable, newest, kept} of the WAL archive's members, B5; `kept`: [{name, files, bytes, oldest, newest}] of
    the kept lineages (`wal-archive.before|restored|moved-<utc>`, the history before a rollback, a restore or a move)
    whose newest moment is still inside db_wal_retention_days, B6; each a member group of its own name);
  - files/<sha256>.<ext>: the files sent in the dashboard that the database names (D-733). A move or export bundle
    holds them; a daily bundle only names them (`beside` in the manifest), each is stored once in files/ beside the
    bundles and stays while any bundle there names it (clean_store). Such a bundle has format_version 4 (5 with a
    Claude part), so that older code refuses it instead of restoring without the files.
  - GUIDE.md and claude/config/..., claude/root/...: only in an export bundle (kind "export", format version 3, phase 5d
    X4: export.py): the Claude data of the install (config dir and working root files) and the generated reinstate
    guide, each in the manifest's files with its sha256, size and mtime, described by the manifest's `claude` section
    (null in every other bundle; the key exists from format 3 on);
  - db/afclaude.db: a consistent snapshot of the database. It is taken with SQLite's online backup
    API in one step (one read transaction) from a read-only connection, so `create` never writes to
    the source; the copy is then checked (integrity_check), VACUUMed when over a tenth of it is free and
    switched to a rollback journal, so the member is one self-contained file. (Not VACUUM INTO: the host's
    SQLite is 3.26.) Every copy is written in small steps (WRITE_STEP), so that the live writers go on.

Fail fast (D-235): every check that fails raises BackupError and leaves nothing behind that looks
complete: `create` writes <name>.partial, verifies it like a restore would and only then renames it;
`restore` never overwrites a database and moves the restored file into place only after every check
and the audited install.restored action (install_epoch + 1, restored_from, and a paused install when
restore_starts_paused is on, D-173; always for a move bundle). A daily bundle is not encrypted (D-287): it holds the whole
database (and the master key), so it is written mode 0600. A move file with the Claude part, and an export on request, is
written inside the password envelope of bundle_crypt.py (`<name>.tar.gz.enc`, 5e E2, D-381): `verify` and `restore` find it
by its magic, need the password (a 0600 file, or typed at a terminal) and authenticate every chunk before reading a member. A restore also refuses to run while a service holds the
data folder's runner or web lock, and writes the bundle's master key to <into>/master.key (0600, never over an
existing file). A move bundle's archive is checked against the snapshot (same rows: row counts and content_digest)
because the move fenced the install first, so the carried history ends exactly at the moved state.

Scheduled backups (phase 5c B3, D-287; the runner's daily `backup` job, setting backup_time): `run_scheduled`
makes a bundle in backup_dir() (<data dir>/backups), verifies the finished file again, makes it read-only,
records it (action backup.record: create-only, actor runner:backup) and, for a scheduled run, prunes to the
setting backup_keep (action backup.prune: a separate actor, runner:backup_prune, after the new bundle
verified). The latest daily and the 2 latest weekly bundles are never deleted, whatever backup_keep says
(store.BACKUPS_SCHEMA: the table is write-once). A failure (no install_id, a failed verify, a full disk)
raises; the job's `daily_job` reports it (an alert and the "a backup failed" state, below; NOT a pause, D-350)
and every older bundle stays.

The "a backup failed" state (D-350: "a failed db backup should create a big red banner on top, but shouldnt stop
automation"): a failed `run` (scheduled or by hand), `prune` or `verify` of a bundle in the backup directory
alerts (failstop.fail with pause=False: log + alert, the runners go on) and sets the row of source `backup` in
backup_problems (problem_set: since, failures, cause disk|other). The next successful `run` clears it
(problem_clear), nothing to dismiss. Readers: the quickview page's banner (export_quickview.backup_block) and,
for release, the final dashboard (docs/dashboard_design/04_architecture.md); `problems()` is their one read. The
Litestream WAL archive check (5c B4) reports into the same table as source `wal_archive` (set_problem /
clear_problem with its own source and kind).

    python3 backup.py create --out DIR [--db PATH] [--with-wal-archive]   # -> the bundle path and its manifest (JSON)
    python3 backup.py create --out DIR --with-claude --no-credentials [--with-wal-archive] [--password-file FILE]
                       [--accept-selection D | --confirmed-selection F]   # a rehearsal's move file: no fence (move.py, 5e E6),
                                                                                  # marked as one: restore needs --accept-rehearsal
    python3 backup.py verify BUNDLE [--password-file FILE]      # every check of a restore, nothing written
    python3 backup.py restore BUNDLE --into DIR [--at MOMENT] [--password-file FILE] [--claude-into DIR | --working-root DIR]   # DIR/afclaude.db; DIR must not hold a database
    python3 backup.py rollback --at MOMENT [--dry-run] # the live database back to a moment (rollback.py, B5)
    python3 backup.py maintenance status|end           # the write fence a rollback holds (rollback.py)
    python3 backup.py create --move --out DIR --undo-history take|leave [--dry-run] [--force]
                       [--live-sessions-saved | --no-session-check]   # move this install: fence + move bundle (move.py, B6)
                       [--with-claude [--no-credentials]] [--password-file FILE] [--destination DIR]   # + the Claude part, protected (5e E2)
    python3 backup.py unfence --new-server-not-running   # undo an aborted move (move.py)
    python3 backup.py stamp [--db PATH]                # one-off: give an old database its install_id
    python3 backup.py run [--manual]                   # one scheduled-style backup now (--manual: tier manual, no prune)
    python3 backup.py prune [--keep N]                 # delete the recorded bundles past retention (never the floor)
    python3 backup.py list                             # the recorded bundles, newest first, with `protected`
    python3 backup.py wal-status                       # the WAL archive: size, oldest restorable moment, last gap
    (wal-run, wal-check: the runner's Litestream child and its check; wal_archive.py, phase 5c B4, D-175)
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import glob
import hashlib
import hmac
import io
import json
import mmap
import os
import pathlib
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import IO, Any, Callable, Iterator, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import bundle_crypt  # noqa: E402  (stdlib at import: `cryptography` is loaded when an envelope is made or opened)
import identity  # noqa: E402  (the default actor: who runs this)
import store  # noqa: E402
import failstop  # noqa: E402  (stdlib only at import: the alert + pause of a failed scheduled backup)

FORMAT = "afclaude-backup"
FORMAT_VERSION = 2                              # what `create` writes (B6: master key, kept lineages, kind move)
EXPORT_FORMAT_VERSION = 3                       # a bundle with a Claude part (5d X4 export; 5e E2 move --with-claude): format 2 + the `claude` manifest section and its members
# a bundle of a database with sent files (D-733): the format of the same bundle without them, plus two. Code from
# before it refuses the bundle by its version number instead of restoring the database without its files.
FILES_VERSIONS = {4: FORMAT_VERSION, 5: EXPORT_FORMAT_VERSION}
READ_VERSIONS = (1, 2, 3, 4, 5)                 # what verify and restore read
FILE_PREFIX = "files/"                          # manifest.files: the sent files
STORE = "files"                                 # beside daily bundles: every sent file once, by its hash
PART_PREFIX = ".part-"
LABEL_NAME_MAX = 60     # of a sent file's name, in a message that lists files (the banner's text has a limit)
USER_FILE_RE = re.compile(r"^files/[0-9a-f]{64}\.[a-z0-9]{1,5}$")
KINDS = ("backup", "move", "export")
MANIFEST = "manifest.json"
DB_MEMBER = "db/afclaude.db"
KEY_MEMBER = "keys/master.key"                  # the master key (format 2), as the file stores it: base64 + newline
KEY_FILE = "master.key"                         # where a restore writes it (masterkey.KEY_FILE)
KEY_MAX = 1024                                  # bytes: a key file is 45; anything larger is not one
MEMBERS = (MANIFEST, DB_MEMBER)                 # the members of every bundle; a WAL archive adds `wal-archive/...` (B5)
ARCHIVE_DIR = "wal-archive"                     # the WAL archive's directory name (wal_archive.ARCHIVE_SUBDIR) and member prefix
LINEAGE = r"wal-archive(\.(?:before|restored|moved)-[0-9]{8}T[0-9]{6}(?:[0-9]{3})?Z)?"   # the active archive or a kept one
LINEAGE_RE = re.compile(f"^{LINEAGE}$")
ARCHIVE_NAME_RE = re.compile(rf"^{LINEAGE}(/[A-Za-z0-9_][A-Za-z0-9._-]*)+$")      # a member of an archive: no `..`, no dot-file
CLAUDE_JSON_MEMBER = "claude/config/.claude.json"
GUIDE_MEMBER = "GUIDE.md"                       # the generated reinstate guide of an export bundle (export.guide)
CLAUDE_NAME_RE = re.compile(r"^claude/(config|root)(/[^/\x00]+)+$")    # a Claude data member; no `..`, no `.` segment (checked)
CLAUDE_KEYS = ("mode", "old_config_dir", "old_root", "credentials", "claude_version", "files", "excluded",
               "selection", "live_transcripts", "repos")
ARCHIVE_KEYS_V1 = ("files", "bytes", "oldest_restorable", "newest")
ARCHIVE_KEYS = ARCHIVE_KEYS_V1 + ("kept",)
KEPT_KEYS = ("name", "files", "bytes", "oldest", "newest")
KEY_ENTRY_KEYS = ("key_id", "member", "sha256", "size")
ARCHIVE_COPY_TRIES = 3                          # Litestream deletes files it compacted: a copy that meets one starts again
SUFFIX = ".tar.gz"
ENC_SUFFIX = ".enc"                 # the password envelope around the tar.gz (bundle_crypt, 5e E2): afclaude-move-....tar.gz.enc
DB_NAME = "afclaude.db"
MANIFEST_MAX = 16 * 1024 * 1024     # bytes: it lists every file: ~250 per WAL archive file, thousands of them after a few days (R1, 5e E5)
                                    # and per file of the Claude part; create refuses to write what a restore would not read
CHUNK = 1024 * 1024
# The copies go to the disk in steps of WRITE_STEP bytes with a rest of WRITE_REST times the step's own time. Forced out as a
# whole (hundreds of MB; a block volume may take 25 MB/s), they fill the disk's queue, and every commit on the live database
# waits behind them with the write lock held: on 1.1.2027 commits took up to 8 s beside a backup and the dispatcher
# gave up (store.BUSY_TIMEOUT); in steps 0.3 s, measured on a copy of 384 MB
WRITE_STEP = 4 * 1024 * 1024
WRITE_REST = 1.0
VACUUM_FREE = 0.1           # the snapshot is VACUUMed (written twice more) only when more of its pages than this are free
MANIFEST_KEYS = ("format", "format_version", "install_id", "install_epoch", "app_version", "schema_version",
                 "created_at", "kind", "row_counts", "files", "master_key", "wal_archive")


class BackupError(RuntimeError):
    """A backup, verify or restore that failed; nothing partial was left behind."""


class DiskSpaceError(BackupError):
    """Not enough free space for a backup (the owner can fix it: free disk space)."""


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _tables(conn: sqlite3.Connection) -> list[str]:
    """The ordinary tables: not sqlite_*, not Litestream's _litestream_* (it adds them to the live database, phase 5c
    B4), not virtual tables (their rows are in shadow tables)."""
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
        "AND name NOT LIKE '\\_litestream\\_%' ESCAPE '\\' "
        "AND COALESCE(sql, '') NOT LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name")]


def row_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """{table: rows} for every ordinary table (_tables)."""
    return {n: int(conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0]) for n in _tables(conn)}


def content_digest(conn: sqlite3.Connection) -> str:
    """sha256 over every ordinary table's name and rows (_tables), each table in rowid order (primary-key order for a
    WITHOUT ROWID table): equal rows give an equal digest, whatever file they are in (the move bundle's check that its
    archive ends at the snapshot, B6; row counts alone would miss an update)."""
    h = hashlib.sha256()
    for name in _tables(conn):
        h.update(f"table {name}\n".encode())
        try:
            cur = conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')
        except sqlite3.OperationalError:                 # WITHOUT ROWID: its primary key orders it
            pk = [r[1] for r in sorted((r for r in conn.execute(f'PRAGMA table_info("{name}")') if r[5]), key=lambda r: r[5])]
            cur = conn.execute(f'SELECT * FROM "{name}" ORDER BY ' + ", ".join(f'"{c}"' for c in pk))
        for row in cur:
            h.update(repr(tuple(row)).encode("utf-8", "surrogatepass"))
            h.update(b"\n")
    return h.hexdigest()


def _differing_tables(a: sqlite3.Connection, b: sqlite3.Connection) -> list[str]:
    """The tables whose rows differ between two databases (by count, else by content digest of the table)."""
    ca, cb = row_counts(a), row_counts(b)
    bad = sorted(t for t in set(ca) | set(cb) if ca.get(t) != cb.get(t))
    if bad:
        return bad
    return [] if content_digest(a) == content_digest(b) else ["(same row counts, different content)"]


def _check_integrity(conn: sqlite3.Connection, what: str) -> None:
    res = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if res != ["ok"]:
        raise BackupError(f"{what} fails the integrity check: {'; '.join(map(str, res[:5]))}")


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        return None
    return store.get_meta(conn, key)


def _step(write: Callable[[], None]) -> None:
    """One WRITE_STEP forced to the disk by `write`, then a rest of WRITE_REST times as long as it took."""
    t = time.monotonic()
    write()
    time.sleep((time.monotonic() - t) * WRITE_REST)


class _SteppedFile(io.FileIO):
    """A new file written to the disk every WRITE_STEP bytes (WRITE_STEP)."""
    _unwritten = 0

    def write(self, b: Any, /) -> int:
        n = super().write(b)
        self._unwritten += n
        if self._unwritten >= WRITE_STEP:
            _step(lambda: os.fdatasync(self.fileno()))
            self._unwritten = 0
        return n


def _write_out(path: str) -> None:
    """Force the file to the disk, WRITE_STEP bytes at a time."""
    with open(path, "rb+") as fh:
        size = os.fstat(fh.fileno()).st_size
        with mmap.mmap(fh.fileno(), size) as m:
            for at in range(0, size, WRITE_STEP):
                _step(lambda: m.flush(at, min(WRITE_STEP, size - at)))
        os.fsync(fh.fileno())


def snapshot(src: str, dst: str) -> None:
    """Copy the database at src into the new file dst: one online-backup step from a read-only
    connection (consistent, never writes to src), then integrity-checked and switched to a
    rollback journal (one file); VACUUMed only when that saves something (VACUUM_FREE). dst is forced to the
    disk once, at the end and in steps (WRITE_STEP), not by SQLite at each stage; VACUUM needs no journal: dst is
    worthless until this returns."""
    if not os.path.isfile(src):
        raise BackupError(f"no database at {src}")
    if os.path.exists(dst):
        raise BackupError(f"{dst} already exists")
    s = sqlite3.connect(pathlib.Path(os.path.abspath(src)).as_uri() + "?mode=ro", uri=True,
                        timeout=store.BUSY_TIMEOUT)
    try:
        d = sqlite3.connect(dst)
        try:
            d.execute("PRAGMA synchronous=OFF")
            s.backup(d)
            _check_integrity(d, "the snapshot")
            d.execute("PRAGMA journal_mode=DELETE")
            d.execute("PRAGMA journal_mode=OFF")
            free, pages = (int(d.execute(f"PRAGMA {p}").fetchone()[0]) for p in ("freelist_count", "page_count"))
            if free > pages * VACUUM_FREE:
                d.execute("VACUUM")
            _write_out(dst)            # before the close: XFS writes a file that was truncated as a whole there
        finally:
            d.close()
    finally:
        s.close()


def _tarinfo(name: str, size: int, mtime: float) -> tarfile.TarInfo:
    """A member header without the host's user, group or file mode."""
    ti = tarfile.TarInfo(name)
    ti.size, ti.mtime, ti.mode = size, int(mtime), 0o600
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def _open_private(path: str) -> IO[bytes]:
    """A new file only its owner can read (the bundle holds the whole database); never an existing one."""
    return io.BufferedWriter(_SteppedFile(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"))


def _copy_archive(src: str, dst: str) -> None:
    """A private copy of the WAL archive directory (members of the bundle are read from the copy, not from the
    directory Litestream keeps changing). Litestream removes the files it compacted: a copy that meets a vanished
    file starts again, ARCHIVE_COPY_TRIES times, then fails (never a half-copy that restores wrongly)."""
    for _ in range(ARCHIVE_COPY_TRIES):
        shutil.rmtree(dst, ignore_errors=True)
        try:
            for root, _dirs, files in os.walk(src):
                target = os.path.join(dst, os.path.relpath(root, src))
                os.makedirs(target, mode=0o700, exist_ok=True)
                for f in files:
                    shutil.copy2(os.path.join(root, f), os.path.join(target, f))     # the mtime stays: it is the file's moment
            return
        except FileNotFoundError:
            continue
    raise BackupError(f"the WAL archive {src} kept changing under the copy ({ARCHIVE_COPY_TRIES} tries): "
                      "run the backup again")


def _archive_files(root: str, lineage: str = ARCHIVE_DIR) -> list[tuple[str, str]]:
    """[(member name, path)] of every file under the copied archive `lineage` (the active `wal-archive` or a kept one),
    sorted; a name outside ARCHIVE_NAME_RE (a file Litestream never writes) is an error: the bundle only holds what
    restore can check."""
    out: list[tuple[str, str]] = []
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            path = os.path.join(dirpath, f)
            name = lineage + "/" + os.path.relpath(path, root).replace(os.sep, "/")
            if not ARCHIVE_NAME_RE.match(name):
                raise BackupError(f"the WAL archive holds a file the bundle format does not take: {name!r}")
            out.append((name, path))
    return sorted(out)


def _kept_lineages(directory: str, newest_allowed_age: timedelta) -> list[str]:
    """The kept archives beside the active one (`wal-archive.before|restored|moved-<utc>`): their directory paths, the
    ones whose newest moment is within `newest_allowed_age` of now. A directory named like one that is not (or that
    can't be read) is an error, never skipped: the history a bundle claims to carry must be all of it."""
    import wal_archive
    out: list[str] = []
    now = store._utcnow()
    for d in sorted(glob.glob(os.path.join(glob.escape(directory), ARCHIVE_DIR + ".*"))):
        if not os.path.isdir(d):
            continue
        if not LINEAGE_RE.match(os.path.basename(d)):
            raise BackupError(f"{d} is beside the WAL archive but is not a kept lineage the bundle format knows "
                              "(wal-archive.before|restored|moved-<utc>): move it away or remove it")
        try:
            _lo, hi = wal_archive.window(d)
        except wal_archive.WalArchiveError as e:
            raise BackupError(f"the kept WAL archive {d} is not usable: {e}") from e
        if hi >= now - newest_allowed_age:
            out.append(d)
    return out


def oneoff_hint(args: str) -> str:
    """The command of a one-off container that runs `backup.py <args>`. It replaces the image's entrypoint, the only writer of the host bridge's
    known_hosts file, so it writes that file itself first; without the mounted host key nothing runs."""
    return ("`docker compose run --rm --entrypoint sh <runner service> -c 'sed \"s/^/afclaude-host /\" /run/host_ssh/ssh_host_ed25519_key.pub "
            f">/tmp/afclaude_known_hosts && exec python3 backup.py {args}'`")


def _masterkey() -> Any:
    """The masterkey module. It needs `cryptography`, which the host's bare python3 lacks: a bundle that carries the
    key (every format-2 bundle of a database with a master_key_check) can then not be made, verified or restored there,
    and the answer is one clear error line instead of a traceback."""
    try:
        import masterkey
    except ModuleNotFoundError as e:
        if (e.name or "").split(".")[0] != "cryptography":
            raise
        raise BackupError("this bundle carries the master key and handling it needs the `cryptography` package, which "
                          "this python does not have: run the command in the AFClaude container (a one-off container "
                          f"of the image: {oneoff_hint('...')}) or with the repo's venv (`.venv/bin/python backup.py "
                          "...`)") from e
    return masterkey


def _master_key_text(db_dir: str, check: str | None) -> tuple[str, bytes] | None:
    """The key to carry: None when the DB has no master_key_check, else (key id, the key file's text) from
    masterkey.find_key (the env value or <data dir>/master.key); a missing key, or one that does not match the check,
    is an error (a bundle that could not start is no backup). masterkey is imported here: it needs `cryptography`,
    which the host's python may lack, and a database without a key does not need it."""
    if check is None:
        return None
    masterkey = _masterkey()
    try:
        key = masterkey.find_key(db_dir, check, read_only=True)     # create only reads: the folder may be mounted :ro
    except masterkey.MasterKeyError as e:
        raise BackupError(f"the database has a master_key_check but its key can't be read: {e}") from e
    if not hmac.compare_digest(masterkey.check_value(key), check):
        raise BackupError(f"the master key found for {db_dir} (id {masterkey.key_id(key)}) does not match the "
                          "database's master_key_check: refusing to bundle a key that could not open it"
                          + masterkey.pending_hint(db_dir))
    return masterkey.key_id(key), (masterkey._b64(key) + "\n").encode("ascii")


# ---------------------------------------------------------------- the sent files (D-733)

def _files() -> Any:
    import files            # (files imports actions, which imports store)
    return files


def _user_files(copy: str) -> dict[str, dict[str, Any]]:
    """The files the database `copy` names (not the ones of a later moment): blob name -> {size, sha256, label}."""
    # read-only: closing it never checkpoints a live database (the WAL archive's, RF-053)
    conn = sqlite3.connect(pathlib.Path(copy).as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        files = _files()
        return {files.blob_name(r): {"size": int(r["bytes"]), "sha256": str(r["sha256"]),
                                     "label": f"#{r['id']} {str(r['name'])[:LABEL_NAME_MAX]!r}"} for r in files.live_rows(conn)}
    finally:
        conn.close()


def _copy_checked(src: str, dst: str, sha256: str) -> bool:
    """Copy src to the new file dst (private), through to the disk. False, and no dst: src is missing or does not
    hash to sha256."""
    h = hashlib.sha256()
    try:
        with open(src, "rb") as a, _open_private(dst) as b:
            for block in iter(lambda: a.read(CHUNK), b""):
                h.update(block)
                b.write(block)
            b.flush()
            os.fsync(b.fileno())
    except FileNotFoundError:
        return False
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(dst)
        raise
    if h.hexdigest() != sha256:
        os.remove(dst)
        return False
    return True


def _is_file_of(path: str, size: int) -> bool:
    return os.path.isfile(path) and os.path.getsize(path) == size


def _store_files(source: str, store_dir: str, wanted: dict[str, dict[str, Any]]) -> set[str]:
    """Put every wanted file into the store beside the bundles, once: one that is there is never written again.
    A half copy never gets its name. -> the wanted files that can't be had (missing or damaged)."""
    missing = set()
    for blob, want in wanted.items():
        target = os.path.join(store_dir, blob)
        if _is_file_of(target, want["size"]):
            continue
        part = os.path.join(store_dir, PART_PREFIX + blob)
        with contextlib.suppress(FileNotFoundError):
            os.remove(part)
        if _copy_checked(os.path.join(source, blob), part, want["sha256"]):
            os.chmod(part, 0o400)
            os.replace(part, target)        # also over a damaged copy of the wrong size
        else:
            missing.add(blob)
    return missing


def _lost(labels: list[str]) -> str:
    return (f"sent file(s) missing or damaged, so there is no backup of them: {', '.join(labels[:20])}. Put the bytes "
            "back, or remove the file (`tasks.py file remove --file ID --reason ...`) and back up again")


def _bundle_manifest(path: str) -> dict[str, Any]:
    """The manifest of a plain bundle: its first member, without reading the rest."""
    try:
        with tarfile.open(path, mode="r|gz") as tar:
            first = tar.next()
            mf = tar.extractfile(first) if first is not None and first.name == MANIFEST else None
            if mf is None:
                raise BackupError(f"{path} does not start with a manifest")
            manifest: dict[str, Any] = json.loads(mf.read(MANIFEST_MAX).decode())
            if not isinstance(manifest.get("files"), dict):
                raise BackupError(f"{path}: its manifest names no files")
            return manifest
    except (tarfile.TarError, EOFError, OSError, ValueError) as e:
        raise BackupError(f"the bundle {path} can't be read ({e})") from e


def clean_store(directory: str) -> list[str]:
    """Remove from `directory`/files what no bundle in `directory` names any more (recorded or not), and half copies.
    A bundle that can't be read stops it before anything is removed. Nothing while a backup runs (its lock)."""
    store_dir = os.path.join(directory, STORE)
    if not os.path.isdir(store_dir):
        return []
    files = _files()
    with files.lock(store_dir, shared=False) as alone:
        if not alone:
            return []
        named: set[str] = set()
        for n in os.listdir(directory):
            if n.startswith("afclaude-") and n.endswith(SUFFIX):
                named.update(m[len(FILE_PREFIX):] for m in _bundle_manifest(os.path.join(directory, n))["files"]
                             if m.startswith(FILE_PREFIX))
        gone = sorted(n for n in os.listdir(store_dir) if n not in named)
        for n in gone:
            os.remove(os.path.join(store_dir, n))
        return gone


def create(out_dir: str, db: str | None = None, with_archive: bool = False, kind: str = "backup",
           claude: Any = None, password: bytes | None = None, running: bool = False, rehearsal: bool = False) -> dict[str, Any]:
    """Write a bundle of the database `db` (default store.current_db()) into out_dir. -> {path, sha256,
    size, manifest}. Refuses a database without meta.install_id (`backup.py stamp` gives it one).
    with_archive: the WAL archive next to the database (<data dir>/wal-archive) goes in as the members
    `wal-archive/...` (design §11.1: a restored or moved install can still roll back within the window), with the kept
    lineages beside it that still hold a moment inside db_wal_retention_days (`wal-archive.<before|restored|moved>-<utc>`,
    B6; the setting is read from the snapshot); each is copied once (mtimes kept: Litestream dates a file by its mtime,
    so a restore to a moment needs them), the active one checked (a restore of its newest moment must pass
    integrity_check) and its files are in the manifest with their checksums and mtimes. No archive, or an unusable
    one, is an error. Not for the daily bundles: the archive is as big as a week of changes (about 1.5 GB), each bundle
    would hold it again.
    The master key (format 2): whenever the database has a master_key_check the key (env value or <data dir>/master.key)
    is the member keys/master.key, whatever the kind; a database with none has no key member.
    kind "move" (B6: the caller has fenced the install and caught the archive up): the bundle is named
    afclaude-move-..., and with an archive its newest moment must equal the snapshot (same rows: counts and
    content_digest), else the move fails: the archive did not catch up, and the carried history would have a hole.
    kind "export" (5d X4, format 3): `claude` is the export.ClaudePart the caller staged (the Claude files read through
    the host kit into a private directory, the manifest's `claude` section and its files); they go in as the members
    claude/config/... and claude/root/..., plus GUIDE.md (export.guide of the finished manifest). An export always has one.
    kind "move" may carry the same Claude part (5e E2, `move --with-claude`: format 3, no GUIDE.md); every move file
    needs a password (it holds the whole database and the master key, D-381).
    `password` (bytes; export and move only, D-287: a daily bundle stays plain): the finished tar.gz is written inside the
    bundle_crypt envelope as <name>.tar.gz.enc (the tar is streamed into it: no plain copy on disk), and verified by opening
    it again with the password. The password is never recorded: not in the manifest, the result or any message.
    `rehearsal` (kind move only, move.rehearsal_file): the file is marked in its manifest and its name, and a restore refuses it
    unless it is told to accept one."""
    if kind not in KINDS:
        raise BackupError(f"unknown bundle kind {kind!r}: one of {', '.join(KINDS)}")
    if password is not None:
        try:
            bundle_crypt.check_password_text(password)
        except bundle_crypt.CryptError as e:
            raise BackupError(str(e)) from e
    if rehearsal and kind != "move":
        raise BackupError("only a move file can be marked as a rehearsal's")
    if kind == "export" and claude is None:
        raise BackupError("an export bundle (kind export) needs its Claude part")
    if kind == "backup" and claude is not None:
        raise BackupError("only an export or a move bundle has a Claude part")
    if password is not None and kind == "backup":
        raise BackupError("a daily bundle is not password-protected (D-287): only a move file or an export is")
    if kind == "move" and password is None:
        raise BackupError("a move file is protected with a password (D-381): none was given")
    db = os.path.abspath(db or store.current_db())
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    iid_first = _meta_of(db, "install_id") if kind == "move" else None
    work = tempfile.mkdtemp(prefix=WORK_PREFIX, dir=out_dir)
    held = contextlib.ExitStack()           # the locks under which the sent files are copied
    if iid_first is not None:
        mark_staging(work, iid_first, "move")        # a killed move's plain copies are found by this marker (move._sweep_leftovers)
    partial: str | None = None
    try:
        copy = os.path.join(work, DB_NAME)
        live = os.path.join(os.path.dirname(db), _files().SUBDIR)
        if os.path.isdir(live):         # from before the snapshot: nothing it names is removed while this runs
            held.enter_context(_files().lock(live, shared=True))
        snapshot(db, copy)
        conn = sqlite3.connect(copy)
        try:
            iid = _meta(conn, "install_id")
            if iid is None:
                raise BackupError(f"the database {db} has no install_id (it predates the install marker): "
                                  "give it one first with `python3 backup.py stamp`")
            raw_version = _meta(conn, "schema_version")
            if raw_version is None or not raw_version.isdigit():
                raise BackupError(f"the database {db} has no valid schema_version ({raw_version!r})")
            epoch = actions.install_epoch(conn)
            counts = row_counts(conn)
            retention = timedelta(days=int(actions.get_setting(conn, "db_wal_retention_days")))
            key = _master_key_text(os.path.dirname(db), _meta(conn, "master_key_check"))
        finally:
            conn.close()
        files: dict[str, dict[str, Any]] = {DB_MEMBER: {"sha256": _sha256(copy), "size": os.path.getsize(copy)}}
        master_key: dict[str, Any] | None = None
        key_path = os.path.join(work, KEY_FILE)
        if key is not None:
            with _open_private(key_path) as kf:
                kf.write(key[1])
            files[KEY_MEMBER] = {"sha256": _sha256(key_path), "size": os.path.getsize(key_path)}
            master_key = {"key_id": key[0], "member": KEY_MEMBER, **files[KEY_MEMBER]}
        if claude is not None:
            files.update(claude.files)
        sent = _user_files(copy)
        sent_paths: list[tuple[str, str]] = []      # members of a move or export bundle
        missing: set[str] = set()                   # a daily bundle's: sent files there are no bytes for
        if sent and kind == "backup":
            store_dir = os.path.join(out_dir, STORE)
            os.makedirs(store_dir, mode=0o700, exist_ok=True)
            held.enter_context(_files().lock(store_dir, shared=True))
            # the database is backed up whatever became of a file: the manifest names those the bundle lacks
            missing = _store_files(live, store_dir, sent)
        elif sent:
            lost = [w["label"] for blob, w in sent.items()
                    if not os.path.isfile(os.path.join(live, blob)) or _sha256(os.path.join(live, blob)) != w["sha256"]]
            if lost:
                raise BackupError(_lost(lost))
            sent_paths = [(FILE_PREFIX + blob, os.path.join(live, blob)) for blob in sorted(sent)]
        for blob, want in sorted(sent.items()):
            files[FILE_PREFIX + blob] = {"sha256": want["sha256"], "size": want["size"],
                                         **({"beside": True} if kind == "backup" else {}),
                                         **({"missing": True} if blob in missing else {})}
        archive_files: list[tuple[str, str]] = []
        wal: dict[str, Any] | None = None
        if with_archive:
            import wal_archive
            directory = os.path.dirname(db)
            src_archive = os.path.join(directory, ARCHIVE_DIR)
            if not os.path.isdir(src_archive):
                raise BackupError(f"no WAL archive at {src_archive}: nothing to put in the bundle")
            copied = os.path.join(work, "archives", ARCHIVE_DIR)
            _copy_archive(src_archive, copied)
            try:
                oldest, newest = wal_archive.window(copied)
                check_db = os.path.join(work, "archive-check.db")
                wal_archive.restore_to(copied, check_db)
            except wal_archive.WalArchiveError as e:
                raise BackupError(f"the WAL archive {src_archive} is not usable: {e}") from e
            if kind == "move" and not running:    # a running install's archive is ahead of or behind the snapshot
                _check_archive_ends_at(copy, check_db)
            archive_files = _archive_files(copied)
            for name, path in archive_files:
                files[name] = {"sha256": _sha256(path), "size": os.path.getsize(path), "mtime": int(os.path.getmtime(path))}
            kept: list[dict[str, Any]] = []
            for kdir in _kept_lineages(directory, retention):
                kname = os.path.basename(kdir)
                kcopy = os.path.join(work, "archives", kname)
                _copy_archive(kdir, kcopy)
                klo, khi = wal_archive.window(kcopy)
                members = _archive_files(kcopy, kname)
                for name, path in members:
                    files[name] = {"sha256": _sha256(path), "size": os.path.getsize(path), "mtime": int(os.path.getmtime(path))}
                archive_files += members
                kept.append({"name": kname, "files": len(members), "bytes": sum(os.path.getsize(p) for _n, p in members),
                             "oldest": wal_archive._iso(klo), "newest": wal_archive._iso(khi)})
            n_active = len(archive_files) - sum(k["files"] for k in kept)
            wal = {"files": n_active,
                   "bytes": sum(os.path.getsize(p) for n, p in archive_files if n.startswith(ARCHIVE_DIR + "/")),
                   "oldest_restorable": wal_archive._iso(oldest), "newest": wal_archive._iso(newest), "kept": kept}
        created = store.now_iso()
        manifest: dict[str, Any] = {
            "format": FORMAT, "format_version": FORMAT_VERSION, "install_id": iid, "install_epoch": epoch,
            "app_version": actions._code_version(), "schema_version": int(raw_version), "created_at": created,
            "kind": kind, "row_counts": counts, "files": files, "master_key": master_key, "wal_archive": wal}
        guide_path = os.path.join(work, GUIDE_MEMBER)
        if rehearsal:
            manifest["rehearsal"] = True
        if claude is not None:
            import export
            manifest["format_version"] = EXPORT_FORMAT_VERSION
            manifest["claude"] = claude.section
            if kind == "export":
                with _open_private(guide_path) as gf:
                    gf.write(export.guide(manifest).encode())
                files[GUIDE_MEMBER] = {"sha256": _sha256(guide_path), "size": os.path.getsize(guide_path)}
        if sent:
            manifest["format_version"] += 2     # FILES_VERSIONS
        ts = created.replace("-", "").replace(":", "").replace(".", "")     # 20261022T031200123Z (ms)
        final = os.path.join(out_dir, f"afclaude-{kind}{'-rehearsal' if rehearsal else ''}-{iid[:8]}-{ts}{SUFFIX}{ENC_SUFFIX if password is not None else ''}")
        if os.path.exists(final):
            raise BackupError(f"{final} already exists")
        partial = final + ".partial"
        body = json.dumps(manifest, indent=2, sort_keys=True).encode()
        if len(body) > MANIFEST_MAX:
            raise BackupError(f"the manifest would be too large: {len(body)} bytes for {len(files)} files, at most {MANIFEST_MAX}")
        with _open_private(partial) as fh:
            writer = None if password is None else bundle_crypt.EncryptWriter(fh, password)
            with tarfile.open(fileobj=fh if writer is None else writer, mode="w:gz", compresslevel=6) as tar:
                tar.addfile(_tarinfo(MANIFEST, len(body), os.path.getmtime(copy)), io.BytesIO(body))
                with open(copy, "rb") as src:
                    tar.addfile(_tarinfo(DB_MEMBER, os.path.getsize(copy), os.path.getmtime(copy)), src)
                if key is not None:
                    with open(key_path, "rb") as src:
                        tar.addfile(_tarinfo(KEY_MEMBER, os.path.getsize(key_path), os.path.getmtime(key_path)), src)
                for name, path in [*sent_paths, *archive_files]:
                    with open(path, "rb") as src:
                        tar.addfile(_tarinfo(name, os.path.getsize(path), os.path.getmtime(path)), src)
                if claude is not None:
                    for name, path in [*([(GUIDE_MEMBER, guide_path)] if kind == "export" else []), *sorted(claude.paths.items())]:
                        with open(path, "rb") as src:
                            mtime = claude.files[name]["mtime"] if name in claude.files else os.path.getmtime(path)
                            tar.addfile(_tarinfo(name, os.path.getsize(path), mtime), src)
            if writer is not None:
                writer.finish()          # the chunk that ends the envelope
        verify(partial, password)
        digest, size = _sha256(partial), os.path.getsize(partial)    # the same bytes: the rename is the last step that can fail
        os.rename(partial, final)
        partial = None
        return {"path": final, "sha256": digest, "size": size, "manifest": manifest, "encrypted": password is not None,
                **({"lost_files": [sent[b]["label"] for b in sorted(missing)]} if missing else {})}
    finally:
        held.close()
        shutil.rmtree(work, ignore_errors=True)
        if partial is not None and os.path.exists(partial):
            os.remove(partial)


def _meta_of(db: str, key: str) -> str | None:
    """meta[key] of the database file `db`, read-only (the file is not touched)."""
    conn = sqlite3.connect(pathlib.Path(db).as_uri() + "?mode=ro", uri=True)
    try:
        return _meta(conn, key)
    finally:
        conn.close()


def mark_staging(path: str, install_id: str, purpose: str) -> None:
    """Mark the staging directory `path` (made 0700 by mkdtemp) as the staging of `purpose` for this install: the next move
    sweeps only directories that carry it, never a user's folder or another run's."""
    with _open_private(os.path.join(path, STAGING_MARKER)) as fh:
        fh.write(json.dumps({"install_id": install_id, "purpose": purpose}).encode())


def _check_archive_ends_at(snapshot_db: str, archive_db: str) -> None:
    """A move bundle: the archive's newest moment (restored to archive_db) must hold the snapshot's rows."""
    a = sqlite3.connect(pathlib.Path(snapshot_db).as_uri() + "?mode=ro", uri=True)
    b = sqlite3.connect(pathlib.Path(archive_db).as_uri() + "?mode=ro", uri=True)
    try:
        bad = _differing_tables(a, b)
    finally:
        a.close()
        b.close()
    if bad:
        raise BackupError("the WAL archive's newest moment does not hold the snapshot's rows (it did not catch up to "
                          f"the moved state): {', '.join(bad[:10])}; the carried undo history would have a hole")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _claude_member(name: str) -> bool:
    """A name of the Claude part: claude/config|root/<path>, every segment a real name (no `.`, `..`, no control character)."""
    return bool(CLAUDE_NAME_RE.match(name)) and not any(
        p in (".", "..") or any(ord(c) < 32 or c == "\x7f" for c in p) for p in name.split("/"))


def _check_manifest(m: Any) -> dict[str, Any]:
    said: Any = m.get("format_version") if isinstance(m, dict) else None
    plain: Any = FILES_VERSIONS.get(said, said) if _is_int(said) else None
    keys = set(MANIFEST_KEYS) | ({"claude"} if plain == EXPORT_FORMAT_VERSION else set())
    if isinstance(m, dict) and "rehearsal" in m:
        keys.add("rehearsal")           # only a rehearsal's move file has it
    if not isinstance(m, dict) or set(m) != keys:
        raise BackupError(f"the manifest must have exactly the keys {', '.join(sorted(keys))}")
    if m["format"] != FORMAT or not _is_int(m["format_version"]) or m["format_version"] not in READ_VERSIONS:
        raise BackupError(f"not an {FORMAT} bundle of format {' or '.join(map(str, READ_VERSIONS))} "
                          f"(format {m['format']!r}, version {m['format_version']!r})")
    version: int = plain         # the rest is the same
    for k in ("install_id", "created_at", "kind"):
        if not isinstance(m[k], str) or not m[k]:
            raise BackupError(f"manifest.{k} must be a non-empty string")
    for k in ("install_epoch", "schema_version"):
        if not _is_int(m[k]) or m[k] < 0:
            raise BackupError(f"manifest.{k} must be a non-negative integer")
    # a Claude part (format 3) belongs to an export (always) and to a move file made with --with-claude (5e E2)
    if (m["kind"] not in KINDS or (m["kind"] != "backup" and version < 2) or (m["kind"] == "export" and version != EXPORT_FORMAT_VERSION)
            or (m["kind"] == "backup" and version == EXPORT_FORMAT_VERSION)):
        raise BackupError(f"manifest.kind {m['kind']!r} is not supported by this code (format {version})")
    if "rehearsal" in m and (m["rehearsal"] is not True or m["kind"] != "move"):
        raise BackupError("manifest.rehearsal is only ever true, and only in a move file")
    if m["app_version"] is not None and not isinstance(m["app_version"], str):
        raise BackupError("manifest.app_version must be a string or null")
    counts = m["row_counts"]
    if not isinstance(counts, dict) or not all(isinstance(k, str) and _is_int(v) for k, v in counts.items()):
        raise BackupError("manifest.row_counts must map table names to integers")
    files = m["files"]
    if not isinstance(files, dict) or DB_MEMBER not in files:
        raise BackupError(f"manifest.files must list {DB_MEMBER}")
    mk = m["master_key"]
    if (mk is None) == (KEY_MEMBER in files):
        raise BackupError(f"manifest.master_key and the {KEY_MEMBER} member must be both present or both absent")
    members: dict[str, list[int]] = {}           # lineage -> sizes of its files
    sent = [n for n in files if isinstance(n, str) and n.startswith(FILE_PREFIX)]
    if bool(sent) != (m["format_version"] in FILES_VERSIONS):
        raise BackupError(f"manifest.files names {len(sent)} sent file(s), which format {m['format_version']} "
                          f"{'has none of' if sent else 'must have'}")
    for n in sent:
        keys = {"sha256", "size"} | ({"beside"} if m["kind"] == "backup" else set())
        f = files[n]
        if m["kind"] == "backup" and isinstance(f, dict) and f.get("missing") is True:
            keys.add("missing")         # the file was missing or damaged when the bundle was made
        if (not USER_FILE_RE.match(n) or not isinstance(f, dict) or set(f) != keys or not _is_int(f["size"])
                or not isinstance(f["sha256"], str) or n[len(FILE_PREFIX):].split(".")[0] != f["sha256"]):
            raise BackupError(f"manifest.files[{n!r}] must be a sent file: {{{', '.join(sorted(keys))}}}, named by its hash")
    for n in files:
        if n in sent:
            continue
        plain = n in (DB_MEMBER, KEY_MEMBER) or (n == GUIDE_MEMBER and m["kind"] == "export")
        is_claude = isinstance(n, str) and version == EXPORT_FORMAT_VERSION and _claude_member(n)
        if not plain and not is_claude and not (isinstance(n, str) and ARCHIVE_NAME_RE.match(n) and ".." not in n.split("/")):
            raise BackupError(f"manifest.files names {n!r}: only {DB_MEMBER}, {KEY_MEMBER}, wal-archive[.<kept>]/... "
                              f"and, in an export, {GUIDE_MEMBER}, and in a format 3 bundle claude/config|root/... are allowed")
        f = files[n]
        keys = {"sha256", "size"} if plain else {"sha256", "size", "mtime"}     # an archive or Claude file is dated by its mtime
        if (not isinstance(f, dict) or set(f) != keys or not isinstance(f["sha256"], str)
                or len(f["sha256"]) != 64 or not _is_int(f["size"]) or ("mtime" in f and not _is_int(f["mtime"]))):
            raise BackupError(f"manifest.files[{n}] must be {{{', '.join(sorted(keys))}}}")
        if not plain and not is_claude:
            members.setdefault(n.split("/")[0], []).append(f["size"])
    if mk is not None:
        if (version < 2 or not isinstance(mk, dict) or set(mk) != set(KEY_ENTRY_KEYS) or not isinstance(mk["key_id"], str)
                or not mk["key_id"] or mk["member"] != KEY_MEMBER
                or {"sha256": mk["sha256"], "size": mk["size"]} != files[KEY_MEMBER] or not 0 < files[KEY_MEMBER]["size"] <= KEY_MAX):
            raise BackupError("manifest.master_key must be {key_id, member, sha256, size} naming the key member "
                              f"({KEY_MEMBER}, at most {KEY_MAX} bytes) and match its entry in manifest.files "
                              "(format 2 only)")
    if version == EXPORT_FORMAT_VERSION:
        import export
        try:
            export.check_section(m["claude"], files)
        except (TypeError, KeyError, AttributeError) as e:
            raise BackupError(f"manifest.claude is malformed ({type(e).__name__}: {e})") from e
        except export.ExportError as e:
            raise BackupError(f"manifest.claude: {e}") from e
        if (GUIDE_MEMBER in files) != (m["kind"] == "export"):
            raise BackupError(f"an export bundle must list {GUIDE_MEMBER}, and no other bundle may")
    w = m["wal_archive"]
    if (w is None) != (not members):
        raise BackupError("manifest.wal_archive and the wal-archive/... members must be both present or both absent")
    if w is None:
        return m
    keys_w = ARCHIVE_KEYS if version >= 2 else ARCHIVE_KEYS_V1
    active = members.get(ARCHIVE_DIR, [])
    if (not isinstance(w, dict) or set(w) != set(keys_w) or not active or w["files"] != len(active)
            or w["bytes"] != sum(active) or not all(isinstance(w[k], str) for k in ("oldest_restorable", "newest"))):
        raise BackupError(f"manifest.wal_archive must be {{{', '.join(keys_w)}}} and count the members of wal-archive/")
    kept = w.get("kept", [])
    if not isinstance(kept, list) or [k.get("name") if isinstance(k, dict) else None for k in kept] != sorted(
            n for n in members if n != ARCHIVE_DIR):
        raise BackupError("manifest.wal_archive.kept must list each kept lineage's members once, by name, in order")
    for k in kept:
        sizes = members[k["name"]]
        if (set(k) != set(KEPT_KEYS) or not isinstance(k["name"], str) or k["files"] != len(sizes)
                or k["bytes"] != sum(sizes) or not all(isinstance(k[x], str) for x in ("oldest", "newest"))):
            raise BackupError(f"manifest.wal_archive.kept[{k.get('name')}] must be {{{', '.join(KEPT_KEYS)}}} and count "
                              "its members")
    return m


def _check_key(manifest: dict[str, Any], text: bytes, db_check: str | None) -> None:
    """The key member against its manifest entry and the database's master_key_check (D-235: a bundle whose key could
    not open its own database is damaged or forged)."""
    masterkey = _masterkey()
    try:
        key = masterkey._decode_key(text.decode("ascii"), KEY_MEMBER)
    except (masterkey.MasterKeyError, UnicodeDecodeError) as e:
        raise BackupError(f"the master key in the bundle is not a key: {e}") from e
    if masterkey.key_id(key) != manifest["master_key"]["key_id"]:
        raise BackupError("the master key in the bundle does not have the key id its manifest names: damaged or forged")
    if db_check is None:
        raise BackupError("the bundle carries a master key but its database has no master_key_check")
    if not hmac.compare_digest(masterkey.check_value(key), db_check):
        raise BackupError("the master key in the bundle does not match the database's master_key_check: it would not "
                          "open the database's sealed values")


def _check_restore_key(into: str, check: str, bundle_key: bool) -> None:
    """Before a restored database is put in place: the key the install would start with (masterkey.find_key on `into`:
    $AFCLAUDE_MASTER_KEY or into/master.key) must exist and match the database's master_key_check, else every service
    would refuse to start on it (D-235, D-161). A bundle without the key (format 1, made before the key travelled) needs
    the install's master.key put in place first."""
    masterkey = _masterkey()
    hint = ("; if the moment restored is before a key rotation (`afclaude key rotate`), restore a bundle made before "
            "it: that one carries the key of that time" if bundle_key else
            f"; this bundle carries no key (it predates format 2): put the install's {KEY_FILE} (mode 600) into {into} "
            f"or set ${masterkey.ENV}, then restore again")
    try:
        key = masterkey.find_key(into, check)
    except masterkey.MasterKeyError as e:
        raise BackupError(f"the restored database would not start: {e}{hint}") from e
    if not hmac.compare_digest(masterkey.check_value(key), check):
        raise BackupError(f"the master key available for {into} (id {masterkey.key_id(key)}, from ${masterkey.ENV} or "
                          f"{KEY_FILE}) does not match the restored database's master_key_check: it would not start{hint}")


@contextlib.contextmanager
def _open_tar(bundle: str, password: bytes | None) -> Iterator[tarfile.TarFile]:
    """The bundle as a tar: the file itself, or, for a password-protected one (bundle_crypt's envelope: found by its magic,
    not by the name), the decrypting reader over it after every chunk was authenticated (a wrong password, a changed, cut
    or added byte is a BackupError here, before any member is read). A password for a plain bundle is refused: the caller
    thinks the file is protected."""
    if not bundle_crypt.is_encrypted(bundle):
        if password is not None:
            raise BackupError(f"a password was given but {bundle} is not password-protected: it is a plain bundle")
        with tarfile.open(bundle, mode="r:gz") as tar:
            yield tar
        return
    if password is None:
        raise BackupError(f"{bundle} is password-protected: give its password (--password-file FILE, or type it at a terminal)")
    with open(bundle, "rb") as fh:
        try:
            reader = bundle_crypt.DecryptReader(fh, password, os.path.basename(bundle))
            reader.verify_all()
        except bundle_crypt.CryptError as e:
            raise BackupError(str(e)) from e
        with tarfile.open(fileobj=reader, mode="r:gz") as tar:
            yield tar


def _read(bundle: str, into: str, archives_into: str | None = None, key_into: str | None = None,
          space_in: str | None = None, claude_into: str | None = None, allow_claude: bool = True,
          password: bytes | None = None, on_manifest: Callable[[dict[str, Any]], None] | None = None,
          user_into: str | None = None, deep: bool = True, lost: list[str] | None = None,
          noted: list[str] | None = None) -> dict[str, Any]:
    """Check the bundle and extract its database to into/afclaude.db: exactly the members its manifest lists
    (regular files, fixed names: no path from the archive is ever used), a valid manifest, every member's size and
    sha256, the database's integrity, and its meta and row counts equal to the manifest. The WAL archive's members
    (`wal-archive[.<kept>]/...`, B5, B6) are checksummed too and written under archives_into/<lineage>/ when it is
    given, else only checked. The master key member (format 2) is checked against the database's master_key_check and
    written to the new file key_into when that is given. A format 2 bundle whose database has a master_key_check must
    carry the key. `space_in`: a directory whose free space must hold every member (DiskSpaceError). An export bundle's
    members (5d X4) are checksummed like the rest; its claude/config/.claude.json must hold no account block when the manifest says no credentials (D-174), and
    claude_into (when given) receives claude/... as <claude_into>/config|root/... with each file's mtime. `allow_claude`
    False (restore without a `claude_into`, until the whitelisted restore of the Claude part exists, X5) refuses a bundle with
    a Claude part before anything is written: a restore that would silently drop the Claude data is not a restore (D-235,
    D-161). `password`: the key of a bundle_crypt envelope (_open_tar). `on_manifest`: called with the checked manifest before
    anything is written (the restore's preflight of the Claude part, phase 5d X5; its error stops the read).
    The sent files (D-733; members, or for a daily bundle in files/ beside it) are checked against their hashes
    (`deep` False: a daily bundle's are only looked for, by size) and written to user_into when that is given. A
    missing or damaged one is an error that names it; with `lost` given it is listed there instead. One the manifest
    itself names as missing (a daily bundle made without it; the store may have it since) is an error only where the
    files are wanted (user_into) and `lost` is not given, else it is listed in `noted` or `lost`. -> the manifest."""
    if not os.path.isfile(bundle):
        raise BackupError(f"no bundle at {bundle}")
    dst = os.path.join(into, DB_NAME)
    key_text = b""
    cj_text = b""
    try:
        with _open_tar(bundle, password) as tar:
            members = tar.getmembers()
            names = [mi.name for mi in members]
            by_name = {mi.name: mi for mi in members}
            if MANIFEST not in by_name or not all(mi.isfile() for mi in members):
                raise BackupError(f"the bundle must hold {MANIFEST} and its files as regular files; it holds "
                                  f"{', '.join(repr(n) for n in names[:10]) or 'nothing'}")
            if by_name[MANIFEST].size > MANIFEST_MAX:
                raise BackupError("the manifest is too large")
            mf = tar.extractfile(by_name[MANIFEST])
            if mf is None:
                raise BackupError("the manifest can't be read")
            try:
                manifest = _check_manifest(json.loads(mf.read().decode()))
            except (ValueError, UnicodeDecodeError) as e:
                raise BackupError(f"the manifest is not valid JSON ({e})") from e
            if "claude" in manifest and not allow_claude:
                raise BackupError(f"this is {'an export' if manifest['kind'] == 'export' else 'a move'} bundle with a claude/ part: "
                                  "restore it with --working-root DIR (phase 5d X5: the path-map restore into a new working "
                                  "folder; `--claude-into DIR` only stages it); `verify` checks it")
            if on_manifest is not None:
                on_manifest(manifest)
            beside = {n: f for n, f in manifest["files"].items() if f.get("beside")}
            if sorted(names) != sorted([MANIFEST, *(n for n in manifest["files"] if n not in beside)]):
                raise BackupError(f"the bundle must hold exactly the files its manifest lists (and {MANIFEST}); it holds "
                                  f"{', '.join(repr(n) for n in names[:10])}")
            if space_in is not None:
                need = sum(f["size"] for f in manifest["files"].values()) + manifest["files"][DB_MEMBER]["size"]
                free = shutil.disk_usage(space_in).free
                if free < need:
                    raise DiskSpaceError(f"restoring {bundle} needs about {need // CHUNK} MB (every member, and a second "
                                         f"copy of the database) and {space_in} has {free // CHUNK} MB free")
            if user_into is not None and any(n.startswith(FILE_PREFIX) for n in manifest["files"]):
                os.makedirs(user_into, mode=0o755, exist_ok=True)
            for name, want in manifest["files"].items():
                if name in beside:
                    continue
                if name == KEY_MEMBER and by_name[name].size > KEY_MAX:
                    raise BackupError(f"the master key member is {by_name[name].size} bytes: not a key (over {KEY_MAX})")
                member = tar.extractfile(by_name[name])
                if member is None:
                    raise BackupError(f"the member {name} can't be read")
                src: IO[bytes] = member
                target: str | None = dst if name == DB_MEMBER else None
                if name.startswith(FILE_PREFIX):
                    target = None if user_into is None else os.path.join(user_into, name[len(FILE_PREFIX):])
                elif name.startswith("claude/") and claude_into is not None:
                    target = os.path.join(claude_into, *name.split("/")[1:])
                    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                    for part in range(0, len(name.split("/")) - 1):          # makedirs' mode is for the last directory only
                        os.chmod(os.path.join(claude_into, *name.split("/")[1:1 + part]), 0o700)
                elif name not in (DB_MEMBER, KEY_MEMBER, GUIDE_MEMBER) and not name.startswith("claude/") \
                        and archives_into is not None:
                    target = os.path.join(archives_into, *name.split("/"))
                    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                    for part in range(1, len(name.split("/"))):      # makedirs' mode is for the last directory only
                        os.chmod(os.path.join(archives_into, *name.split("/")[:part]), 0o700)
                h, size = hashlib.sha256(), 0
                out: IO[bytes] | None = _open_private(target) if target is not None else None
                try:
                    for block in iter(lambda: src.read(CHUNK), b""):
                        h.update(block)
                        size += len(block)
                        if name == KEY_MEMBER:
                            key_text += block
                        elif name == CLAUDE_JSON_MEMBER:
                            cj_text += block
                        if out is not None:
                            out.write(block)
                finally:
                    if out is not None:
                        out.close()
                if target is not None and name.startswith(FILE_PREFIX):
                    os.chmod(target, 0o644)         # a session on the host may run as another user
                if target is not None and name != DB_MEMBER and "mtime" in want:
                    os.utime(target, (want["mtime"], want["mtime"]))
                if (h.hexdigest(), size) != (want["sha256"], want["size"]):
                    what = "the database" if name == DB_MEMBER else name
                    raise BackupError(f"{what} in the bundle does not match its manifest (sha256/size): "
                                      "damaged or tampered")
    except bundle_crypt.CryptError as e:
        raise BackupError(str(e)) from e
    except (tarfile.TarError, EOFError, OSError) as e:
        raise BackupError(f"the bundle {bundle} can't be read ({e})") from e
    if "claude" in manifest and not manifest["claude"]["credentials"]:
        import export
        try:
            export.check_claude_json(cj_text, False)
        except export.ExportError as e:
            raise BackupError(str(e)) from e
    conn = sqlite3.connect(pathlib.Path(dst).as_uri() + "?mode=ro", uri=True)
    try:
        _check_integrity(conn, "the database in the bundle")
        have = (_meta(conn, "install_id"), _meta(conn, "schema_version"), actions.install_epoch(conn))
        if have != (manifest["install_id"], str(manifest["schema_version"]), manifest["install_epoch"]):
            raise BackupError(f"the database's install_id / schema_version / install_epoch {have} do not "
                              "match the manifest")
        counts = row_counts(conn)
        db_check = _meta(conn, "master_key_check")
    finally:
        conn.close()
    sent = _user_files(dst)
    listed = {n[len(FILE_PREFIX):] for n in manifest["files"] if n.startswith(FILE_PREFIX)}
    if set(sent) != listed:
        raise BackupError("the manifest's sent files are not the ones the database names: damaged or forged")
    bad: list[str] = []
    absent: list[str] = []      # the ones the bundle was made without and the store still doesn't have
    for blob, want in sorted(sent.items()):
        entry = manifest["files"][FILE_PREFIX + blob]
        if not entry.get("beside"):
            continue
        source = os.path.join(os.path.dirname(os.path.abspath(bundle)), STORE, blob)
        if user_into is not None:
            ok = _copy_checked(source, os.path.join(user_into, blob), want["sha256"])
            if ok:
                os.chmod(os.path.join(user_into, blob), 0o644)
        else:
            ok = (_is_file_of(source, want["size"])
                  and (not (deep or entry.get("missing")) or _sha256(source) == want["sha256"]))
        if not ok:
            (absent if entry.get("missing") else bad).append(want["label"])
    if bad and lost is None:
        raise BackupError(f"sent file(s) missing or damaged in {os.path.join(os.path.dirname(bundle), STORE)} (a daily "
                          f"bundle's files are kept there, beside it): {', '.join(bad[:20])}")
    if absent and lost is None and user_into is not None:
        raise BackupError("the bundle was made without these sent file(s), which were missing or damaged then: "
                          f"{', '.join(absent[:20])}. The rest restores with --without-lost-files")
    if lost is not None:
        lost.extend(bad + absent)
    if noted is not None:
        noted.extend(absent)
    if counts != manifest["row_counts"]:
        diff = sorted(t for t in set(counts) | set(manifest["row_counts"])
                      if counts.get(t) != manifest["row_counts"].get(t))
        raise BackupError(f"row counts differ from the manifest in: {', '.join(diff[:10])}")
    if manifest["master_key"] is not None:
        _check_key(manifest, key_text, db_check)
        if key_into is not None:
            with _open_private(key_into) as kf:
                kf.write(key_text)
    elif db_check is not None and manifest["format_version"] >= 2:
        raise BackupError("the bundle's database has a master_key_check but the bundle carries no master key")
    return manifest


def verify(bundle: str, password: bytes | None = None, deep: bool = False) -> dict[str, Any]:
    """Every check a restore makes, into a temporary directory that is removed. `password`: of a password-protected
    bundle (bundle_crypt). `deep` (the `verify` command): a daily bundle's sent files, beside it, are read and hashed
    too; else they are only looked for, by size. -> the manifest, with `lost_files` when it was made without some."""
    work = tempfile.mkdtemp(prefix="afclaude-verify-")
    try:
        noted: list[str] = []
        manifest = _read(os.path.abspath(bundle), work, password=password, deep=deep, noted=noted)
        return {**manifest, "lost_files": noted} if noted else manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)


SIGN_INS_NOTE = ("dashboard sign-ins are as old as this backup: passwords changed and recovery codes used since then "
                 "work again. Sign in and make new recovery codes.")

def restore(bundle: str, into: str, actor: Optional[str] = None, via: str = "cli",
            at: Optional[datetime] = None, password: bytes | None = None, claude_into: str | None = None,
            claude: Any = None, accept_rehearsal: bool = False, without_lost_files: bool = False) -> dict[str, Any]:
    """Restore the bundle as into/afclaude.db (design §11.3): refuses when into already holds a
    database or runs a service (the runner's and the web service's lock files are taken for the span, rollback.hold_locks:
    a service started meanwhile finds its lock taken); checks everything (_read, free space included); refuses a schema
    newer than this code and migrates an older one (store.migrate); then install.restored (audited: install_epoch + 1,
    restored_from, and a paused install when restore_starts_paused is on, D-173; ALWAYS paused for a move bundle, whose
    runner state is also settled: rollback.settle_runner) and only then moves the file into place.
    A bundle's master key (format 2) is written to into/master.key (0600) before the database is linked; an existing
    file there is an error, as is a key that does not open the bundle's database. A bundle without a key (format 1, or a
    database with none) writes none: the key then comes from $AFCLAUDE_MASTER_KEY or a master.key the owner put there.
    `at` (aware, B5): the database as it was at that moment, from the bundle's active WAL archive (Litestream's restore to
    a moment, wal_archive.restore_to) instead of the bundle's own snapshot; a bundle without an archive or a moment outside
    it is refused. A bundle's WAL archives are kept next to the restored database, never over an existing directory:
    the active one as into/wal-archive.moved-<bundle time> (kind move) or into/wal-archive.restored-<bundle time> (kind
    backup), the kept lineages under their own names (all private), where `rollback --at` finds them (the new install's
    own archive starts empty: Litestream does not continue another database's archive).
    -> {db, manifest, install_epoch, paused, reason, at, archive (the active one's new directory or None), kept (the
    kept lineages' directories), master_key (its id or None)}. `actor`: default this process's principal.
    `password`: of a password-protected bundle (bundle_crypt; the move file, 5e E2). A bundle with a Claude part (export, or
    a move made with --with-claude) is refused unless `claude_into` is given: a new or empty directory the part is staged
    in as config/... and root/... (staging only). `claude` (restore_claude.ClaudeRestore, phase 5d X5, D-187): the real restore of
    that part into a new working root: its preflight runs before anything is written (the host kit has `claude-restore`, host.json
    lists the new root and its config dir), the part is staged in the work area, the database's paths are mapped
    (install.path_map: working_root, driven_sessions, projects, ...) and the mapped members are written through the host kit;
    only then the database is put in place, so a failure leaves the data folder as it was and nothing on the host. The result
    gets `claude`: the restore record.
    The sent files go to into/files, each checked against its hash. A missing or damaged one is an error that names
    it; without_lost_files restores the rest and names them in the result's `lost_files`."""
    import rollback          # (rollback imports this module)
    bundle, into = os.path.abspath(bundle), os.path.abspath(into)
    actor = actor or identity.cli_actor()

    def on_manifest(m: dict[str, Any]) -> None:
        if m.get("rehearsal") and not accept_rehearsal:
            raise BackupError("this is a rehearsal's move file (made of a running install, without a fence or the Claude login), not "
                              "a move or a backup: nothing was restored. Only a rehearsal restores it (--accept-rehearsal)")
        if claude is not None:
            claude.preflight(m)
    os.makedirs(into, exist_ok=True)
    target = os.path.join(into, DB_NAME)
    taken = [p for p in (target, target + "-wal", target + "-shm", target + "-journal") if os.path.lexists(p)]
    if taken:
        raise BackupError(f"{into} already holds a database ({os.path.basename(taken[0])}): a restore never "
                          "overwrites one; choose an empty data directory")
    files_target = os.path.join(into, _files().SUBDIR)
    if os.path.lexists(files_target) and (not os.path.isdir(files_target) or os.listdir(files_target)):
        raise BackupError(f"{files_target} holds files: a restore never writes over them; choose an empty data directory")
    lost: list[str] = []
    bundle_sha = _sha256(bundle) if os.path.isfile(bundle) else ""
    lock_files = [os.path.join(into, rel) for rel in (rollback.RUNNER_LOCK, rollback.WEB_LOCK)]
    made = [p for p in (os.path.dirname(lock_files[0]), *lock_files) if not os.path.lexists(p)]     # removed again at the end: the span's locks leave no files
    try:
        locks = rollback.hold_locks(into, wait=0)
    except rollback.RollbackError as e:
        _remove_made(made)
        raise BackupError(f"a service is running on {into} (its runner or web lock is held): a restore needs a data "
                          f"folder no service uses; stop it first ({e})") from e
    work: str | None = None
    key_target = os.path.join(into, KEY_FILE)
    key_made = linked = claude_made = claude_empty = ok = False
    claude_record: dict[str, Any] | None = None
    try:
        work = tempfile.mkdtemp(prefix=".restore-", dir=into)
        archives = os.path.join(work, "archives")
        key_work = os.path.join(work, KEY_FILE)
        if claude_into is not None and claude is None:
            claude_into = os.path.abspath(claude_into)
            if not os.path.lexists(claude_into):
                claude_made = True
            elif not os.path.isdir(claude_into) or os.listdir(claude_into):
                raise BackupError(f"{claude_into} is not an empty directory: a restore never writes into one that holds files")
            else:
                claude_empty = True
        if claude is not None:
            if claude_into is not None:
                raise BackupError("--claude-into (staging only) and --working-root (the restore) are two different things: give one")
            claude_into = os.path.join(work, "claude-stage")
        sent_work = os.path.join(work, _files().SUBDIR)
        manifest = _read(bundle, work, user_into=sent_work, lost=lost if without_lost_files else None,
                         archives_into=archives, key_into=key_work, space_in=into,
                         allow_claude=claude_into is not None, claude_into=claude_into, password=password,
                         on_manifest=on_manifest)
        if manifest["master_key"] is not None and os.path.lexists(key_target):
            raise BackupError(f"{into} already holds {KEY_FILE}: the bundle carries the install's key and a restore never "
                              "overwrites one; choose an empty data directory")
        if manifest["schema_version"] > store.SCHEMA_VERSION:
            raise BackupError(f"the bundle's schema_version {manifest['schema_version']} is newer than this "
                              f"code's {store.SCHEMA_VERSION}: update the code first")
        stamp_utc = manifest["created_at"].replace("-", "").replace(":", "").replace(".", "")
        lineages: dict[str, str] = {}           # directory in the work area -> its final name in `into`
        for name in sorted(os.listdir(archives)) if os.path.isdir(archives) else []:
            lineages[name] = (name if name != ARCHIVE_DIR else
                              f"{ARCHIVE_DIR}.{'moved' if manifest['kind'] == 'move' else 'restored'}-{stamp_utc}")
        if len(set(lineages.values())) != len(lineages):
            raise BackupError("two of the bundle's WAL archives would be restored under one name "
                              f"({', '.join(sorted(lineages.values()))}): refusing, nothing is placed")
        for final in lineages.values():
            if os.path.lexists(os.path.join(into, final)):
                raise BackupError(f"{os.path.join(into, final)} exists: a restore never overwrites an undo history")
        db = os.path.join(work, DB_NAME)
        moment = manifest["created_at"]
        if at is not None:
            if manifest["wal_archive"] is None:
                raise BackupError("this bundle holds no WAL archive: it can only be restored as of its own time "
                                  f"({manifest['created_at']}); make bundles with `create --with-wal-archive`")
            import wal_archive
            os.remove(db)
            try:
                wal_archive.restore_to(os.path.join(archives, ARCHIVE_DIR), db, at)
            except wal_archive.WalArchiveError as e:
                raise BackupError(f"the bundle can't be restored to {at.isoformat()}: {e}") from e
            moment = wal_archive._iso(at)
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                iid = _meta(conn, "install_id")
            finally:
                conn.close()
            if iid != manifest["install_id"]:
                raise BackupError(f"the archive's database has install_id {iid}, not the bundle's {manifest['install_id']}")
        store.migrate(db)
        if at is not None:      # an earlier moment can name other files than the bundle's own database
            lost = [w["label"] for blob, w in sorted(_user_files(db).items())
                    if not os.path.isfile(os.path.join(sent_work, blob))]
            if lost and not without_lost_files:
                raise BackupError(f"the bundle does not hold the file(s) of that moment: {', '.join(lost[:20])}")
        source = {"install_id": manifest["install_id"], "install_epoch": manifest["install_epoch"],
                  "created_at": moment, "app_version": manifest["app_version"],
                  "schema_version": manifest["schema_version"], "bundle_sha256": bundle_sha,
                  "kind": manifest["kind"]}
        conn = store.connect(db)
        try:
            res = actions.perform(conn, "install.restored", {"source": source}, actor=actor, via=via)
            # every restore: the processes in the bundle never belong to this install (a daily bundle is made while the
            # runner runs: it would boot with no clean exit, its backup run `running` and an old heartbeat, D-257)
            rollback.settle_runner(conn, (f"moved here from another server (bundle of {moment}): its process belongs to "
                                          "the install before the move" if manifest["kind"] == "move" else
                                          f"restored from a backup (bundle of {moment}): its processes belong to the "
                                          "install that was backed up"), actor, via=via, state_actor=identity.runner_actor("restore", conn))
            claude_record = (claude.prepare(conn, manifest, claude_into, actor=actor, via=via) if claude is not None else None)
            sign_ins = conn.execute("SELECT 1 FROM credentials WHERE kind='password' LIMIT 1").fetchone() is not None
            check = _meta(conn, "master_key_check")
            conn.execute("PRAGMA journal_mode=DELETE")       # fold the WAL in: one file to move
        finally:
            conn.close()
        if manifest["master_key"] is not None:
            os.link(key_work, key_target)        # fails if a key appeared at target meanwhile: never overwritten
            key_made = True
        try:
            if check is not None:
                lock = os.path.join(into, "master.key.lock")             # find_key's lock file: left only if it was there
                if not os.path.lexists(lock):
                    made.append(lock)
                _check_restore_key(into, check, manifest["master_key"] is not None)
            if claude is not None:
                claude.write()           # the host kit writes the Claude part: after every check above, the last step that can fail
            try:
                os.link(db, target)      # fails if a database appeared at target meanwhile: never overwritten
            except OSError as e:
                if claude is not None and claude.written:
                    raise BackupError(f"the database could not be placed at {target} ({e.strerror}) after the host kit wrote the "
                                      f"Claude part. {claude.left_on_host()}") from e
                raise
            linked = True
        finally:
            if key_made and not linked:
                os.remove(key_target)
        os.remove(db)
        if os.path.isdir(sent_work):
            os.rename(sent_work, files_target)      # over an empty directory at most
        placed = {n: os.path.join(into, f) for n, f in lineages.items()}
        for n, path in placed.items():
            os.rename(os.path.join(archives, n), path)
        ok = True
        return {"db": target, "manifest": manifest, "install_epoch": res["install_epoch"],
                "paused": res["paused"], "reason": res["reason"], "at": moment, "archive": placed.get(ARCHIVE_DIR),
                "kept": sorted(p for n, p in placed.items() if n != ARCHIVE_DIR),
                "master_key": manifest["master_key"]["key_id"] if manifest["master_key"] is not None else None,
                "claude": claude_record, **({"lost_files": lost} if lost else {}), **({"sign_ins": SIGN_INS_NOTE} if sign_ins else {})}
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if not ok and claude_into is not None and (claude_made or claude_empty):   # the staged Claude part (the login) of a restore that did not finish
            if claude_made:
                shutil.rmtree(claude_into, ignore_errors=True)
            elif os.path.isdir(claude_into):         # it was empty before: empty again
                for n in os.listdir(claude_into):          # best effort: a failure here must not hide the restore's own error
                    p = os.path.join(claude_into, n)
                    if os.path.isdir(p) and not os.path.islink(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        with contextlib.suppress(OSError):
                            os.remove(p)
        _remove_made(made)
        for fd in locks:
            os.close(fd)


def _remove_made(paths: list[str]) -> None:
    """Remove the lock files (and `run/`) a restore created in the target for its span: the data folder holds only what it restored."""
    for p in reversed(paths):
        try:
            os.rmdir(p) if os.path.isdir(p) else os.remove(p)
        except OSError:
            pass


def stamp(db: str | None = None, actor: Optional[str] = None, via: str = "cli") -> dict[str, Any]:
    """install.stamp on the database at db (default store.current_db()): its one-off install_id."""
    conn = store.connect(db)
    try:
        actor = actor or identity.cli_actor(db)
        out: dict[str, Any] = actions.perform(conn, "install.stamp", {}, actor=actor, via=via)
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------- scheduled backups (phase 5c B3, D-287)

BACKUP_SUBDIR = "backups"
FREE_FACTOR = 3             # the free space a run needs, in database (+ WAL) sizes: the snapshot copy, VACUUM's
                            # journal on it and the bundle (about 2.2 x measured)
LOCK_NAME = ".lock"         # flock for the whole of a run: one at a time, and leftovers are only cleaned under it
STAGING_MARKER = ".afclaude-staging"      # in a move's staging directory: {"install_id", "purpose"}: only a marked one is swept
WORK_PREFIX = ".backup-"    # create()'s work directory (a full copy of the database)
FAIL_SUBJECT = "the daily database backup failed"       # stable subject of the alert (owner_text.RULES)
HAND_FAIL_SUBJECT = "a database backup step run by hand failed"
NO_STATE_SUBJECT = "a failed database backup could not be recorded for the dashboard banner"
PROBLEM_SOURCE = "backup"   # backup_problems.source of the bundles (the WAL archive check: "wal_archive")


def backup_dir() -> str:
    """Where the scheduled bundles live: <data dir>/backups, next to the database (data dir permissions;
    the directory itself and every bundle are private to the owner)."""
    return os.path.join(os.path.dirname(os.path.abspath(store.current_db())), BACKUP_SUBDIR)


def tier_for(conn: sqlite3.Connection, now: datetime) -> str:
    """The tier of a scheduled run at `now`: "weekly" when no weekly bundle exists since the latest
    occurrence (UTC midnight, not after `now`) of the setting backup_weekly_day, else "daily" (so the first
    run on or after that weekday is the weekly one, and a missed day moves it to the next run)."""
    want = actions.BACKUP_WEEKDAYS.index(str(actions.get_setting(conn, "backup_weekly_day")))
    day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    day -= timedelta(days=(day.weekday() - want) % 7)
    last = conn.execute("SELECT MAX(created_at) FROM backups WHERE tier='weekly'").fetchone()[0]
    parsed = store.parse_iso(last)
    return "daily" if parsed is not None and parsed >= day else "weekly"


def _check_space(directory: str, db: str) -> None:
    size = os.path.getsize(db) + (os.path.getsize(db + "-wal") if os.path.exists(db + "-wal") else 0)
    new = 0         # the sent files that aren't in the store yet
    live = os.path.join(os.path.dirname(db), _files().SUBDIR)
    if os.path.isdir(live):
        for blob, want in _user_files(db).items():
            if not _is_file_of(os.path.join(directory, STORE, blob), want["size"]):
                new += want["size"]
    free, need = shutil.disk_usage(directory).free, size * FREE_FACTOR + new
    if free < need:
        raise DiskSpaceError(f"not enough free space in {directory} for a backup: {free} bytes free, "
                          f"{need} needed ({FREE_FACTOR} x the database" + (f" and {new} bytes of new files)" if new else ")"))


def _recorded_files(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT file FROM backups")}


def unrecorded(directory: str) -> list[str]:
    """The finished bundles in `directory` that have no `backups` row (a run killed between its rename and its
    record; or one made by hand into this directory). Never deleted by the code: the owner decides."""
    if not os.path.isdir(directory):
        return []
    conn = store.connect()
    try:
        have = _recorded_files(conn)
    finally:
        conn.close()
    return sorted(n for n in os.listdir(directory)
                  if n.startswith("afclaude-backup-") and n.endswith(SUFFIX) and n not in have)


def clean_leftovers(directory: str) -> list[str]:
    """A killed run (the runner's timeout, a deploy restart) leaves its work directory (a copy of the whole
    database) or its `.partial`: remove those, only under the run's flock. Recorded bundles are never touched
    (they are finished files, not work files). -> what was removed."""
    gone: list[str] = []
    for n in sorted(os.listdir(directory)):
        path = os.path.join(directory, n)
        if n.startswith(WORK_PREFIX) and os.path.isdir(path):
            shutil.rmtree(path)
        elif n.startswith("afclaude-backup-") and n.endswith(SUFFIX + ".partial") and os.path.isfile(path):
            os.remove(path)
        else:
            continue
        gone.append(n)
    return gone


def run_scheduled(manual: bool = False, now: Optional[datetime] = None) -> dict[str, Any]:
    """One backup of the live database into backup_dir(), under an exclusive flock (a second run at the same
    time fails): first the leftovers of a killed run are removed, then create (written as .partial, verified,
    renamed), verify the finished file again, make it read-only, record it (backup.record as runner:backup) and,
    unless `manual` (tier "manual", recorded as the caller), prune to backup_keep (backup.prune as
    runner:backup_prune). Any failure raises and keeps every older bundle: an unrecorded bundle this run made is
    removed (a recorded one never), the prune never runs.
    A sent file that is missing or damaged does not stop the bundle: it is made, recorded and pruned as the others
    (prune keeps the last complete one), and then the run fails, naming the files.
    -> {file, tier, size, sha256, deleted: [file, ...], cleaned: [name, ...], unrecorded: [file, ...]}."""
    now = now or store._utcnow()
    out_dir = backup_dir()
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    os.chmod(out_dir, 0o700)
    db = os.path.abspath(store.current_db())
    if not os.path.isfile(db):
        raise BackupError(f"no database at {db}")
    with open(os.path.join(out_dir, LOCK_NAME), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise BackupError(f"another backup is running (it holds {os.path.join(out_dir, LOCK_NAME)})") from e
        return _run_locked(out_dir, db, manual, now)


def _run_locked(out_dir: str, db: str, manual: bool, now: datetime) -> dict[str, Any]:
    cleaned = clean_leftovers(out_dir)
    if cleaned:
        print(f"backup: removed the leftovers of an interrupted run: {', '.join(cleaned)}")
    _check_space(out_dir, db)
    conn = store.connect()
    try:
        tier = "manual" if manual else tier_for(conn, now)
    finally:
        conn.close()
    made = create(out_dir, db)
    path = made["path"]
    recorded = False
    try:
        verify(path)                              # the finished file, not only the .partial it came from
        os.chmod(path, 0o400)                     # write-once on disk too
        record = actions.BACKUP_RECORD_ACTOR if not manual else identity.cli_actor()
        conn = store.connect()
        try:
            actions.perform(conn, "backup.record", {"file": os.path.basename(path), "tier": tier,
                                                    "manifest": made["manifest"], "sha256": made["sha256"],
                                                    "size": made["size"], "directory": out_dir},
                            actor=record, via="runner" if not manual else "cli")
            recorded = True
        finally:
            conn.close()
    except BaseException:
        if not recorded and os.path.exists(path) and not _is_recorded(os.path.basename(path)):
            os.remove(path)                       # unrecorded: this run's own; a recorded bundle never
        raise
    deleted: list[str] = []
    if not manual:
        deleted = prune(actor=actions.BACKUP_PRUNE_ACTOR, via="runner")["deleted"]
    if made.get("lost_files"):
        raise BackupError(f"the database is backed up ({os.path.basename(path)}), but not every file: "
                          f"{_lost(made['lost_files'])}")
    return {"file": os.path.basename(path), "tier": tier, "size": made["size"], "sha256": made["sha256"],
            "deleted": deleted, "cleaned": cleaned, "unrecorded": unrecorded(out_dir)}


def _is_recorded(name: str) -> bool:
    """Is the bundle in the table? A lookup that fails counts as recorded: the file is then kept (and shows
    in `list` as unrecorded if it isn't), never deleted on a guess."""
    try:
        conn = store.connect()
        try:
            return name in _recorded_files(conn)
        finally:
            conn.close()
    except Exception:       # noqa: BLE001 - see the doc: keep the file
        return True


def prune(keep: Optional[int] = None, actor: Optional[str] = None, via: str = "cli") -> dict[str, Any]:
    """backup.prune on the live database: the rows past backup_keep (or `keep`) go first (committed, audited),
    then their files; a file already gone is fine, any other failure to remove one raises BackupError naming
    every file left behind (its row is gone: delete it by hand). The protected floor stays.
    -> {deleted: [file, ...], kept, keep}."""
    conn = store.connect()
    try:
        out: dict[str, Any] = actions.perform(conn, "backup.prune", {"keep": keep},
                                              actor=actor or identity.cli_actor(), via=via)
    finally:
        conn.close()
    left: list[str] = []
    for name in out["deleted"]:
        try:
            os.remove(os.path.join(backup_dir(), name))
        except FileNotFoundError:
            pass
        except OSError as e:
            left.append(f"{name} ({e})")
    clean_store(backup_dir())          # the sent files no kept bundle names any more
    if left:
        raise BackupError("the rows of these backups were deleted (committed) but their files could not be "
                          f"removed, delete them by hand: {'; '.join(left)}")
    return out


def listing() -> list[dict[str, Any]]:
    """The recorded bundles, newest first: file, tier, created_at, size, verified_at, protected; then every
    unrecorded finished bundle in the directory as {file, unrecorded: True}."""
    conn = store.connect()
    try:
        rows = [{k: r[k] for k in ("file", "tier", "created_at", "size", "verified_at", "protected")}
                for r in store.backup_rows(conn)]
    finally:
        conn.close()
    return rows + [{"file": n, "unrecorded": True} for n in unrecorded(backup_dir())]


# ---------------------------------------------------------------- the "a backup failed" state (D-350)

def problem_cause(e: BaseException) -> str:
    """`disk` when the failure is a full disk (the owner can free space), else `other` (backup_problems.cause)."""
    if isinstance(e, DiskSpaceError) or (isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)) \
            or (isinstance(e, sqlite3.OperationalError) and "disk is full" in str(e)):
        return "disk"
    return "other"


def set_problem(source: str, kind: str, cause: str, subject: str, detail: str, *, actor: str, via: str,
                since: Optional[str] = None, failures: Optional[int] = None) -> None:
    """Record a failure of `source` for the banner (actions backup.problem_set). The one door the WAL archive check
    uses too (source `wal_archive`, which passes the streak's own first moment and count: it sets the banner only
    from its Nth failure on)."""
    conn = store.connect()
    try:
        args: dict[str, Any] = {"source": source, "kind": kind, "cause": cause, "subject": subject, "detail": detail}
        if since is not None:
            args["since"] = since
        if failures is not None:
            args["failures"] = failures
        actions.perform(conn, "backup.problem_set", args, actor=actor, via=via)
    finally:
        conn.close()


def clear_problem(source: str, *, actor: str, via: str) -> bool:
    """`source`'s backup worked: its banner goes away (actions backup.problem_clear). -> there was one."""
    conn = store.connect()
    try:
        out: dict[str, Any] = actions.perform(conn, "backup.problem_clear", {"source": source}, actor=actor, via=via)
    finally:
        conn.close()
    return bool(out["cleared"])


def problems() -> list[dict[str, Any]]:
    """The backup problems that hold now, oldest first, each with `last_ok` (the created_at of the newest recorded
    bundle, UTC, or None): the one read of both dashboards' banners."""
    conn = store.connect()
    try:
        rows = store.backup_problem_rows(conn)
        newest = conn.execute("SELECT created_at FROM backups ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return [{**r, "last_ok": newest["created_at"] if newest else None} for r in rows]


def report_failure(kind: str, e: BaseException, *, actor: str, via: str) -> None:
    """A backup failed (D-350): the banner's state first, then the loud part: an ERROR line and an alert
    (failstop.fail with pause=False: automation goes on). Never raises, it is the error path; a state that can't
    be written is alerted on its own (the alert still names the backup failure)."""
    detail = f"{type(e).__name__}: {e}"
    subject = FAIL_SUBJECT if kind == "scheduled" else HAND_FAIL_SUBJECT
    try:
        set_problem(PROBLEM_SOURCE, kind, problem_cause(e), subject, detail, actor=actor, via=via)
    except Exception as e2:     # noqa: BLE001 - the error path: alert instead of raising over the real failure
        failstop.fail("backup", NO_STATE_SUBJECT, f"{type(e2).__name__}: {e2}; the backup failure: {detail}",
                      pause=False)
    failstop.fail("backup", subject, detail, pause=False)


def _reported(kind: str, fn: Callable[[], Any], *, actor: str, via: str, clears: bool = False) -> Any:
    """fn(), a failure reported (report_failure) and raised again, a success that made a bundle (`clears`)
    clearing the banner."""
    try:
        out = fn()
    except Exception as e:      # noqa: BLE001 - every failure is reported the same way, then raised
        report_failure(kind, e, actor=actor, via=via)
        raise
    if clears:
        clear_problem(PROBLEM_SOURCE, actor=actor, via=via)
    return out


def daily_job() -> str:
    """The runner's `backup` job (runner_jobs.backup_tick): run_scheduled, its line for the log. A failure is
    reported here (alert + the banner's state, no pause: D-350) and raised: the runner records it as reported; the
    next success clears the banner."""
    res = _reported("scheduled", run_scheduled, actor=actions.BACKUP_RECORD_ACTOR, via="runner", clears=True)
    line = f"backup {res['file']} ({res['tier']}, {res['size']} bytes)"
    line += f", pruned {', '.join(res['deleted'])}" if res["deleted"] else ", nothing to prune"
    if res["unrecorded"]:
        line += (f"; UNRECORDED bundle(s) in {backup_dir()} (not deleted: a run was killed before it recorded "
                 f"them; delete by hand or keep): {', '.join(res['unrecorded'])}")
    print(line)
    return line


def bundle_password(bundle: str, password_file: str | None) -> bytes | None:
    """The password for `verify`/`restore` of `bundle`: None for a plain bundle (a file given for one is read, so that
    _open_tar refuses it), else the file's or the one typed at a terminal. Never in argv or the environment (D-381)."""
    if password_file is None and not bundle_crypt.is_encrypted(bundle):
        return None
    try:
        return bundle_crypt.password_for(password_file, False, f"{os.path.basename(bundle)}")
    except bundle_crypt.CryptError as e:
        raise BackupError(str(e)) from e


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0].startswith("wal-"):
        import wal_archive
        return wal_archive.main(args)
    if args and args[0] in ("rollback", "maintenance"):
        import rollback
        return rollback.main(args)
    if args and (args[0] == "unfence" or (args[0] == "create" and "--move" in args)):
        import move
        return move.main(args)
    ap = argparse.ArgumentParser(description="The DB backup bundle and its restore (design §11; phase 5c B1). "
                                             "Also wal-status / wal-run / wal-check: the WAL archive (wal_archive.py).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="write a bundle of the database into DIR")
    c.add_argument("--out", required=True, metavar="DIR")
    c.add_argument("--db", default=None, help="database path (default: $AFCLAUDE_DB or $AFCLAUDE_DATA/afclaude.db)")
    c.add_argument("--with-wal-archive", action="store_true",
                   help="also put the WAL archive in the bundle (about a week of changes: big; not for daily bundles)")
    c.add_argument("--with-claude", action="store_true",
                   help="a rehearsal's move file (no fence, the install runs on): the database and the Claude part, "
                        "password-protected; needs --no-credentials (move.py rehearsal_file)")
    c.add_argument("--no-credentials", action="store_true", help="with --with-claude: leave the Claude login out (required)")
    c.add_argument("--password-file", default=None, metavar="FILE",
                   help="with --with-claude: the file holding the move file's password (mode 600); without it asked at a terminal")
    cs = c.add_mutually_exclusive_group()
    cs.add_argument("--accept-selection", default=None, metavar="DIGEST",
                    help="with --with-claude in shared mode: the digest of the selection the owner confirmed")
    cs.add_argument("--confirmed-selection", default=None, metavar="FILE",
                    help="with --with-claude in shared mode: the summary of a selection confirmed earlier")
    v = sub.add_parser("verify", help="check a bundle as a restore would, writing nothing")
    v.add_argument("bundle")
    v.add_argument("--password-file", default=None, metavar="FILE",
                   help="a password-protected bundle (the move file): the file holding its password (mode 600); without it "
                        "the password is asked at a terminal")
    r = sub.add_parser("restore", help="restore a bundle as DIR/afclaude.db (DIR must not hold a database)")
    r.add_argument("bundle")
    r.add_argument("--into", required=True, metavar="DIR")
    r.add_argument("--password-file", default=None, metavar="FILE",
                   help="a password-protected bundle (the move file): the file holding its password (mode 600); without it "
                        "the password is asked at a terminal")
    r.add_argument("--claude-into", default=None, metavar="DIR",
                   help="a bundle with a Claude part: stage it in this new or empty directory (restoring it onto the host is "
                        "phase 5d X5); without this a bundle with a Claude part is refused")
    r.add_argument("--working-root", default=None, metavar="DIR",
                   help="a bundle with a Claude part: the working folder of THIS install (D-187: no default; the bundle's old one is "
                        "shown for reference only): the part is restored into it with the path map (phase 5d X5: AFClaude's config "
                        "dir DIR/.claude-afclaude, the projects' BACKLOG.md into their clones); run in the AFClaude container "
                        "(the host kit's bridge), the host kit must list DIR and its config dir (the owner's installer line is "
                        "printed when it does not)")
    r.add_argument("--accept-rehearsal", action="store_true",
                   help="restore a rehearsal's move file (the cut-over driver's rehearsal only; refused without this)")
    r.add_argument("--without-lost-files", action="store_true",
                   help="restore although a sent file is missing or damaged; the result names them (lost_files)")
    r.add_argument("--at", default=None, metavar="MOMENT",
                   help="the moment inside the bundle's WAL archive, ISO 8601 with a time zone (default: the bundle's own time)")
    s = sub.add_parser("stamp", help="give a database that predates the install marker its install_id")
    s.add_argument("--db", default=None, help="database path (default: $AFCLAUDE_DB or $AFCLAUDE_DATA/afclaude.db)")
    n = sub.add_parser("run", help="make, verify and record one backup in the backup directory now")
    n.add_argument("--manual", action="store_true", help="tier manual, recorded as you, no prune")
    q = sub.add_parser("prune", help="delete the recorded bundles past retention (never the protected floor)")
    q.add_argument("--keep", type=int, default=None, help="newest bundles to keep (default: setting backup_keep)")
    sub.add_parser("list", help="the recorded bundles, newest first")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create" and a.with_claude:
            import move
            opts = move.ClaudeOpts(not a.no_credentials, accept=a.accept_selection,
                                   confirmed=move.confirmed_file(a.confirmed_selection) if a.confirmed_selection else None)
            out: Any = move.rehearsal_file(a.out, a.db, opts, a.password_file, a.with_wal_archive)
        elif a.cmd == "create":
            if a.no_credentials or a.password_file or a.accept_selection or a.confirmed_selection:
                raise BackupError("--no-credentials, --password-file, --accept-selection and --confirmed-selection belong to "
                                  "--with-claude")
            out = create(a.out, a.db, a.with_wal_archive)
            if out.get("lost_files"):
                raise BackupError(f"the bundle {out['path']} holds the database, but not every file: "
                                  f"{_lost(out['lost_files'])}")
        elif a.cmd == "verify":
            pw = bundle_password(a.bundle, a.password_file)
            if os.path.dirname(os.path.abspath(a.bundle)) == backup_dir():     # a bundle of ours: a bad one counts
                out = _reported("verify", lambda: verify(a.bundle, pw, deep=True), actor=identity.cli_actor(), via="cli")
            else:
                out = verify(a.bundle, pw, deep=True)
        elif a.cmd == "restore":
            import rollback
            claude = None
            if a.working_root is not None:
                import restore_claude
                claude = restore_claude.ClaudeRestore(a.working_root)
            out = restore(a.bundle, a.into, at=rollback.parse_at(a.at) if a.at else None,
                          password=bundle_password(a.bundle, a.password_file), claude_into=a.claude_into, claude=claude,
                          accept_rehearsal=a.accept_rehearsal, without_lost_files=a.without_lost_files)
        elif a.cmd == "run":
            out = _reported("manual" if a.manual else "scheduled", lambda: run_scheduled(manual=a.manual),
                            actor=identity.cli_actor(), via="cli", clears=True)
        elif a.cmd == "prune":
            if a.keep is not None and a.keep < 0:
                raise ValueError(f"keep must be a non-negative integer, got {a.keep!r}")
            out = _reported("prune", lambda: prune(a.keep), actor=identity.cli_actor(), via="cli")
        elif a.cmd == "list":
            out = listing()
        else:
            out = stamp(a.db)
    except (BackupError, ValueError, LookupError, store.DBError, sqlite3.Error, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
