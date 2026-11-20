#!/usr/bin/env python3
"""
wal_archive.py: the WAL archive of the database (design §11.1; phase 5c step B4 of docs/phase5c_plan.md; D-175).

Litestream (the pinned binary in the image, docker/Dockerfile) streams the database's WAL changes into a file
replica, <data dir>/wal-archive, and takes a full snapshot of the database every half `db_wal_retention_days`; the
archive keeps the retention plus that interval of snapshots and changes, so the database can be restored to any moment of at
least `db_wal_retention_days`, to 5 minutes (exact in the last 5; `litestream restore -timestamp`; the rollback itself is step B5). The runner
supervises Litestream as its child `litestream` (runner.SUPERVISED: `backup.py wal-run`), and every connection
of AFClaude sets `PRAGMA wal_autocheckpoint = 0` (store.connect): Litestream does the checkpoints, because it has to
copy a WAL frame before a checkpoint can drop it.

  wal-run     the supervised child: writes the Litestream config from the settings and runs the binary with its
              log in <data dir>/litestream.log (the runner reads a child's output into memory, so a
              long-lived child writes a file); it ends with Litestream's exit code (the runner alerts, pauses
              and starts it again, D-235)
  wal-check   the runner's `wal_check` job, every minute (D-235: a failure is failstop.fail("litestream", ...),
              alert + pause, and raised):
                - lag: the newest change in the WAL file (its mtime, while the file holds frames) is not in the
                  archive after `db_wal_lag_alert_s` seconds (Litestream down or hung, or the archive unwritable);
                  an archive with no file at all counts once the runner has been up for 5 minutes
                - size: the WAL file is past `db_wal_max_mb` (Litestream normally truncates it at 32 MB; with it
                  down nothing checkpoints): the check runs `PRAGMA wal_checkpoint(TRUNCATE)` itself, so the
                  WAL cannot fill the disk, records the gap (runner_state `wal.gap`) and reports it: Litestream
                  finds the broken WAL on its next sync and takes a new snapshot, so the archive has a gap
                  between its last change and that snapshot (restoring into it gives the state before it)
  wal-status  the archive's size, number of files and snapshots, the oldest restorable moment, the newest
              replicated one, the WAL file, the retention setting and the last gap (JSON)

Host-side processes (tasks.py, hooks) open the database with store.connect too, so they never checkpoint
either (and a read-only connection never does). A connection of an older checkout still checkpoints at 1000 pages;
Litestream holds a read lock between its own syncs, which stops such a checkpoint from passing the frames it has
not copied, and re-snapshots if one gets through (more disk, no loss).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import FrameType
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import failstop  # noqa: E402
import store  # noqa: E402

ARCHIVE_SUBDIR = "wal-archive"
CONFIG_NAME = ".litestream.yml"
LOG_NAME = "litestream.log"
LOG_ROTATE_BYTES = 5 * 1024 * 1024      # litestream.log is rotated (once, to .1) at the child's start past this
BIN_ENV = "AFCLAUDE_LITESTREAM"          # the binary's path (default: `litestream` on PATH, where the image has it)
LEVEL_INTERVAL = "5m"                    # the one compaction level: restorable to this precision (the last 5 minutes are exact)
TRUNCATE_PAGES = 8192                    # Litestream's own truncating checkpoint: 32 MB of 4 KB pages (its default is 2 GB)
WAL_HEADER = 32                          # bytes of a WAL file with no frame in it
BOOT_GRACE = timedelta(minutes=5)        # an empty archive is no failure this long after the runner's start
SYNC_SLACK = timedelta(seconds=2)        # an archive file is stamped to the second: a file this close to the WAL's mtime has it
LTX_TIMEOUT = 30                         # seconds `litestream ltx` may take
ACTOR = "runner:wal_check"
COMPONENT = "litestream"
SNAPSHOT_LEVEL = 9                       # Litestream's level of a full snapshot
MB = 1024 * 1024
EXIT_REPORTED = 3                        # runner_jobs.EXIT_REPORTED: a failure this process reported itself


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


def _retention_days() -> int:
    conn = store.connect()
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
    _write_private(cfg, config_text(os.path.abspath(db), archive, _retention_days()))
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


def run_child(args: Optional[list[str]] = None) -> int:
    """`wal-run`: Litestream with the generated config, its output in the log file; returns its exit code (a
    clean one too: the child has no end of its own, so any exit is unexpected to the runner). SIGTERM / SIGINT
    go on to it (it syncs once more, then exits). `args` replaces `replicate` (tests)."""
    binary, cfg, log = prepare()
    with open(log, "ab") as out:
        proc = subprocess.Popen([binary, *(args or ["replicate"]), "-config", cfg], stdin=subprocess.DEVNULL,
                                stdout=out, stderr=out)

        def forward(signum: int, _frame: Optional[FrameType]) -> None:
            proc.send_signal(signum)

        signal.signal(signal.SIGTERM, forward)
        signal.signal(signal.SIGINT, forward)
        code = proc.wait()
    if code != 0:
        sys.stderr.write(_tail(log))
    return code if code >= 0 else 128 - code


def ltx_files(archive: str) -> list[dict[str, Any]]:
    """Every file of the archive, every level: [{level, min_txid, max_txid, size, created}] (created: aware
    UTC datetime), by `litestream ltx` (the format stays Litestream's). A missing archive directory is none."""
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


def _dir_size(path: str) -> tuple[int, int]:
    total = n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            n += 1
            total += os.path.getsize(os.path.join(root, f))
    return total, n


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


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
    return {"archive": archive, "archive_bytes": size, "archive_files": n, "snapshots": len(snaps),
            "oldest_restorable": _iso(min(snaps, default=None)), "newest_replicated": _iso(newest),
            "retention_days": actions.get_setting(conn, "db_wal_retention_days"),
            "wal_bytes": _file_size(db + "-wal"), "wal_max_bytes": int(actions.get_setting(conn, "db_wal_max_mb")) * MB,
            "db_bytes": _file_size(db), "last_gap": gap}


def _runner_started(conn: Any) -> Optional[datetime]:
    boot = actions.runner_state_get(conn).get("boot")
    return store.parse_iso(boot["started_at"]) if isinstance(boot, dict) and isinstance(boot.get("started_at"), str) \
        else None


def check(conn: Any, now: Optional[datetime] = None, db: Optional[str] = None,
          archive: Optional[str] = None) -> dict[str, Any]:
    """The lag and size checks (module doc). -> {wal_bytes, lag_s, newest}; raises WalArchiveError."""
    now = now or datetime.now(timezone.utc)
    db = db or store.DB_PATH
    archive = archive or archive_dir()
    wal = db + "-wal"
    wal_bytes = _file_size(wal)
    limit = int(actions.get_setting(conn, "db_wal_max_mb")) * MB
    if wal_bytes > limit:
        busy, _log, _done = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise WalArchiveError("the database WAL is over its size limit and could not be checkpointed",
                                  f"{wal_bytes / MB:.0f} MB, limit {limit // MB} MB: a connection holds it open")
        gap = {"at": _iso(now), "wal_bytes": wal_bytes, "limit_bytes": limit}
        actions.runner_state_put(conn, {"wal": {"gap": gap}}, actor=ACTOR, via="runner")
        raise WalArchiveError("the database WAL passed its size limit and the runner checkpointed it",
                              f"{wal_bytes / MB:.0f} MB, limit {limit // MB} MB: Litestream was not keeping it small. "
                              "The WAL archive has a gap until Litestream's next snapshot (wal-status shows it)")
    files = ltx_files(archive)
    newest = max((f["created"] for f in files), default=None)
    lag = 0.0
    if newest is None:
        started = _runner_started(conn)
        if started is None or now - started > BOOT_GRACE:
            raise WalArchiveError("the WAL archive is empty", f"{archive} holds no file: Litestream has not written one")
    elif wal_bytes > WAL_HEADER:
        written = datetime.fromtimestamp(os.path.getmtime(wal), timezone.utc)
        if written - newest > SYNC_SLACK:       # the newest change in the WAL is not in the archive (yet)
            lag = max(0.0, (now - written).total_seconds())
    allowed = int(actions.get_setting(conn, "db_wal_lag_alert_s"))
    if lag > allowed:
        raise WalArchiveError("the WAL archive lags behind the database",
                              f"the newest change has waited {lag:.0f} s (limit {allowed} s); the archive's newest "
                              f"file is from {_iso(newest)}")
    return {"wal_bytes": wal_bytes, "lag_s": lag, "newest": _iso(newest)}


def check_job() -> str:
    """The runner's `wal_check` job (runner_jobs.wal_check_tick): check(), its line for the log. A failure is
    reported here, failstop.fail (alert + pause, D-235), and raised: the runner records it as reported."""
    conn = store.connect()
    try:
        try:
            res = check(conn)
        except WalArchiveError as e:
            failstop.fail(COMPONENT, e.subject, e.detail)
            raise
    finally:
        conn.close()
    line = f"wal {res['wal_bytes'] / MB:.1f} MB, archive lag {res['lag_s']:.0f} s, newest change {res['newest']}"
    print(line)
    return line


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The WAL archive (design §11.1; phase 5c B4).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("wal-run", help="the runner's supervised child: Litestream with the generated config")
    sub.add_parser("wal-check", help="the lag and size checks once (alert + pause on a failure)")
    sub.add_parser("wal-status", help="archive size, oldest restorable moment, WAL size, last gap (JSON)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "wal-run":
            return run_child()
        if a.cmd == "wal-check":
            check_job()
            return 0
        conn = store.connect()
        try:
            print(json.dumps(status(conn), indent=2, sort_keys=True))
        finally:
            conn.close()
    except WalArchiveError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_REPORTED if a.cmd == "wal-check" else 1     # wal-check reported it itself (check_job)
    except (store.DBError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
