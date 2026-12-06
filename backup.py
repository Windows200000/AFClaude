#!/usr/bin/env python3
"""
backup.py: the DB backup bundle and its restore (design §11.1, §11.3; phase 5c step B1 of
docs/phase5c_plan.md).

A bundle is one file, afclaude-backup-<install_id[:8]>-<utc, ms>.tar.gz, with two members (and, with
`create --with-wal-archive`, the WAL archive's files as `wal-archive/...` members, each in the manifest's files):

  - manifest.json: format + format_version, install_id and install_epoch, app_version, schema_version,
    created_at, kind ("backup"), row_counts (every table except sqlite_*, Litestream's _litestream_*
    and virtual tables, whose rows live in their shadow tables), files {name: {sha256, size}},
    master_key (null until the master key exists, 5b) and wal_archive (null, or {files, bytes, oldest_restorable,
    newest} of the WAL archive's members, B5);
  - db/afclaude.db: a consistent snapshot of the database. It is taken with SQLite's online backup
    API in one step (one read transaction) from a read-only connection, so `create` never writes to
    the source; the copy is then checked (integrity_check), VACUUMed and switched to a rollback
    journal, so the member is one self-contained file. (Not VACUUM INTO: the host's SQLite is 3.26.)

Fail fast (D-235): every check that fails raises BackupError and leaves nothing behind that looks
complete: `create` writes <name>.partial, verifies it like a restore would and only then renames it;
`restore` never overwrites a database and moves the restored file into place only after every check
and the audited install.restored action (install_epoch + 1, restored_from, and a paused install when
restore_starts_paused is on, D-173). The bundle is not encrypted (D-287): it holds the whole database,
so it is written mode 0600.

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
    python3 backup.py verify BUNDLE                    # every check of a restore, nothing written
    python3 backup.py restore BUNDLE --into DIR [--at MOMENT]   # DIR/afclaude.db; DIR must not hold a database
    python3 backup.py rollback --at MOMENT [--dry-run] # the live database back to a moment (rollback.py, B5)
    python3 backup.py maintenance status|end           # the write fence a rollback holds (rollback.py)
    python3 backup.py stamp [--db PATH]                # one-off: give an old database its install_id
    python3 backup.py run [--manual]                   # one scheduled-style backup now (--manual: tier manual, no prune)
    python3 backup.py prune [--keep N]                 # delete the recorded bundles past retention (never the floor)
    python3 backup.py list                             # the recorded bundles, newest first, with `protected`
    python3 backup.py wal-status                       # the WAL archive: size, oldest restorable moment, last gap
    (wal-run, wal-check: the runner's Litestream child and its check; wal_archive.py, phase 5c B4, D-175)
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from typing import IO, Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import identity  # noqa: E402  (the default actor: who runs this)
import store  # noqa: E402
import failstop  # noqa: E402  (stdlib only at import: the alert + pause of a failed scheduled backup)

FORMAT = "afclaude-backup"
FORMAT_VERSION = 1
MANIFEST = "manifest.json"
DB_MEMBER = "db/afclaude.db"
MEMBERS = (MANIFEST, DB_MEMBER)                 # the members of every bundle; a WAL archive adds `wal-archive/...` (B5)
ARCHIVE_DIR = "wal-archive"                     # the WAL archive's directory name (wal_archive.ARCHIVE_SUBDIR) and member prefix
ARCHIVE_NAME_RE = re.compile(r"^wal-archive(/[A-Za-z0-9_][A-Za-z0-9._-]*)+$")     # a member of the archive: no `..`, no dot-file
ARCHIVE_KEYS = ("files", "bytes", "oldest_restorable", "newest")
ARCHIVE_COPY_TRIES = 3                          # Litestream deletes files it compacted: a copy that meets one starts again
SUFFIX = ".tar.gz"
DB_NAME = "afclaude.db"
MANIFEST_MAX = 1024 * 1024          # bytes: a manifest is a few kB; anything larger is not ours
CHUNK = 1024 * 1024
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


def row_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """{table: rows} for every ordinary table: not sqlite_*, not Litestream's _litestream_* (it adds
    them to the live database, phase 5c B4), not virtual tables (their rows are in shadow tables)."""
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
        "AND name NOT LIKE '\\_litestream\\_%' ESCAPE '\\' "
        "AND COALESCE(sql, '') NOT LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name")]
    return {n: int(conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0]) for n in names}


def _check_integrity(conn: sqlite3.Connection, what: str) -> None:
    res = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
    if res != ["ok"]:
        raise BackupError(f"{what} fails the integrity check: {'; '.join(map(str, res[:5]))}")


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        return None
    return store.get_meta(conn, key)


def snapshot(src: str, dst: str) -> None:
    """Copy the database at src into the new file dst: one online-backup step from a read-only
    connection (consistent, never writes to src), then integrity-checked, VACUUMed and switched to a
    rollback journal (one file)."""
    if not os.path.isfile(src):
        raise BackupError(f"no database at {src}")
    if os.path.exists(dst):
        raise BackupError(f"{dst} already exists")
    s = sqlite3.connect(pathlib.Path(os.path.abspath(src)).as_uri() + "?mode=ro", uri=True,
                        timeout=store.BUSY_TIMEOUT)
    try:
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
            _check_integrity(d, "the snapshot")
            d.execute("PRAGMA journal_mode=DELETE")
            d.execute("VACUUM")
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
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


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


def _archive_files(root: str) -> list[tuple[str, str]]:
    """[(member name, path)] of every file under the copied archive, sorted; a name outside ARCHIVE_NAME_RE
    (a file Litestream never writes) is an error: the bundle only holds what restore can check."""
    out: list[tuple[str, str]] = []
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            path = os.path.join(dirpath, f)
            name = ARCHIVE_DIR + "/" + os.path.relpath(path, root).replace(os.sep, "/")
            if not ARCHIVE_NAME_RE.match(name):
                raise BackupError(f"the WAL archive holds a file the bundle format does not take: {name!r}")
            out.append((name, path))
    return sorted(out)


def create(out_dir: str, db: str | None = None, with_archive: bool = False) -> dict[str, Any]:
    """Write a bundle of the database `db` (default store.DB_PATH) into out_dir. -> {path, sha256,
    size, manifest}. Refuses a database without meta.install_id (`backup.py stamp` gives it one).
    with_archive: the WAL archive next to the database (<data dir>/wal-archive) goes in as the members
    `wal-archive/...` (design §11.1: a restored or moved install can still roll back within the window); it is
    copied once (mtimes kept: Litestream dates a file by its mtime, so a restore to a moment needs them), checked
    (a restore of its newest moment must pass integrity_check) and its files are in the manifest with their
    checksums and mtimes. No archive, or an unusable one, is an error. Not for the daily bundles: the
    archive is as big as a week of changes (about 1.5 GB), each bundle would hold it again."""
    db = os.path.abspath(db or store.DB_PATH)
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix=WORK_PREFIX, dir=out_dir)
    partial: str | None = None
    try:
        copy = os.path.join(work, DB_NAME)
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
        finally:
            conn.close()
        files: dict[str, dict[str, Any]] = {DB_MEMBER: {"sha256": _sha256(copy), "size": os.path.getsize(copy)}}
        archive_files: list[tuple[str, str]] = []
        wal: dict[str, Any] | None = None
        if with_archive:
            import wal_archive
            src_archive = os.path.join(os.path.dirname(db), ARCHIVE_DIR)
            if not os.path.isdir(src_archive):
                raise BackupError(f"no WAL archive at {src_archive}: nothing to put in the bundle")
            copied = os.path.join(work, ARCHIVE_DIR)
            _copy_archive(src_archive, copied)
            try:
                oldest, newest = wal_archive.window(copied)
                wal_archive.restore_to(copied, os.path.join(work, "archive-check.db"))
            except wal_archive.WalArchiveError as e:
                raise BackupError(f"the WAL archive {src_archive} is not usable: {e}") from e
            archive_files = _archive_files(copied)
            for name, path in archive_files:
                files[name] = {"sha256": _sha256(path), "size": os.path.getsize(path), "mtime": int(os.path.getmtime(path))}
            wal = {"files": len(archive_files), "bytes": sum(os.path.getsize(p) for _n, p in archive_files),
                   "oldest_restorable": wal_archive._iso(oldest), "newest": wal_archive._iso(newest)}
        created = store.now_iso()
        manifest: dict[str, Any] = {
            "format": FORMAT, "format_version": FORMAT_VERSION, "install_id": iid, "install_epoch": epoch,
            "app_version": actions._code_version(), "schema_version": int(raw_version), "created_at": created,
            "kind": "backup", "row_counts": counts, "files": files, "master_key": None, "wal_archive": wal}
        ts = created.replace("-", "").replace(":", "").replace(".", "")     # 20261022T031200123Z (ms)
        final = os.path.join(out_dir, f"afclaude-backup-{iid[:8]}-{ts}{SUFFIX}")
        if os.path.exists(final):
            raise BackupError(f"{final} already exists")
        partial = final + ".partial"
        body = json.dumps(manifest, indent=2, sort_keys=True).encode()
        with _open_private(partial) as fh, tarfile.open(fileobj=fh, mode="w:gz", compresslevel=6) as tar:
            tar.addfile(_tarinfo(MANIFEST, len(body), os.path.getmtime(copy)), io.BytesIO(body))
            with open(copy, "rb") as src:
                tar.addfile(_tarinfo(DB_MEMBER, os.path.getsize(copy), os.path.getmtime(copy)), src)
            for name, path in archive_files:
                with open(path, "rb") as src:
                    tar.addfile(_tarinfo(name, os.path.getsize(path), os.path.getmtime(path)), src)
        verify(partial)
        os.rename(partial, final)
        partial = None
        return {"path": final, "sha256": _sha256(final), "size": os.path.getsize(final), "manifest": manifest}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if partial is not None and os.path.exists(partial):
            os.remove(partial)


def _check_manifest(m: Any) -> dict[str, Any]:
    if not isinstance(m, dict) or set(m) != set(MANIFEST_KEYS):
        raise BackupError(f"the manifest must have exactly the keys {', '.join(MANIFEST_KEYS)}")
    if m["format"] != FORMAT or m["format_version"] != FORMAT_VERSION:
        raise BackupError(f"not an {FORMAT} bundle of format {FORMAT_VERSION} "
                          f"(format {m['format']!r}, version {m['format_version']!r})")
    for k in ("install_id", "created_at", "kind"):
        if not isinstance(m[k], str) or not m[k]:
            raise BackupError(f"manifest.{k} must be a non-empty string")
    for k in ("install_epoch", "schema_version"):
        if isinstance(m[k], bool) or not isinstance(m[k], int) or m[k] < 0:
            raise BackupError(f"manifest.{k} must be a non-negative integer")
    if m["kind"] != "backup":
        raise BackupError(f"manifest.kind {m['kind']!r} is not supported by this code")
    if m["app_version"] is not None and not isinstance(m["app_version"], str):
        raise BackupError("manifest.app_version must be a string or null")
    if m["master_key"] is not None:
        raise BackupError("this bundle carries a master key, which this code can't restore yet")
    counts = m["row_counts"]
    if not isinstance(counts, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
                                               for k, v in counts.items()):
        raise BackupError("manifest.row_counts must map table names to integers")
    files = m["files"]
    if not isinstance(files, dict) or DB_MEMBER not in files:
        raise BackupError(f"manifest.files must list {DB_MEMBER}")
    archive = [n for n in files if n != DB_MEMBER]
    for n in files:
        if n != DB_MEMBER and not (isinstance(n, str) and ARCHIVE_NAME_RE.match(n) and ".." not in n.split("/")):
            raise BackupError(f"manifest.files names {n!r}: only {DB_MEMBER} and {ARCHIVE_DIR}/... are allowed")
        f = files[n]
        keys = {"sha256", "size"} if n == DB_MEMBER else {"sha256", "size", "mtime"}     # an archive file is dated by its mtime
        if (not isinstance(f, dict) or set(f) != keys or not isinstance(f["sha256"], str)
                or len(f["sha256"]) != 64 or isinstance(f["size"], bool) or not isinstance(f["size"], int)
                or ("mtime" in f and (isinstance(f["mtime"], bool) or not isinstance(f["mtime"], int)))):
            raise BackupError(f"manifest.files[{n}] must be {{{', '.join(sorted(keys))}}}")
    w = m["wal_archive"]
    if (w is None) != (not archive):
        raise BackupError("manifest.wal_archive and the wal-archive/... members must be both present or both absent")
    if w is not None and (not isinstance(w, dict) or set(w) != set(ARCHIVE_KEYS) or w["files"] != len(archive)
                          or not isinstance(w["bytes"], int) or not all(isinstance(w[k], str) for k in ARCHIVE_KEYS[2:])):
        raise BackupError(f"manifest.wal_archive must be {{{', '.join(ARCHIVE_KEYS)}}} and count the members")
    return m


def _read(bundle: str, into: str, archive_into: str | None = None) -> dict[str, Any]:
    """Check the bundle and extract its database to into/afclaude.db: exactly the members its manifest lists
    (regular files, fixed names: no path from the archive is ever used), a valid manifest, every member's size and
    sha256, the database's integrity, and its meta and row counts equal to the manifest. The WAL archive's members
    (`wal-archive/...`, B5) are checksummed too and written under archive_into when it is given, else only
    checked. -> the manifest."""
    if not os.path.isfile(bundle):
        raise BackupError(f"no bundle at {bundle}")
    dst = os.path.join(into, DB_NAME)
    try:
        with tarfile.open(bundle, mode="r:gz") as tar:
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
            if sorted(names) != sorted([MANIFEST, *manifest["files"]]):
                raise BackupError(f"the bundle must hold exactly the files its manifest lists (and {MANIFEST}); it holds "
                                  f"{', '.join(repr(n) for n in names[:10])}")
            for name, want in manifest["files"].items():
                member = tar.extractfile(by_name[name])
                if member is None:
                    raise BackupError(f"the member {name} can't be read")
                src: IO[bytes] = member
                target: str | None = dst if name == DB_MEMBER else None
                if name != DB_MEMBER and archive_into is not None:
                    target = os.path.join(archive_into, *name.split("/")[1:])
                    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                h, size = hashlib.sha256(), 0
                out: IO[bytes] | None = _open_private(target) if target is not None else None
                try:
                    for block in iter(lambda: src.read(CHUNK), b""):
                        h.update(block)
                        size += len(block)
                        if out is not None:
                            out.write(block)
                finally:
                    if out is not None:
                        out.close()
                if target is not None and name != DB_MEMBER:
                    os.utime(target, (want["mtime"], want["mtime"]))
                if (h.hexdigest(), size) != (want["sha256"], want["size"]):
                    what = "the database" if name == DB_MEMBER else name
                    raise BackupError(f"{what} in the bundle does not match its manifest (sha256/size): "
                                      "damaged or tampered")
    except (tarfile.TarError, EOFError, OSError) as e:
        raise BackupError(f"the bundle {bundle} can't be read ({e})") from e
    conn = sqlite3.connect(pathlib.Path(dst).as_uri() + "?mode=ro", uri=True)
    try:
        _check_integrity(conn, "the database in the bundle")
        have = (_meta(conn, "install_id"), _meta(conn, "schema_version"), actions.install_epoch(conn))
        if have != (manifest["install_id"], str(manifest["schema_version"]), manifest["install_epoch"]):
            raise BackupError(f"the database's install_id / schema_version / install_epoch {have} do not "
                              "match the manifest")
        counts = row_counts(conn)
    finally:
        conn.close()
    if counts != manifest["row_counts"]:
        diff = sorted(t for t in set(counts) | set(manifest["row_counts"])
                      if counts.get(t) != manifest["row_counts"].get(t))
        raise BackupError(f"row counts differ from the manifest in: {', '.join(diff[:10])}")
    return manifest


def verify(bundle: str) -> dict[str, Any]:
    """Every check a restore makes, into a temporary directory that is removed. -> the manifest."""
    work = tempfile.mkdtemp(prefix="afclaude-verify-")
    try:
        return _read(os.path.abspath(bundle), work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def restore(bundle: str, into: str, actor: Optional[str] = None, via: str = "cli",
            at: Optional[datetime] = None) -> dict[str, Any]:
    """Restore the bundle as into/afclaude.db (design §11.3): refuses when into already holds a
    database; checks everything (_read); refuses a schema newer than this code and migrates an older
    one (store.migrate); then install.restored (audited: install_epoch + 1, restored_from, paused when
    restore_starts_paused is on) and only then moves the file into place.
    `at` (aware, B5): the database as it was at that moment, from the bundle's WAL archive (Litestream's
    restore to a moment, wal_archive.restore_to) instead of the bundle's own snapshot; a bundle without an archive
    or a moment outside it is refused. A bundle's WAL archive is kept next to the restored database as
    into/wal-archive.restored-<bundle time> (private), where `rollback --at` finds it (the new install's own
    archive starts empty: Litestream does not continue another database's archive).
    -> {db, manifest, install_epoch, paused, reason, at, archive}. `actor`: default this process's principal."""
    bundle, into = os.path.abspath(bundle), os.path.abspath(into)
    actor = actor or identity.cli_actor()
    os.makedirs(into, exist_ok=True)
    target = os.path.join(into, DB_NAME)
    taken = [p for p in (target, target + "-wal", target + "-shm", target + "-journal") if os.path.lexists(p)]
    if taken:
        raise BackupError(f"{into} already holds a database ({os.path.basename(taken[0])}): a restore never "
                          "overwrites one; choose an empty data directory")
    bundle_sha = _sha256(bundle) if os.path.isfile(bundle) else ""
    work = tempfile.mkdtemp(prefix=".restore-", dir=into)
    kept: str | None = None
    try:
        archive = os.path.join(work, ARCHIVE_DIR)
        manifest = _read(bundle, work, archive_into=archive)
        if manifest["schema_version"] > store.SCHEMA_VERSION:
            raise BackupError(f"the bundle's schema_version {manifest['schema_version']} is newer than this "
                              f"code's {store.SCHEMA_VERSION}: update the code first")
        db = os.path.join(work, DB_NAME)
        moment = manifest["created_at"]
        if at is not None:
            if manifest["wal_archive"] is None:
                raise BackupError("this bundle holds no WAL archive: it can only be restored as of its own time "
                                  f"({manifest['created_at']}); make bundles with `create --with-wal-archive`")
            import wal_archive
            os.remove(db)
            try:
                wal_archive.restore_to(archive, db, at)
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
        source = {"install_id": manifest["install_id"], "install_epoch": manifest["install_epoch"],
                  "created_at": moment, "app_version": manifest["app_version"],
                  "schema_version": manifest["schema_version"], "bundle_sha256": bundle_sha,
                  "kind": manifest["kind"]}
        conn = store.connect(db)
        try:
            res = actions.perform(conn, "install.restored", {"source": source}, actor=actor, via=via)
            conn.execute("PRAGMA journal_mode=DELETE")       # fold the WAL in: one file to move
        finally:
            conn.close()
        os.link(db, target)          # fails if a database appeared at target meanwhile: never overwritten
        os.remove(db)
        if manifest["wal_archive"] is not None:
            kept = os.path.join(into, f"{ARCHIVE_DIR}.restored-{manifest['created_at'].replace('-', '').replace(':', '').replace('.', '')}")
            os.rename(archive, kept)
        return {"db": target, "manifest": manifest, "install_epoch": res["install_epoch"],
                "paused": res["paused"], "reason": res["reason"], "at": moment, "archive": kept}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def stamp(db: str | None = None, actor: Optional[str] = None, via: str = "cli") -> dict[str, Any]:
    """install.stamp on the database at db (default store.DB_PATH): its one-off install_id."""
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
WORK_PREFIX = ".backup-"    # create()'s work directory (a full copy of the database)
FAIL_SUBJECT = "the daily database backup failed"       # stable subject of the alert (owner_text.RULES)
HAND_FAIL_SUBJECT = "a database backup step run by hand failed"
NO_STATE_SUBJECT = "a failed database backup could not be recorded for the dashboard banner"
PROBLEM_SOURCE = "backup"   # backup_problems.source of the bundles (the WAL archive check: "wal_archive")


def backup_dir() -> str:
    """Where the scheduled bundles live: <data dir>/backups, next to the database (data dir permissions;
    the directory itself and every bundle are private to the owner)."""
    return os.path.join(os.path.dirname(os.path.abspath(store.DB_PATH)), BACKUP_SUBDIR)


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
    free, need = shutil.disk_usage(directory).free, size * FREE_FACTOR
    if free < need:
        raise DiskSpaceError(f"not enough free space in {directory} for a backup: {free} bytes free, "
                          f"{need} needed ({FREE_FACTOR} x the database)")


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
    -> {file, tier, size, sha256, deleted: [file, ...], cleaned: [name, ...], unrecorded: [file, ...]}."""
    now = now or store._utcnow()
    out_dir = backup_dir()
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    os.chmod(out_dir, 0o700)
    db = os.path.abspath(store.DB_PATH)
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


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0].startswith("wal-"):
        import wal_archive
        return wal_archive.main(args)
    if args and args[0] in ("rollback", "maintenance"):
        import rollback
        return rollback.main(args)
    ap = argparse.ArgumentParser(description="The DB backup bundle and its restore (design §11; phase 5c B1). "
                                             "Also wal-status / wal-run / wal-check: the WAL archive (wal_archive.py).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="write a bundle of the database into DIR")
    c.add_argument("--out", required=True, metavar="DIR")
    c.add_argument("--db", default=None, help="database path (default: $AFCLAUDE_DB or data/afclaude.db)")
    c.add_argument("--with-wal-archive", action="store_true",
                   help="also put the WAL archive in the bundle (about a week of changes: big; not for daily bundles)")
    v = sub.add_parser("verify", help="check a bundle as a restore would, writing nothing")
    v.add_argument("bundle")
    r = sub.add_parser("restore", help="restore a bundle as DIR/afclaude.db (DIR must not hold a database)")
    r.add_argument("bundle")
    r.add_argument("--into", required=True, metavar="DIR")
    r.add_argument("--at", default=None, metavar="MOMENT",
                   help="the moment inside the bundle's WAL archive, ISO 8601 with a time zone (default: the bundle's own time)")
    s = sub.add_parser("stamp", help="give a database that predates the install marker its install_id")
    s.add_argument("--db", default=None, help="database path (default: $AFCLAUDE_DB or data/afclaude.db)")
    n = sub.add_parser("run", help="make, verify and record one backup in the backup directory now")
    n.add_argument("--manual", action="store_true", help="tier manual, recorded as you, no prune")
    q = sub.add_parser("prune", help="delete the recorded bundles past retention (never the protected floor)")
    q.add_argument("--keep", type=int, default=None, help="newest bundles to keep (default: setting backup_keep)")
    sub.add_parser("list", help="the recorded bundles, newest first")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create":
            out: Any = create(a.out, a.db, a.with_wal_archive)
        elif a.cmd == "verify":
            if os.path.dirname(os.path.abspath(a.bundle)) == backup_dir():     # a bundle of ours: a bad one counts
                out = _reported("verify", lambda: verify(a.bundle), actor=identity.cli_actor(), via="cli")
            else:
                out = verify(a.bundle)
        elif a.cmd == "restore":
            import rollback
            out = restore(a.bundle, a.into, at=rollback.parse_at(a.at) if a.at else None)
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
