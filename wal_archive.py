#!/usr/bin/env python3
"""
wal_archive.py: the WAL archive of the database (design §11.1; phase 5c step B4 of docs/phase5c_plan.md; D-175).

Litestream (the pinned binary in the image, docker/Dockerfile) streams the database's WAL changes into a file
replica, <data dir>/wal-archive, and takes a full snapshot of the database every half `db_wal_retention_days`; the
archive keeps the retention plus that interval of snapshots and changes, so the database can be restored to any moment of at
least `db_wal_retention_days`, to 5 minutes (exact in the last 5; `litestream restore -timestamp`; `window` / `restore_to` below; the rollback is rollback.py, B5). The runner
supervises Litestream as its child `litestream` (runner.SUPERVISED: `backup.py wal-run`), and every connection
of AFClaude sets `PRAGMA wal_autocheckpoint = 0` (store.connect): Litestream does the checkpoints, because it has to
copy a WAL frame before a checkpoint can drop it.

  wal-run     the supervised child: writes the Litestream config from the settings and becomes the binary
              (os.execv: one process, so a restart can never leave a second Litestream on the same archive)
              with its log in <data dir>/litestream.log (the runner reads a child's output into memory, so a
              long-lived child writes a file); its exit code is Litestream's (the runner logs it with the log's
              tail and starts it again; it tells the owner nothing by itself, D-366: the checks below do)
  wal-check   the runner's `wal_check` job, every minute. A failed check is raised (the run is recorded as
              failed, no alert, nothing paused) and counted; only `db_wal_alert_after_checks` failed checks in a
              row (default 3) are reported to the owner (D-366): one alert and the red banner of the dashboards
              (backup_problems, source `wal_archive`), never a pause of automation (D-350). The next good check
              clears the banner and the count:
                - lag: the newest change in the WAL file (its mtime, while the file holds frames) is not in the
                  archive after `db_wal_lag_alert_s` seconds (Litestream down or hung, or the archive unwritable);
                  not checked, and an archive with no file at all not a failure, for 5 minutes after the runner's
                  start (the new Litestream is starting and may take a snapshot first)
                - archive size / disk: the archive (<data dir>/wal-archive) is past `db_wal_archive_max_mb`, or the
                  data volume has under `db_wal_min_free_mb` free: the archive is the one thing here that grows
                  with time, so it is reported before the disk is full, not after (D-234, D-235, D-366)
                - size: the WAL file is past `db_wal_max_mb` (Litestream normally truncates it at 32 MB; with it
                  down nothing checkpoints): the check runs `PRAGMA wal_checkpoint(TRUNCATE)` itself, so the
                  WAL cannot fill the disk, records the gap (runner_state `wal.gap`) and reports it: Litestream
                  finds the broken WAL on its next sync and takes a new snapshot, so the archive has a gap
                  between its last change and that snapshot (restoring into it gives the state before it)
              then the kept archives beside the active one (`wal-archive.before|restored|moved-<utc>`: the history before
              a rollback, a restore, a move) whose newest moment is older than `db_wal_retention_days` are removed
              (prune_kept); one that can't be read or removed is a failed check (counted like the others, D-366)
  catch_up    (library, not a command) a move's step 6 (move.py, phase 5c B6): Litestream is run once more, as a child of
              the move, until a restore of the archive's newest moment equals the database, then stopped with SIGTERM
  wal-status  the archive's size, number of files and snapshots, the oldest restorable moment, the newest
              replicated one, the WAL file, the retention setting, the last gap and the kept archives with their
              size and window (JSON)

Known limits: the lag check reads the WAL file's mtime, which also moves when a large transaction spills pages to
the WAL and rolls back (nothing to archive): a quiet database after that alerts until its next commit (rare, needs
hundreds of dirty pages). Litestream's own truncating checkpoint (at 32 MB, about every hour at today's write rate)
blocks writers for a moment; the hooks' short lock waits can see a busy error then (they hand back and retry).

Host-side processes (tasks.py, hooks) open the database with store.connect too, so they never checkpoint
either (and a read-only connection never does). Nor does a close: `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` (Python
3.12+; the host's 3.9 lacks it) keeps the last connection to close from deleting the WAL while Litestream is down,
which would make it write the whole database into the archive again at its next start; the runner stops Litestream
last for the same reason (runner.LATE_STOP). A connection of an older checkout still checkpoints at 1000 pages;
Litestream holds a read lock between its own syncs, which stops such a checkpoint from passing the frames it has
not copied, and re-snapshots if one gets through (more disk, no loss).
"""
from __future__ import annotations

import argparse
import contextlib
import glob
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, NoReturn, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import backup  # noqa: E402
import failstop  # noqa: E402
import runner_jobs  # noqa: E402
import store  # noqa: E402

ARCHIVE_SUBDIR = "wal-archive"
CONFIG_NAME = ".litestream.yml"
LOG_NAME = "litestream.log"
LOG_ROTATE_BYTES = 5 * 1024 * 1024      # litestream.log is rotated (once, to .1) at the child's start past this
BIN_ENV = "AFCLAUDE_LITESTREAM"          # the binary's path (default: `litestream` on PATH, where the image has it)
LEVEL_INTERVAL = "5m"                    # the one compaction level: restorable to this precision (the last 5 minutes are exact)
TRUNCATE_PAGES = 8192                    # Litestream's own truncating checkpoint: 32 MB of 4 KB pages (its default is 2 GB)
WAL_HEADER = 32                          # bytes of a WAL file with no frame in it
BOOT_GRACE = timedelta(minutes=5)        # an empty or lagging archive is no failure this long after the runner's start
SYNC_SLACK = timedelta(seconds=2)        # an archive file is stamped to the second: a file this close to the WAL's mtime has it
TRUNCATE_WAIT_MS = 1000                  # the runner's own truncating checkpoint waits this long for readers
LTX_TIMEOUT = 30                         # seconds `litestream ltx` may take
RESTORE_TIMEOUT = 600                    # seconds `litestream restore` may take (a 7-day window of today's database: seconds)
PRUNE_EVERY = timedelta(hours=1)         # kept lineages never change: wal_check lists them to prune this often, not every minute (L4)
PRUNED_STATE = "wal_pruned_at"           # runner_state entry: when the last prune pass succeeded (ISO)
ACTOR = "runner:wal_check"
COMPONENT = "litestream"
FAIL_SOURCE = "wal_archive"              # backup_problems.source of this check (actions backup.problem_set, D-350)
FAIL_KIND = "wal"                        # backup_problems.kind: owner_text.backup_banner words it
FAIL_STATE = "wal_check"                 # runner_state entry: {failures, since, alerted} of the checks in a row (D-366)
ARCHIVE_SIZE_SUBJECT = "the WAL archive is over its size limit"
DISK_SUBJECT = "the data volume is nearly full"
FAIL_SUBJECT = "the continuous database backup keeps failing"      # stable subject of the one alert (owner_text.RULES)
NO_SNAPSHOT = "the WAL archive holds no snapshot"
SNAPSHOT_LEVEL = 9                       # Litestream's level of a full snapshot
CATCH_UP_S = 120.0                       # a move's catch-up: how long Litestream gets to copy the last WAL frames
STOP_WAIT_S = 30.0                       # ... and to end after SIGTERM (its last sync)
CATCH_UP_POLL_S = 0.5
MB = 1024 * 1024
EXIT_REPORTED = runner_jobs.EXIT_REPORTED  # a failure this process dealt with itself


class WalArchiveError(RuntimeError):
    """A check failed: `subject` is one stable line (the alert's subject), `detail` the specifics."""
    def __init__(self, subject: str, detail: str = "") -> None:
        super().__init__(f"{subject}: {detail}" if detail else subject)
        self.subject = subject
        self.detail = detail


def data_dir() -> str:
    return os.path.dirname(os.path.abspath(store.DB_PATH))


def archive_dir() -> str:
    return os.path.join(data_dir(), ARCHIVE_SUBDIR)


def litestream_bin() -> str:
    path = os.environ.get(BIN_ENV) or shutil.which("litestream")
    if not path or not os.access(path, os.X_OK):
        raise WalArchiveError("the Litestream binary is missing",
                              f"set {BIN_ENV} or put `litestream` on the PATH (the image installs it, docker/Dockerfile)")
    return path


def config_text(db: str, archive: str, retention_days: int, truncate_pages: int = TRUNCATE_PAGES) -> str:
    """The Litestream config. A full snapshot every half of `retention_days` and the files kept for the
    retention plus that interval: the oldest kept snapshot is then at least `retention_days` old, so the window is
    never shorter than the setting (up to 1.5 times it), and the archive holds 3-4 snapshots, not one per day
    (the database is ~200 MB, ~100 MB per snapshot; the changes of the window cost about as much again).
    One compaction level, not Litestream's three (30 s, 5 min, 1 h): it keeps the files of every level for the
    whole window, so each level repeats the changes once more; the finest level kept sets how exactly a moment
    can be restored (measured: the newest file at or before it) and, past the first 5 minutes, is the only one.
    JSON strings are valid YAML, so the paths are quoted with json.dumps."""
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    interval = retention_days * 12
    return (f"# generated by wal_archive.py at each start of the runner's Litestream child: do not edit\n"
            f"dbs:\n"
            f"  - path: {json.dumps(db)}\n"
            f"    truncate-page-n: {truncate_pages}\n"
            f"    replica:\n"
            f"      path: {json.dumps(archive)}\n"
            f"levels:\n"
            f"  - interval: {LEVEL_INTERVAL}\n"
            f"snapshot:\n"
            f"  interval: {interval}h\n"
            f"  retention: {retention_days * 24 + interval}h\n"
            f"logging:\n"
            f"  level: info\n"
            f"  stderr: true\n")


def _write_private(path: str, text: str) -> None:
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _retention_days(db: Optional[str] = None) -> int:
    conn = store.connect(db)
    try:
        return int(actions.get_setting(conn, "db_wal_retention_days"))
    finally:
        conn.close()


def prepare(db: Optional[str] = None, directory: Optional[str] = None) -> tuple[str, str, str]:
    """Write the config for the settings of now -> (binary, config path, log path). The archive directory is made
    private (0700: it holds the whole database)."""
    binary = litestream_bin()
    db = db or store.DB_PATH
    directory = directory or data_dir()
    archive = os.path.join(directory, ARCHIVE_SUBDIR)
    os.makedirs(archive, mode=0o700, exist_ok=True)
    cfg = os.path.join(directory, CONFIG_NAME)
    _write_private(cfg, config_text(os.path.abspath(db), archive, _retention_days(db)))
    log = os.path.join(directory, LOG_NAME)
    try:
        if os.path.getsize(log) > LOG_ROTATE_BYTES:
            os.replace(log, log + ".1")
    except FileNotFoundError:
        pass
    return binary, cfg, log


def _tail(path: str, lines: int = 8) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return ""


def run_child() -> NoReturn:
    """`wal-run`: becomes Litestream (os.execv) with the generated config and its output in the log file. It
    never returns: the process IS Litestream, so the runner's SIGTERM reaches it directly (a final sync, then exit)
    and its exit code is the runner's; a restart can not leave an orphan replicating into the same archive."""
    binary, cfg, log = prepare()
    out = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)       # Python ignores it; an ignored signal stays ignored over exec
    os.execv(binary, [binary, "replicate", "-config", cfg])


def log_tail(lines: int = 8) -> str:
    """The end of Litestream's log: what the runner's alert carries when the child exits (its stderr is the file)."""
    return _tail(os.path.join(data_dir(), LOG_NAME), lines)


def ltx_files(archive: str) -> list[dict[str, Any]]:
    """Every file of the archive, every level: [{level, min_txid, max_txid, size, created}] (created: aware
    UTC datetime), by `litestream ltx` (the format stays Litestream's). A missing archive directory is none.
    A relative path is resolved here: `file://` takes an absolute one."""
    archive = os.path.abspath(archive)
    if not os.path.isdir(archive):
        return []
    try:
        proc = subprocess.run([litestream_bin(), "ltx", "-level", "all", f"file://{archive}"], capture_output=True,
                              text=True, timeout=LTX_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as e:
        raise WalArchiveError("the WAL archive could not be read", f"`litestream ltx` took over {LTX_TIMEOUT} s") from e
    if proc.returncode != 0:
        raise WalArchiveError("the WAL archive could not be read",
                              f"`litestream ltx` exited {proc.returncode}: {proc.stderr.strip()[:300]}")
    out: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) != 5:
            raise WalArchiveError("the WAL archive could not be read", f"unexpected `litestream ltx` line: {line!r}")
        level, lo, hi, size, created = parts
        out.append({"level": int(level), "min_txid": lo, "max_txid": hi, "size": int(size),
                    "created": datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)})
    return out


def window(archive: str) -> tuple[datetime, datetime]:
    """The moments `archive` can restore: (the oldest snapshot, the newest file), aware UTC. An archive with no
    snapshot or no file at all can restore nothing, and a directory that does not exist is no archive:
    WalArchiveError. A relative path is resolved against the working directory."""
    archive = os.path.abspath(archive)
    if not os.path.isdir(archive):
        raise WalArchiveError("there is no WAL archive there", f"{archive} is not a directory")
    files = ltx_files(archive)
    snaps = [f["created"] for f in files if f["level"] == SNAPSHOT_LEVEL]
    if not snaps:
        raise WalArchiveError(NO_SNAPSHOT, f"nothing to restore from in {archive}")
    return min(snaps), max(f["created"] for f in files)


def restore_to(archive: str, out: str, at: Optional[datetime] = None) -> None:
    """Restore the database as it was at `at` (aware; None = the newest moment) from `archive` into the new file `out`
    (`litestream restore -timestamp`: the newest archive file at or before it, so the finest level kept, 5 minutes,
    is the precision). A moment outside window(archive), a failed restore and a result that fails
    `PRAGMA integrity_check` raise WalArchiveError; nothing partial is left at `out` on a failure. A relative
    `archive` is resolved against the working directory (a missing one is an error naming the resolved path)."""
    archive = os.path.abspath(archive)
    oldest, newest = window(archive)
    if at is not None and not oldest <= at <= newest + timedelta(seconds=1):
        raise WalArchiveError("that moment is outside the WAL archive",
                              f"{_iso(at)} is not within {_iso(oldest)} .. {_iso(newest)} of {archive}")
    if os.path.lexists(out):
        raise WalArchiveError("the restore target exists", f"{out}: a restore never overwrites a file")
    cmd = [litestream_bin(), "restore", "-o", out]
    if at is not None:
        cmd += ["-timestamp", _iso(at) or ""]
    try:
        proc = subprocess.run(cmd + [f"file://{archive}"], capture_output=True, text=True, timeout=RESTORE_TIMEOUT,
                              check=False)
        if proc.returncode != 0 or not os.path.isfile(out):
            raise WalArchiveError("the WAL archive could not be restored",
                                  f"`litestream restore` exited {proc.returncode}: {proc.stderr.strip()[-300:]}")
        conn = sqlite3.connect(f"file:{out}?mode=ro", uri=True)
        try:
            bad = [str(r[0]) for r in conn.execute("PRAGMA integrity_check")]
        finally:
            conn.close()
        if bad != ["ok"]:
            raise WalArchiveError("the restored database is damaged", f"PRAGMA integrity_check: {'; '.join(bad)[:300]}")
    except subprocess.TimeoutExpired as e:
        raise WalArchiveError("the WAL archive could not be restored", f"`litestream restore` took over {RESTORE_TIMEOUT} s") from e
    except BaseException:
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(out + suffix)
        raise


def _dir_size(path: str) -> tuple[int, int]:
    total = n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except FileNotFoundError:       # Litestream deletes a file after a compaction or at its retention
                continue
            n += 1
    return total, n


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def kept_dirs(directory: str) -> list[str]:
    """The kept archives beside the active one (`wal-archive.before|restored|moved-<utc>`), oldest name first. A
    directory with another name is not ours (never listed, never removed)."""
    return sorted(d for d in glob.glob(os.path.join(glob.escape(directory), ARCHIVE_SUBDIR + ".*"))
                  if os.path.isdir(d) and backup.LINEAGE_RE.match(os.path.basename(d)))


def kept_lineages(directory: str) -> list[dict[str, Any]]:
    """What `wal-status` lists of each kept archive: {name, bytes, files, oldest, newest} (a lineage that can't be read:
    oldest and newest None and `problem`)."""
    out: list[dict[str, Any]] = []
    for d in kept_dirs(directory):
        size, files = _dir_size(d)
        row: dict[str, Any] = {"name": os.path.basename(d), "bytes": size, "files": files, "oldest": None, "newest": None}
        try:
            lo, hi = window(d)
            row.update(oldest=_iso(lo), newest=_iso(hi))
        except WalArchiveError as e:
            row["problem"] = str(e)
        out.append(row)
    return out


def prune_kept(directory: str, now: datetime, retention_days: int) -> list[str]:
    """Remove every kept archive whose newest moment is older than `retention_days` before `now`: the undo history a
    rollback, a restore or a move left behind ages out like the active archive's (D-175, D-349; docs/phase5c_b6_plan.md
    §5). -> the removed names. A kept archive that can't be read, or one that can't be removed, is a WalArchiveError
    (D-235): the check fails and is counted (D-366); nothing is guessed about what is safe to delete."""
    bounds = actions.SETTINGS["db_wal_retention_days"].bounds
    assert bounds is not None
    low, high = int(bounds[0]), int(bounds[1])
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not low <= retention_days <= high:
        raise WalArchiveError("the WAL retention is out of range, so no kept archive is removed",
                              f"db_wal_retention_days is {retention_days!r}, allowed {low}..{high}: fix the setting")
    cutoff = now - timedelta(days=retention_days)
    removed: list[str] = []
    for d in kept_dirs(directory):
        try:
            _lo, hi = window(d)
        except WalArchiveError as e:
            raise WalArchiveError(f"the kept WAL archive {os.path.basename(d)} can't be read", f"{e}: look at it, then "
                                  f"remove it by hand or fix it ({d})") from e
        if hi >= cutoff:
            continue
        try:
            shutil.rmtree(d)
        except OSError as e:
            raise WalArchiveError(f"the kept WAL archive {os.path.basename(d)} could not be removed",
                                  f"{type(e).__name__}: {e} (its newest moment {_iso(hi)} is past the {retention_days} "
                                  "day retention)") from e
        removed.append(os.path.basename(d))
    return removed


def status(conn: Any, db: Optional[str] = None, archive: Optional[str] = None) -> dict[str, Any]:
    """What `wal-status` prints (F10 shows it next to the setting): the archive's size on disk, its files and
    snapshots, the oldest restorable moment (the oldest snapshot) and the newest replicated one, the WAL file and
    the database, the setting and the last gap."""
    db = db or store.DB_PATH
    archive = archive or archive_dir()
    files = ltx_files(archive)
    snaps = [f["created"] for f in files if f["level"] == SNAPSHOT_LEVEL]
    newest = max((f["created"] for f in files), default=None)
    size, n = _dir_size(archive) if os.path.isdir(archive) else (0, 0)
    gap = actions.runner_state_get(conn).get("wal", {}).get("gap")
    return {"kept": kept_lineages(os.path.dirname(os.path.abspath(archive))), "archive": archive, "archive_bytes": size, "archive_files": n, "snapshots": len(snaps),
            "oldest_restorable": _iso(min(snaps, default=None)), "newest_replicated": _iso(newest),
            "retention_days": actions.get_setting(conn, "db_wal_retention_days"),
            "wal_bytes": _file_size(db + "-wal"), "wal_max_bytes": int(actions.get_setting(conn, "db_wal_max_mb")) * MB,
            "db_bytes": _file_size(db), "last_gap": gap,
            "failed_checks_in_a_row": int(_fail_state(conn).get("failures") or 0)}


def _booting(conn: Any, now: datetime) -> bool:
    """The runner started under BOOT_GRACE ago: after a deploy the new Litestream may first take a snapshot."""
    started = _runner_started(conn)
    return started is not None and now - started <= BOOT_GRACE


def _runner_started(conn: Any) -> Optional[datetime]:
    boot = actions.runner_state_get(conn).get("boot")
    return store.parse_iso(boot["started_at"]) if isinstance(boot, dict) and isinstance(boot.get("started_at"), str) \
        else None


def behind(db: str, newest: datetime, now: datetime) -> tuple[bool, float]:
    """The lag rule of `check`, for a database whose WAL holds frames: (behind, waited_s). behind: the newest change in
    the WAL file (its mtime) is not in the archive, whose newest file is from `newest` (SYNC_SLACK: the archive's
    files are stamped to the second); waited_s: how long that change has waited (0 when not behind)."""
    written = datetime.fromtimestamp(os.path.getmtime(db + "-wal"), timezone.utc)
    if written - newest > SYNC_SLACK:
        return True, max(0.0, (now - written).total_seconds())
    return False, 0.0


def check(conn: Any, now: Optional[datetime] = None, db: Optional[str] = None,
          archive: Optional[str] = None) -> dict[str, Any]:
    """The lag and size checks (module doc). -> {wal_bytes, lag_s, newest, judged}; raises WalArchiveError.
    judged False: the boot grace skipped the lag / empty-archive check, so this result says nothing about it
    (it is neither a good nor a failed check: check_job leaves the count alone)."""
    now = now or datetime.now(timezone.utc)
    db = db or store.DB_PATH
    archive = archive or archive_dir()
    wal = db + "-wal"
    wal_bytes = _file_size(wal)
    limit = int(actions.get_setting(conn, "db_wal_max_mb")) * MB
    if wal_bytes > limit:
        # the truncating checkpoint waits for readers and holds the writer lock meanwhile: not longer than a hook
        # waits for the lock (1-2 s), or a normal write fails during it
        old_wait = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        conn.execute(f"PRAGMA busy_timeout={min(old_wait, TRUNCATE_WAIT_MS)}")
        try:
            busy, _log, _done = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            conn.execute(f"PRAGMA busy_timeout={old_wait}")
        if busy:
            raise WalArchiveError("the database WAL is over its size limit and could not be checkpointed",
                                  f"{wal_bytes / MB:.0f} MB, limit {limit // MB} MB: a connection holds it open")
        gap = {"at": _iso(now), "wal_bytes": wal_bytes, "limit_bytes": limit}
        actions.runner_state_put(conn, {"wal": {"gap": gap}}, actor=ACTOR, via="runner")
        raise WalArchiveError("the database WAL passed its size limit and the runner checkpointed it",
                              f"{wal_bytes / MB:.0f} MB, limit {limit // MB} MB: Litestream was not keeping it small. "
                              "The WAL archive has a gap until Litestream's next snapshot (wal-status shows it)")
    archive_max = int(actions.get_setting(conn, "db_wal_archive_max_mb")) * MB
    archive_bytes = _dir_size(archive)[0] if os.path.isdir(archive) else 0
    if archive_bytes > archive_max:
        raise WalArchiveError(ARCHIVE_SIZE_SUBJECT,
                              f"{archive_bytes / MB:.0f} MB, limit {archive_max // MB} MB (db_wal_archive_max_mb): "
                              "lower db_wal_retention_days or raise the limit and the free space")
    floor = int(actions.get_setting(conn, "db_wal_min_free_mb")) * MB
    free = shutil.disk_usage(os.path.dirname(os.path.abspath(db))).free
    if free < floor:
        raise WalArchiveError(DISK_SUBJECT,
                              f"{free // MB} MB free, floor {floor // MB} MB (db_wal_min_free_mb); the WAL archive "
                              f"holds {archive_bytes // MB} MB: free space or lower db_wal_retention_days")
    files = ltx_files(archive)
    newest = max((f["created"] for f in files), default=None)
    lag = 0.0
    booting = _booting(conn, now)
    judged = not (booting and (newest is None or wal_bytes > WAL_HEADER))
    if newest is None:
        if not booting:
            raise WalArchiveError("the WAL archive is empty", f"{archive} holds no file: Litestream has not written one")
    elif wal_bytes > WAL_HEADER and not booting:
        lag = behind(db, newest, now)[1]
    allowed = int(actions.get_setting(conn, "db_wal_lag_alert_s"))
    if lag > allowed:
        raise WalArchiveError("the WAL archive lags behind the database",
                              f"the newest change has waited {lag:.0f} s (limit {allowed} s); the archive's newest "
                              f"file is from {_iso(newest)}")
    return {"wal_bytes": wal_bytes, "lag_s": lag, "newest": _iso(newest), "judged": judged}


def _wal_lags(db: str, newest: datetime) -> bool:
    """Does the WAL file of `db` hold a change that the archive (newest file from `newest`) does not? (The lag rule of
    `check`, SYNC_SLACK wide: a cheap pre-filter for catch_up, not proof.)"""
    try:
        return _file_size(db + "-wal") > WAL_HEADER and behind(db, newest, datetime.now(timezone.utc))[0]
    except FileNotFoundError:       # the WAL went away between the two looks (a checkpoint truncated it): nothing is behind
        return False


def _archive_holds(db: str, archive: str, directory: str) -> bool:
    """Does the archive's newest moment hold the database's rows (row counts and content digest of every table)? The
    proof catch_up waits for: the lag rule's 2-second slack can call an archive caught up that misses the last frames."""
    work = tempfile.mkdtemp(prefix=".catch-up-", dir=directory)
    try:
        out = os.path.join(work, backup.DB_NAME)
        restore_to(archive, out)
        a = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        b = sqlite3.connect(f"file:{out}?mode=ro", uri=True)
        try:
            return not backup._differing_tables(a, b)
        finally:
            a.close()
            b.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


PR_SET_PDEATHSIG = 1                     # linux/prctl.h


def _die_with_parent(parent: int, prctl: Callable[..., int]) -> None:
    """preexec_fn of the catch-up's Litestream: SIGKILL when the parent (the move process, pid `parent`) dies, so a move
    killed on the host (SIGKILL, the OOM killer) can't leave Litestream running on the fenced old database. A parent that
    already died between fork and here is seen by getppid (the signal would never come); the parent's own pid is
    compared, as a move run as pid 1 of a one-off container is its child's legitimate parent."""
    if prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
        os._exit(127)


def spawn_child(argv: list[str], out: int) -> "subprocess.Popen[bytes]":
    """The catch-up's Litestream (stdout and stderr to the fd `out`), tied to this process's life (_die_with_parent).
    prctl is looked up here, before the fork: the child only makes the call (no library loading between fork and exec)."""
    import ctypes
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    me = os.getpid()
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                            preexec_fn=lambda: _die_with_parent(me, prctl))


def _stop_child(proc: "subprocess.Popen[bytes]", wait: float) -> int:
    """SIGTERM to Litestream (its final sync), then a bounded wait; one that does not end is killed (D-234: an error,
    never a wait without end). -> its exit code. Split out so that tests patch the signal."""
    proc.terminate()
    try:
        return proc.wait(wait)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise WalArchiveError("Litestream did not stop", f"it was still running {wait:g} s after SIGTERM and was killed") from None


def catch_up(db: str, directory: str, timeout: float = CATCH_UP_S, stop_wait: float = STOP_WAIT_S,
             poll: float = CATCH_UP_POLL_S, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], object] = time.sleep) -> dict[str, Any]:
    """A move's step 6 (docs/phase5c_b6_plan.md §3): with the fence up and no runner left, Litestream is run once more
    on `db` (the config `prepare` writes, the archive <directory>/wal-archive, as a child of this process) until the
    archive's newest moment holds the database's rows (the lag rule of `check` as a pre-filter, then `_archive_holds`:
    a restore of the newest moment compared with the database), then stopped with SIGTERM (its last sync; Litestream
    ends by the signal, which is its normal end). A binary that is missing, a timeout, a child that exits before it is
    stopped or ends any other way, is a WalArchiveError (D-234: the move fails, nothing is carried that would leave a
    hole). -> {newest, waited_s}."""
    binary, cfg, log = prepare(db, directory)
    archive = os.path.join(directory, ARCHIVE_SUBDIR)
    out = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        proc = spawn_child([binary, "replicate", "-config", cfg], out)
    finally:
        os.close(out)
    started = clock()
    last = "no snapshot in the archive yet"
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                raise WalArchiveError("Litestream ended before the archive was caught up",
                                      f"exit {rc}: {_tail(log, 4).strip()[-300:]}")
            files = ltx_files(archive)
            newest = max((f["created"] for f in files), default=None)
            if newest is not None and any(f["level"] == SNAPSHOT_LEVEL for f in files):
                last = f"the newest file is from {_iso(newest)} and the WAL holds a change after it"
                if not _wal_lags(db, newest):
                    try:
                        if _archive_holds(db, archive, directory):
                            break
                        last = f"the archive's newest moment (file from {_iso(newest)}) differs from the database"
                    except WalArchiveError as e:      # a restore that met a file Litestream just compacted: try again
                        last = str(e)
            if clock() - started > timeout:
                raise WalArchiveError("the WAL archive did not catch up", f"{timeout:g} s after Litestream started: "
                                      f"{last}: {_tail(log, 3).strip()[-300:]}")
            sleep(poll)
        code = _stop_child(proc, stop_wait)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise
    if code not in (0, -signal.SIGTERM):    # Litestream re-raises SIGTERM after its last sync: that is its end
        raise WalArchiveError("Litestream's last sync failed", f"exit {code}: {_tail(log, 4).strip()[-300:]}")
    newest = max(f["created"] for f in ltx_files(archive))
    return {"newest": _iso(newest), "waited_s": round(clock() - started, 1)}


def _fail_state(conn: Any) -> dict[str, Any]:
    st = actions.runner_state_get(conn).get(FAIL_STATE)
    return st if isinstance(st, dict) else {}


def problem_cause(e: WalArchiveError) -> str:
    """`disk` when the owner can fix it by freeing space (the volume or the archive's budget), else `other`."""
    return "disk" if e.subject in (DISK_SUBJECT, ARCHIVE_SIZE_SUBJECT) else "other"


def note_failure(conn: Any, e: WalArchiveError, now: Optional[datetime] = None) -> int:
    """A check failed (D-366): count it. Below `db_wal_alert_after_checks` failures in a row it is only logged
    (stderr: the job's log), the owner sees nothing. From that many on the red banner is set (backup.set_problem,
    source `wal_archive`; its "since" and count are the streak's, from its first failure, and every further
    failure updates it) and ONE alert goes out (failstop.fail with pause=False: automation is never paused for
    this, D-350). A banner that can't be set is alerted once per streak too. -> the failures in a row now."""
    now = now or datetime.now(timezone.utc)
    st = _fail_state(conn)
    n = int(st.get("failures") or 0) + 1
    since = st["since"] if isinstance(st.get("since"), str) else _iso(now)
    alerted, banner_alerted = bool(st.get("alerted")), bool(st.get("banner_alerted"))
    limit = int(actions.get_setting(conn, "db_wal_alert_after_checks"))
    detail = f"{e.subject}: {e.detail}" if e.detail else e.subject
    print(f"{COMPONENT}: check failed ({n} in a row, reported to the owner from {limit}): {detail}", file=sys.stderr)
    if n >= limit:
        try:
            backup.set_problem(FAIL_SOURCE, FAIL_KIND, problem_cause(e), FAIL_SUBJECT, detail, actor=ACTOR, via="runner",
                               since=since, failures=n)
        except Exception as e2:     # noqa: BLE001 - alerted (once per streak), not swallowed: the banner is how the owner sees it
            if not banner_alerted:
                failstop.fail(COMPONENT, backup.NO_STATE_SUBJECT, f"{type(e2).__name__}: {e2}; the failure: {detail}",
                              pause=False)
                banner_alerted = True
        if not alerted:
            failstop.fail(COMPONENT, FAIL_SUBJECT, f"{n} checks in a row failed, the last: {detail}", pause=False)
            alerted = True
    actions.runner_state_put(conn, {FAIL_STATE: {"failures": n, "since": since, "alerted": alerted,
                                                 "banner_alerted": banner_alerted}}, actor=ACTOR, via="runner")
    return n


def note_ok(conn: Any) -> int:
    """A check passed: the count of failures in a row goes back to zero and the banner (if it was set) goes away
    by itself (backup.clear_problem). -> the failures that were in a row."""
    st = _fail_state(conn)
    n = int(st.get("failures") or 0)
    if n:
        backup.clear_problem(FAIL_SOURCE, actor=ACTOR, via="runner")
        actions.runner_state_put(conn, {FAIL_STATE: None}, actor=ACTOR, via="runner")
    return n


def prune_due(conn: Any, now: Optional[datetime] = None) -> list[str]:
    """prune_kept, but at most once per PRUNE_EVERY: a kept archive never changes, and listing each one with
    `litestream ltx` (about 3,000 files after a move) every minute would only make the check slow. The pass is stamped
    (runner_state PRUNED_STATE) when it succeeded; a failed one is not, so it fails again at the next check and the
    streak of failed checks (D-366) is not broken by a pass that skipped the work. A retention that is not a number is
    a WalArchiveError (counted like the range check, R3). -> the removed names ([] when it was not due)."""
    now = now or store._utcnow()
    last = actions.runner_state_get(conn).get(PRUNED_STATE)
    if isinstance(last, str):
        try:
            if timedelta(0) <= now - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < PRUNE_EVERY:
                return []           # (a stamp in the future, from a clock set back, counts as due)
        except ValueError:
            pass                    # an unreadable stamp is only "never pruned": the pass runs and writes a good one
    try:
        raw = actions.get_setting(conn, "db_wal_retention_days")
    except ValueError as e:         # the saved JSON can't be parsed (json.JSONDecodeError)
        raise WalArchiveError("the WAL retention can't be read, so no kept archive is removed",
                              f"db_wal_retention_days is saved as text that is not valid JSON ({e}): fix the setting") from e
    if isinstance(raw, bool) or not isinstance(raw, int):       # int(True) is 1 day: it would delete kept history
        raise WalArchiveError("the WAL retention is not a number, so no kept archive is removed",
                              f"db_wal_retention_days is {raw!r}: fix the setting")
    days = raw
    removed = prune_kept(data_dir(), now, days)
    actions.runner_state_put(conn, {PRUNED_STATE: _iso(now)}, actor=ACTOR, via="runner")
    return removed


def check_job() -> str:
    """The runner's `wal_check` job (runner_jobs.wal_check_tick): check(), its line for the log. A failed check is
    counted (note_failure: reported to the owner only after several in a row, D-366) and raised, so the run is
    recorded as failed; runner_jobs.Reported tells the runner it was dealt with here, so it adds no alert of its
    own (exit EXIT_REPORTED). A result the boot grace did not judge changes no count and no banner."""
    conn = store.connect()
    try:
        try:
            res = check(conn)
            pruned = prune_due(conn)
        except WalArchiveError as e:
            note_failure(conn, e)
            raise runner_jobs.Reported(str(e)) from e
        back = note_ok(conn) if res["judged"] else 0
    finally:
        conn.close()
    line = f"wal {res['wal_bytes'] / MB:.1f} MB, archive lag {res['lag_s']:.0f} s, newest change {res['newest']}"
    if pruned:
        line += f"; removed kept undo history past the retention: {', '.join(pruned)}"
    if not res["judged"]:
        line += "; the lag check is not judged yet (the runner has just started)"
    if back:
        line += f"; ok again after {back} failed check(s) in a row"
    print(line)
    return line


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The WAL archive (design §11.1; phase 5c B4).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("wal-run", help="the runner's supervised child: Litestream with the generated config")
    sub.add_parser("wal-check", help="the lag and size checks once (a failure is counted; alert + banner after several in a row)")
    sub.add_parser("wal-status", help="archive size, oldest restorable moment, WAL size, last gap (JSON)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "wal-run":
            run_child()
        if a.cmd == "wal-check":
            check_job()
            return 0
        conn = store.connect()
        try:
            print(json.dumps(status(conn), indent=2, sort_keys=True))
        finally:
            conn.close()
    except runner_jobs.Reported as e:       # wal-check: counted and reported as it should be (check_job)
        print(f"error: {e}", file=sys.stderr)
        return EXIT_REPORTED
    except WalArchiveError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (store.DBError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
