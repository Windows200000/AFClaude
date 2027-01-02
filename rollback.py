#!/usr/bin/env python3
"""
rollback.py: roll the database back to an earlier moment (design §11.1 "Rollback"; phase 5c step B5 of
docs/phase5c_plan.md; D-175 point-in-time recovery, D-173 a restored install starts paused).

    python3 backup.py rollback --at 2026-12-05T10:00:00Z [--dry-run]
    python3 backup.py maintenance status | end [--force]
    python3 backup.py restore BUNDLE --into DIR --at 2026-12-05T10:00:00Z      (backup.restore, a bundle's archive)

The moment is resolved against the WAL archives next to the database: the active one (`wal-archive`, written
by Litestream) and the kept ones (`wal-archive.before-<utc>` from an earlier rollback, `wal-archive.restored-<utc>`
from a bundle's restore, `wal-archive.moved-<utc>` from a move bundle); the first whose window (oldest snapshot .. newest file) holds it is used. The precision
is Litestream's finest level (5 minutes; the newest archive file at or before the moment).
Across a move (docs/phase5c_b6_plan.md §5, D-388): a moment between the move and the restore on the new server (the
fenced gap: no write happened) resolves to the moved lineage's newest moment; the gap ends at the next lineage's
oldest moment or this server's restore of that very bundle (the audit log's install.restored, kind move, matched by
its restored_from.created_at = the lineage's name time, no clock comparison), never at now. That moment and any moment from before the
move (a moved lineage, or a kept one older than it) are refused without `--across-move`: the first drops what this
server wrote since, the second brings back the OLD server's state of that time; `--dry-run` shows `crosses_move`
and the move's time. An unreadable active archive makes a gap moment an error.

What a rollback does, in this order (everything that can fail runs BEFORE the fence; a failure up to the swap ends
the fence and leaves the live database as it was):
  0. no session-window start within START_GUARD (30 min, as tools/deploy.py) before or after now (`--force` skips
     that one check): a runner cut during a start alerts and pauses (D-257);
  1. the moment is restored from the archive into a work file in the data directory and checked
     (integrity_check, same install_id, schema not newer than this code; an older one is migrated);
     `--dry-run` stops here and prints what a rollback would do (nothing changed) and what is running now;
  1b. the runner is DRAINED (runner.drain, as a deploy does, D-257): no new session run, and the rollback waits
     (`--max-wait-drain`, default the drain's span) until none runs; a timeout is a RollbackError and nothing has
     changed (D-234). Skipped when nothing holds the runner's lock (no runner: nothing to drain);
  2. automation is paused (automation.set) and the maintenance FENCE is taken (store.fence_acquire: the file
     <db>.maintenance): from then on every other process's write fails with kind `fence`, and the long-lived
     processes (runner, web, mcp service) exit (store.EXIT_FENCED) and are held off while it stands;
  3. the writers' locks (the runner's run/runner.lock, the web service's .web.lock) are taken, waiting for those
     processes to be gone; the write lock of the database is taken once, so an in-flight write has ended;
  4. SWAP (phase `swapping`): the live database is copied (SQLite's backup API, checked against the live row
     counts) as <db>.before-<utc>; its WAL and shared-memory files are removed (they must never meet the new file),
     the restored file replaces it, the active archive moves to `wal-archive.before-<utc>` and Litestream's local
     state is removed: Litestream treats a replaced database as "behind the replica" and would carry on from the
     old archive's position (an archive that restores wrongly, measured in B5), so the new database starts a NEW
     archive and the old one stays restorable from its kept directory;
  5. on the new database: install.restored (install_epoch + 1, restored_from, ALWAYS paused: D-173, whatever
     restore_starts_paused says: the rows are pending again that the install handled meanwhile), the runs still
     marked running at that moment are ended as interrupted (the runner would otherwise rerun them), the
     runner's clean-exit mark is set (the rollback stopped it) and its heartbeat is the swap time (the window
     starts in between ran on the install before: they are not "missed"); then the fence ends and the locks are
     released.
The sent files follow the database afterwards (_sent_files, D-733). A rollback only rewinds the database: sessions that ran and commits that were pushed meanwhile stay. Rows the
install handled after the moment are open again in it (inbox messages pending or noted at the moment, pending
at-jobs): `pending_again` in the dry run and the result counts them (run-now requests are not counted);
whether they are marked handled from the `.before-<utc>` copy is the owner's call.

Who runs it: someone without an agent identity (the owner at a terminal). An agent session (the role check
classifies it from the environment) is refused at the first write of the rollback (the pause, step 2): the fence is
then ended again and nothing is swapped (the failure path below).

A failure after the swap began keeps the fence (nothing may write to a half-swapped state), alerts, and names the
copy to go back to. A killed rollback leaves the same: `maintenance status` shows its phase; `maintenance end` (after
looking at it; `--force` for a swapping one) ends it by hand.

Where it runs: NOT inside a service container (`docker exec` into the runner, web or mcp container: PID 1 is
`tini -- afclaude-entrypoint <service>`): that service exits on the fence and the container with it, which would end
the rollback with it (refused here). Run it from a one-off container of the same image on the same data volume
(`--entrypoint python3`, so PID 1 is the rollback; the image's entrypoint only accepts runner|web|mcp). Litestream is the runner's child in every layout: once the runner's
lock is free it is gone too (a runner run outside a container, in development, may leave one: stop it first).
(The host route, with the container stopped, needs the Litestream binary on the host and, once meta.writers is
`container`, `python3 store.py writers host` first.)
A connection a long-lived process opened before the swap is refused after it (store.TimedConnection: the file's
(device, inode) at open is compared at every write), so no write is lost into the replaced file.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, NamedTuple, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import backup  # noqa: E402
import failstop  # noqa: E402
import identity  # noqa: E402
import runner  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402
import wal_archive  # noqa: E402

KEPT_PREFIX = "wal-archive."            # kept archives: wal-archive.before-<utc>, wal-archive.restored-<utc>
RUNNER_LOCK = os.path.join("run", "runner.lock")      # relative to the data directory (runner.lock_path)
WEB_LOCK = ".web.lock"                  # (web.LOCK)
LOCK_WAIT_S = 120.0                     # how long the writers get to see the fence and exit
LOCK_POLL_S = 1.0
FAIL_SUBJECT = "a rollback of the database failed"
REASON_MAX = 200
START_GUARD = timedelta(minutes=30)     # no rollback this close to a session-window start (= tools/deploy.START_GUARD)
ENTRYPOINT = b"afclaude-entrypoint"     # PID 1's argument in every service container (docker/Dockerfile ENTRYPOINT)


class RollbackError(backup.BackupError):
    """A rollback or restore to a moment that was refused or failed."""


def parse_at(text: str) -> datetime:
    """A moment given as ISO 8601 with its time zone (2026-12-05T10:00:00Z or +01:00) -> aware UTC, whole seconds.
    No zone is an error: a rollback must never guess which clock the owner meant."""
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError as e:
        raise RollbackError(f"{text!r} is not a moment: use ISO 8601 with a time zone, e.g. 2026-12-05T10:00:00Z") from e
    if dt.tzinfo is None:
        raise RollbackError(f"{text!r} has no time zone: write it as 2026-12-05T10:00:00Z (UTC) or with an offset")
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def data_dir(db: str) -> str:
    return os.path.dirname(os.path.abspath(db))


def lineages(directory: str) -> list[str]:
    """The WAL archives beside the database, the one Litestream writes first, then the kept ones, newest name first."""
    out = []
    active = os.path.join(directory, wal_archive.ARCHIVE_SUBDIR)
    if os.path.isdir(active):
        out.append(active)
    kept = sorted((p for p in glob.glob(os.path.join(directory, KEPT_PREFIX + "*")) if os.path.isdir(p)), reverse=True)
    return out + kept


MOVED_RE = re.compile(r"^wal-archive\.moved-([0-9]{8}T[0-9]{6})([0-9]{3})?Z$")   # the history a move carried along (bundle time)


class Pick(NamedTuple):
    """A moment resolved against the archives: the archive that restores it, its window, the moment actually restored
    (`at`: the one asked for, or the moved lineage's newest for a moment in the fenced gap), whether that brings back
    the state of before this server (`crosses_move`; `moved`: the time of the move to this server, from the moved
    lineage's name) and whether it is a gap moment (`gap`)."""
    archive: str
    oldest: datetime
    newest: datetime
    at: datetime
    crosses_move: bool
    moved: Optional[datetime]
    gap: bool = False


def _moved_time(archive: str) -> Optional[datetime]:
    m = MOVED_RE.match(os.path.basename(archive))
    if not m:
        return None
    return datetime.strptime(m.group(1) + (m.group(2) or "000"), "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)


def pick(directory: str, at: datetime, restores: Sequence[MoveRestore] = ()) -> Pick:
    """The first archive whose window holds `at`; RollbackError names every window when none does. Rules for a move
    (docs/phase5c_b6_plan.md §5, D-388): the fenced gap is the span after a moved lineage's newest moment and before
    the next lineage's oldest moment or, with none, before this server's restore of that move's bundle (the first of
    `restores` made from that very bundle: the lineage's name is the bundle's created_at and so is the restore row's
    restored_from.created_at, the same string cut down, so they match exactly and no two servers' clocks are compared;
    the move restores in the live database's audit log, which a later rollback's overwritten meta.restored_at can't
    change; never "now"); no write happened
    in it, so a gap moment resolves to the moved lineage's newest moment. `crosses_move` is true for a moved lineage,
    a gap moment and a lineage that ended no later than a moved lineage's time (its name: the bundle time, after
    the moved newest and before anything on this server), so the old server's kept lineages cross even when the
    moved one can't be read. An active archive that exists but can't be read makes a gap moment an error (what was
    written here since the restore is unknown), never a guess."""
    windows: list[tuple[str, datetime, datetime]] = []
    seen: list[str] = []
    unreadable: dict[str, str] = {}
    for d in lineages(directory):
        try:
            lo, hi = wal_archive.window(d)
        except wal_archive.WalArchiveError as e:
            seen.append(f"{os.path.basename(d)}: unusable ({e})")
            unreadable[os.path.basename(d)] = str(e)
            continue
        windows.append((d, lo, hi))
        seen.append(f"{os.path.basename(d)}: {wal_archive._iso(lo)} .. {wal_archive._iso(hi)}")
    moves = sorted(t for d in lineages(directory) if (t := _moved_time(d)) is not None)

    def found(d: str, lo: datetime, hi: datetime, when: datetime, gap: bool = False) -> Pick:
        own = _moved_time(d)
        crossed = [t for t in moves if hi <= t] + ([own] if own is not None else [])
        return Pick(d, lo, hi, when, gap or bool(crossed), max(crossed) if crossed else None, gap)

    for d, lo, hi in windows:
        if lo <= at <= hi + timedelta(seconds=1):
            return found(d, lo, hi, at)
    for d, lo, hi in windows:
        if _moved_time(d) is None or at <= hi:
            continue
        if wal_archive.ARCHIVE_SUBDIR in unreadable:
            raise RollbackError(f"{wal_archive._iso(at)} falls after the move's last moment ({wal_archive._iso(hi)}), where "
                                f"this server's own history is needed, and its archive can't be read: "
                                f"{wal_archive.ARCHIVE_SUBDIR}: {unreadable[wal_archive.ARCHIVE_SUBDIR]}")
        moved = _moved_time(d)
        assert moved is not None
        ends = [lo2 for _d2, lo2, _h in windows if lo2 > hi] + [r.at for r in restores if r.bundle == moved][:1]
        if ends and at < min(ends):
            return found(d, lo, hi, hi, gap=True)
    raise RollbackError(f"no WAL archive covers {wal_archive._iso(at)}: " + ("; ".join(seen) or f"none in {directory}"))


TRAILING_GAP = timedelta(minutes=10)    # an archive that has written nothing for longer has stopped: nothing to go back to


def ranges(directory: str, now: datetime) -> dict[str, Any]:
    """What the archives can restore, for the Server page: {oldest, newest (the moments, None with no archive),
    gaps: [(from, to)] between the windows (a gap over a server move is one, D-388; `to` None: until now),
    unreadable: how many archives could not be read}. The windows are pick()'s own (wal_archive.window)."""
    windows: list[tuple[datetime, datetime]] = []
    unreadable = 0
    for d in lineages(directory):
        try:
            windows.append(wal_archive.window(d))
        except wal_archive.WalArchiveError:
            unreadable += 1
    gaps: list[tuple[datetime, Optional[datetime]]] = []
    windows.sort()
    end: Optional[datetime] = None
    for lo, hi in windows:
        if end is not None and lo > end + timedelta(seconds=1):
            gaps.append((end, lo))
        end = hi if end is None else max(end, hi)
    if end is not None and now - end > TRAILING_GAP:
        gaps.append((end, None))
    return {"oldest": windows[0][0] if windows else None, "newest": end, "gaps": gaps, "unreadable": unreadable}


def inside_service() -> bool:
    """Is this process in a service container (runner, web or mcp: PID 1 is `tini -- afclaude-entrypoint ...`) and
    not that process? The service exits on the fence and ends the container, and this process with it."""
    if not store.in_container() or os.getpid() == 1:
        return False
    try:
        with open("/proc/1/cmdline", "rb") as fh:
            argv = fh.read()
    except OSError:
        return False
    return ENTRYPOINT in argv


def _utc_tag(now: Optional[datetime] = None) -> str:
    return (now or store._utcnow()).strftime("%Y%m%dT%H%M%SZ")


def hold_locks(directory: str, wait: float = LOCK_WAIT_S, poll: float = LOCK_POLL_S,
               sleep: Callable[[float], object] = time.sleep, clock: Callable[[], float] = time.monotonic) -> list[int]:
    """Take the single-instance locks of the runner and the web service (the fence made them exit): waits up to
    `wait` seconds for each. A process still holding one then did not stop: RollbackError, nothing taken. The
    caller keeps the returned fds open for the swap (a runner that restarts meanwhile finds its lock taken)."""
    fds: list[int] = []
    try:
        for rel in (RUNNER_LOCK, WEB_LOCK):
            path = os.path.join(directory, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            deadline = clock() + wait
            while True:
                fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    if clock() >= deadline:
                        raise RollbackError(f"{path} is still held {wait:g} s after the fence went up: a process did "
                                            "not stop (is it running old code without the fence?); nothing was swapped") from None
                    sleep(poll)
                    continue
                fds.append(fd)
                break
        return fds
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def _open(db: str, read_only: bool) -> sqlite3.Connection:
    """store.connect(db), or with read_only a plain `mode=ro` connection: nothing is written, not even what a normal open
    does (switch the journal mode to WAL, create the -wal/-shm files, init's schema statements). A dry run on a database
    in the rollback journal (a restored copy, backup.py restore) must leave its file as it was."""
    if not read_only:
        return store.connect(db)
    if not os.path.isfile(db):
        raise RollbackError(f"no database at {db}")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=store.BUSY_TIMEOUT)
    conn.row_factory = sqlite3.Row
    return conn


def _live_facts(db: str, read_only: bool = False) -> dict[str, Any]:
    conn = _open(db, read_only)
    try:
        return {"install_id": store.get_meta(conn, "install_id"), "install_epoch": actions.install_epoch(conn),
                "master_key_check": store.get_meta(conn, "master_key_check"),
                "schema_version": store.get_meta(conn, "schema_version"), "row_counts": backup.row_counts(conn),
                "move_restores": _move_restores(conn),
                "host": {k: actions.get_setting(conn, k) for k in ("working_root", "claude_config_mode")}}
    finally:
        conn.close()


def _diff(live: dict[str, int], restored: dict[str, int]) -> dict[str, list[int]]:
    return {t: [live.get(t, 0), restored.get(t, 0)] for t in sorted(set(live) | set(restored))
            if live.get(t, 0) != restored.get(t, 0)}


# rows the install handled after the moment that the restored database shows as not yet handled again: they would be
# delivered or run a second time (table, the id column, the statuses the restored install still acts on). An inbox
# message is acted on while `pending` (triage, delivery) and while `noted` (it goes along with the next message into
# its session, then `included`); `delivered`, `included`, `answered` and `error` (a manual retry) are not.
REPENDING = (("inbox_messages", "id", ("pending", "noted")), ("scheduled_jobs", "id", ("pending",)))


def repending(live_db: str, restored_db: str) -> dict[str, int]:
    """Per table of REPENDING: how many rows are still to be handled in the restored database (REPENDING's
    statuses) but no longer in the live one (handled since the moment). Run-now requests are not counted (no
    table of their own)."""
    out: dict[str, int] = {}
    r = sqlite3.connect(f"file:{restored_db}?mode=ro", uri=True)
    lv = sqlite3.connect(f"file:{live_db}?mode=ro", uri=True)
    try:
        for table, col, statuses in REPENDING:
            q = f"SELECT {col} FROM {table} WHERE status IN ({','.join('?' * len(statuses))})"
            ids = [row[0] for row in r.execute(q, statuses)]
            live_open = {row[0] for row in lv.execute(q, statuses)}
            out[table] = sum(1 for i in ids if i not in live_open)
    finally:
        r.close()
        lv.close()
    return out


class MoveRestore(NamedTuple):
    """One move restore of the audit log: `bundle` is the move bundle's time (restored_from.created_at), `at` the time
    of the restore on this server's clock (the audit row's ts)."""
    bundle: datetime
    at: datetime


def _bundle_time(text: str) -> datetime:
    """A bundle's created_at (store.now_iso: milliseconds, Z) -> aware UTC with the milliseconds kept: the value the
    kept lineage's name carries (backup.restore strips -:. from the same string; _moved_time reads it back)."""
    return datetime.fromisoformat(text.strip().replace("Z", "+00:00")).astimezone(timezone.utc)


def _move_restores(conn: sqlite3.Connection) -> list[MoveRestore]:
    """The move restores this install made (install.restored with kind move in the audit log), oldest first. A later
    rollback or restore here (which overwrites meta.restored_at) leaves them. The audit log is not append-only for
    ever: a rollback --across-move to a moment before the move's restore replaces the whole database, audit rows
    included, so the row is gone and pick finds no end for the moved lineage's gap (it refuses a moment after the
    moved newest: "no archive covers", never a guess). A move bundle restored with `--at` records that moment as created_at, not
    the bundle's, so its row matches no lineage (the same refusal)."""
    out: list[MoveRestore] = []
    for row in conn.execute("SELECT ts, after FROM audit_log WHERE action='install.restored' ORDER BY id"):
        try:
            src = json.loads(row["after"] or "{}")["restored_from"]
            if src["kind"] == "move":
                out.append(MoveRestore(_bundle_time(src["created_at"]), parse_at(row["ts"])))
        except (ValueError, KeyError, TypeError, AttributeError, RollbackError) as e:
            raise RollbackError(f"an install.restored row of the audit log can't be read ({e}): look at it") from e
    return out


def _same_master_key(restored: str | None, live: str | None, at: str | None) -> None:
    """The database to roll back to must be sealed under the key the install has now (the old one is gone once rotated)."""
    if restored is not None and live is not None and restored != live:
        raise RollbackError(f"the database at {at} is sealed under another master key (rotated since, `afclaude key "
                            "rotate`): rolled back there, its sealed values could not be opened. Restore a bundle made "
                            "before the rotation instead (it carries that key)")


def prepare(db: str, at: datetime, work: str, read_only: bool = False, across_move: bool = True) -> dict[str, Any]:
    """Step 1: restore the moment into work/afclaude.db and check it. -> the facts (lineage, window, row counts of
    both, the differences, `crosses_move` and the move's time). RollbackError for anything wrong with it; the live
    database is not touched (read_only: not even opened for writing, a dry run's way). A moment from before a move
    (docs/phase5c_b6_plan.md §5) is refused unless `across_move`: it brings back the old server's state of that time."""
    directory = data_dir(db)
    live = _live_facts(db, read_only)
    picked = pick(directory, at, live["move_restores"])
    archive, lo, hi = picked.archive, picked.oldest, picked.newest
    if picked.crosses_move and not across_move:
        moved = wal_archive._iso(picked.moved)
        if picked.gap:
            raise RollbackError(f"{wal_archive._iso(at)} falls between the move to this server ({moved}) and its restore "
                                f"here: nothing was written then, and a rollback restores the state the move carried "
                                f"({wal_archive._iso(picked.at)}), dropping what this server wrote since. If that is "
                                "what you want, run it again with --across-move (--dry-run shows what changes)")
        raise RollbackError(f"{wal_archive._iso(at)} is at or before the move to this server ({moved}): "
                            "a rollback there brings back the old server's state of that time, not this server's. If "
                            "that is what you want, run it again with --across-move (--dry-run shows what changes)")
    requested, at = at, picked.at
    restored = os.path.join(work, backup.DB_NAME)
    try:
        wal_archive.restore_to(archive, restored, at)
    except wal_archive.WalArchiveError as e:
        raise RollbackError(f"the moment can't be restored from {os.path.basename(archive)}: {e}") from e
    conn = sqlite3.connect(f"file:{restored}?mode=ro", uri=True)
    try:
        iid = backup._meta(conn, "install_id")
        raw = backup._meta(conn, "schema_version")
        check = backup._meta(conn, "master_key_check")
    finally:
        conn.close()
    if iid != live["install_id"]:
        raise RollbackError(f"the archive's database has install_id {iid}, the live one {live['install_id']}: "
                            "not this install's history")
    _same_master_key(check, live["master_key_check"], wal_archive._iso(at))
    if raw is None or not raw.isdigit():
        raise RollbackError(f"the restored database has no valid schema_version ({raw!r})")
    if int(raw) > store.SCHEMA_VERSION:
        raise RollbackError(f"the restored database's schema_version {raw} is newer than this code's "
                            f"{store.SCHEMA_VERSION}: update the code first")
    store.migrate(restored)                         # an older schema is brought forward, as a bundle restore does
    conn = store.connect(restored)
    try:
        counts = backup.row_counts(conn)
    finally:
        conn.close()
    again = repending(db, restored)
    facts = {"at": wal_archive._iso(at), "archive": os.path.basename(archive), "pending_again": again, "archive_window":
             [wal_archive._iso(lo), wal_archive._iso(hi)], "install_id": iid, "schema_version": int(raw),
             "live_epoch": live["install_epoch"], "live_host": live["host"], "row_counts_live_vs_restored": _diff(live["row_counts"], counts),
             "crosses_move": picked.crosses_move, "moved_at": wal_archive._iso(picked.moved)}
    if at != requested:     # the fenced gap of a move: no write happened, the state is the moved lineage's newest
        facts["requested_at"] = wal_archive._iso(requested)
    return facts


def window_start_near(now: Optional[datetime] = None, cfg: Optional[schedule.Config] = None) -> Optional[datetime]:
    """The first session-window start within START_GUARD before or after `now` (a runner cut during a start alerts and
    pauses, D-257; tools/deploy.py refuses the same way), None when none is that close."""
    t = (now or store._utcnow()).astimezone(timezone.utc)
    c = cfg if cfg is not None else schedule.load()
    close = [st for st, _ in schedule.session_slots(t - START_GUARD, t + START_GUARD, c)]
    return close[0] if close else None


def runner_alive(directory: str) -> bool:
    """Does a process hold the runner's single-instance lock (run/runner.lock)? Taken and let go at once."""
    path = os.path.join(directory, RUNNER_LOCK)
    if not os.path.exists(path):
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def session_runs(db: str, read_only: bool = False) -> list[str]:
    """The runs a drain waits for (a session job's, an at-job that can't be interrupted), one line each."""
    conn = _open(db, read_only)
    try:
        return [f"run {r['id']} {r['job']} {r['key'] or ''}".strip() for r in store.running_runs(conn)
                if runner._held_by_drain(conn, r)]
    finally:
        conn.close()


def drain_runner(db: str, directory: str, max_wait: Optional[timedelta] = None,
                 out: Callable[[str], object] = lambda m: print(m, file=sys.stderr)) -> bool:
    """Before the fence (D-257, as tools/deploy.py does): hold new session runs and wait until none runs, bounded
    (`max_wait`, default runner.drain_span). Nothing holds the runner's lock: nothing to drain (False). A run that
    is still there at the end is a RollbackError (D-234: no cut-off, nothing changed; the drain is lifted)."""
    if not runner_alive(directory):
        out("no runner holds run/runner.lock: nothing to drain")
        return False
    conn = store.connect(db)
    try:
        if runner.drain(conn, max_wait, out=out) != 0:
            runner.undrain(conn)
            raise RollbackError("session runs were still running when the drain's wait ran out: not cut off; nothing "
                                "was changed (the drain is lifted). Try again later or with a longer --max-wait-drain")
    finally:
        conn.close()
    return True


def _near_message(near: datetime) -> str:
    return (f"a session-window start is at {wal_archive._iso(near)}, within {START_GUARD} of now: a runner cut "
            "during a start alerts and pauses (D-257). Try again outside it, or --force")


def undrain(db: str) -> None:
    conn = store.connect(db)
    try:
        runner.undrain(conn)
    finally:
        conn.close()


def _pause(db: str, reason: str, actor: str) -> None:
    conn = store.connect(db)
    try:
        actions.perform(conn, "automation.set", {"paused": True, "reason": reason[:REASON_MAX]}, actor=actor, via="cli")
    finally:
        conn.close()


def schedule_of(db: str) -> schedule.Config:
    """The install's session-window settings as saved in `db`, read-only (`mode=ro`: no store.connect, nothing written, even
    on a dry run): the guard of a one-off container whose /app/data is not the --db's folder must use the install's real
    windows, not afclaude_config's code defaults (it reads store.DB_PATH). A saved value that fails its check is the code
    default, as the runner treats it (actions.effective_setting)."""
    conn = _open(db, True)
    try:
        s = {k: actions.effective_setting(conn, k)[0] for k in ("window_days", "session_hours", "window_tz")}
    except sqlite3.Error as e:
        raise RollbackError(f"the window settings can't be read from {db}: {e}") from e
    finally:
        conn.close()
    return schedule.Config(s["window_days"], float(s["session_hours"]), str(s["window_tz"]))


def rollback(at: datetime, db: Optional[str] = None, dry_run: bool = False, wait: float = LOCK_WAIT_S,
             actor: Optional[str] = None, max_wait_drain: Optional[timedelta] = None, force: bool = False,
             cfg: Optional[schedule.Config] = None, across_move: bool = False) -> dict[str, Any]:
    """Roll the database `db` (default store.DB_PATH) back to `at` (aware UTC); see the module doc. `force` skips
    the session-window-start guard only; `across_move` allows a moment from before a move to this server.
    -> {at, archive, ..., before, install_epoch, paused, reason}; with dry_run the facts only (nothing changed), including what runs now and where the next window start is."""
    db = os.path.abspath(db or store.DB_PATH)
    directory = data_dir(db)
    if inside_service():
        raise RollbackError("this is a service container (runner, web or mcp): the service exits on the maintenance "
                            "fence, the container with it, and the rollback with that. Run it from a one-off container "
                            "of the same image on the same data volume (or on the host with the container stopped, see the module doc)")
    if not os.path.isfile(db):
        raise RollbackError(f"no database at {db}")
    cfg = cfg if cfg is not None else schedule_of(db)
    near = window_start_near(cfg=cfg)
    if near is not None and not force and not dry_run:
        raise RollbackError(_near_message(near))
    actor = actor or identity.cli_actor(db)
    work = tempfile.mkdtemp(prefix=".rollback-", dir=directory)
    try:
        facts = prepare(db, at, work, read_only=dry_run, across_move=across_move or dry_run)
        if dry_run:
            return dict(facts, dry_run=True, runner_running=runner_alive(directory),
                        session_runs=session_runs(db, read_only=True),
                        window_start_near=wal_archive._iso(near) if near is not None else None)
        drained = drain_runner(db, directory, max_wait_drain)
        if not force:       # again: the drain's wait can be long (as tools/deploy.py checks again after its drain)
            near = window_start_near(cfg=cfg)
            if near is not None:
                if drained:
                    undrain(db)
                raise RollbackError(_near_message(near) + " (the drain's wait ran into it; the drain is lifted, "
                                    "nothing was changed)")
        return _maintenance(db, directory, work, facts, wait, actor)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _maintenance(db: str, directory: str, work: str, facts: dict[str, Any], wait: float, actor: str) -> dict[str, Any]:
    stamp = facts["at"]
    token = store.fence_acquire(db, f"rollback to {stamp}")
    locks: list[int] = []
    swapping = False
    try:
        _pause(db, f"rollback to {stamp} in progress (D-175)", actor)
        locks = hold_locks(directory, wait)
        conn = store.connect(db)              # the holder: let through its own fence
        try:
            conn.execute("BEGIN IMMEDIATE")   # an in-flight write has ended; no new one can start (the fence)
            staged = _open(os.path.join(work, backup.DB_NAME), read_only=True)
            try:                              # again: a rotation can have run since prepare (none from here on)
                _same_master_key(store.get_meta(staged, "master_key_check"), store.get_meta(conn, "master_key_check"), stamp)
            finally:
                staged.close()
            live_counts = backup.row_counts(conn)
            tag = _utc_tag()
            before = f"{db}.before-{tag}"
            backup.snapshot(db, before)
            kept = _counts_of(before)
            if kept != live_counts:
                raise RollbackError(f"the copy {before} does not hold the live database's rows: "
                                    f"{_diff(live_counts, kept)}; nothing was swapped")
            conn.rollback()
        finally:
            conn.close()
        store.fence_phase(db, token, "swapping")
        swapping = True
        for suffix in ("-wal", "-shm"):       # never to meet the new file
            if os.path.lexists(db + suffix):
                os.remove(db + suffix)
        os.replace(os.path.join(work, backup.DB_NAME), db)
        active = os.path.join(directory, wal_archive.ARCHIVE_SUBDIR)
        kept_archive: Optional[str] = None
        if os.path.isdir(active):
            if _restores_nothing(active):
                shutil.rmtree(active)             # no file at all: a kept copy would only fail every wal_check (L5)
            else:
                os.rename(active, f"{active}.before-{tag}")
                kept_archive = f"{wal_archive.ARCHIVE_SUBDIR}.before-{tag}"
        meta = os.path.join(directory, "." + os.path.basename(db) + "-litestream")
        if os.path.isdir(meta):
            shutil.rmtree(meta)               # Litestream's local state of the replaced database: derived, not history
        res = _restored(db, facts, actor)
        store.fence_release(db, token)
    except BaseException as e:
        _failed(db, token, swapping, e, actor)
        for fd in locks:
            os.close(fd)
        raise
    try:        # the rollback is done: the locks stay held while the sent files are put right
        try:
            sent = _sent_files(db, directory, actor)
        except Exception as e:
            raise RollbackError(f"the database is rolled back to {stamp} (paused), but the sent files could not be "
                                f"put right ({type(e).__name__}: {e}): run the same rollback again") from e
        return dict(facts, before=before, install_epoch=res["install_epoch"], paused=res["paused"],
                    reason=res["reason"], kept_archive=kept_archive, **sent)
    finally:
        for fd in locks:
            os.close(fd)


GONE_REASON = "its content was removed after the moment the database was taken back to"


def _sent_files(db: str, directory: str, actor: str) -> dict[str, list[str]]:
    """The rolled-back database can name sent files whose bytes were removed since (D-733): each comes back from the
    store beside the daily bundles, checked by its hash; one the store no longer has is marked removed, so that it
    reads as gone and no backup fails over it. -> {files_brought_back, files_gone}, only the ones with a file."""
    import files
    folder = os.path.join(directory, files.SUBDIR)
    store_dir = os.path.join(directory, backup.BACKUP_SUBDIR, backup.STORE)
    back: list[str] = []
    gone: dict[int, str] = {}
    conn = store.connect(db)
    try:
        with files.lock(store_dir, shared=True) if os.path.isdir(store_dir) else contextlib.nullcontext():
            for r in files.live_rows(conn):
                name, label = files.blob_name(r), f"#{r['id']} {r['name']!r}"
                target = os.path.join(folder, name)
                if os.path.isfile(target):
                    continue
                os.makedirs(os.path.join(folder, files.TMP), mode=0o755, exist_ok=True)
                part = os.path.join(folder, files.TMP, f"back-{name}")
                with contextlib.suppress(FileNotFoundError):
                    os.remove(part)
                if backup._copy_checked(os.path.join(store_dir, name), part, r["sha256"]):
                    os.chmod(part, 0o644)           # a session on the host may run as another user
                    os.replace(part, target)
                    back.append(label)
                else:
                    gone[int(r["id"])] = label
        if gone:
            actions.perform(conn, "file.remove", {"files": list(gone), "reason": GONE_REASON}, actor=actor, via="cli")
    finally:
        conn.close()
    return {**({"files_brought_back": back} if back else {}), **({"files_gone": list(gone.values())} if gone else {})}


def _restores_nothing(archive: str) -> bool:
    """An archive directory that holds no file at all (empty, or only empty subdirectories: Litestream started and
    stopped before it wrote anything): nothing to keep, a kept copy would only fail every wal_check (L5). Anything with
    a file in it is kept as `before-`, snapshot or not: only what is certainly empty is ever deleted."""
    return not any(files for _root, _dirs, files in os.walk(archive))


def _counts_of(path: str) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return backup.row_counts(conn)
    finally:
        conn.close()


def _restored(db: str, facts: dict[str, Any], actor: str) -> dict[str, Any]:
    """Step 5 on the new database (this process holds the fence, so it may write)."""
    conn = store.connect(db)
    try:
        # the live install's epoch (install.restored takes the larger of it and the restored one's, + 1: it only grows)
        source = {"install_id": facts["install_id"], "install_epoch": facts["live_epoch"],
                  "created_at": facts["at"], "app_version": actions._code_version(),
                  "schema_version": facts["schema_version"], "bundle_sha256": backup._sha256(db), "kind": "rollback"}
        res: dict[str, Any] = actions.perform(conn, "install.restored", {"source": source, "live_host": None if facts.get("crosses_move") else facts.get("live_host")},
                                              actor=actor, via="cli")
        settle_runner(conn, f"ended by a rollback to {facts['at']}: its process belongs to the install before it", actor)
        return res
    finally:
        conn.close()


def settle_runner(conn: sqlite3.Connection, why: str, actor: str, via: str = "cli", state_actor: str | None = None) -> None:
    """The runner's state on a database that replaces the one its processes ran on (a rollback, the restore of a move
    bundle): the runs still marked running are ended `interrupted` with `why` (the runner would otherwise rerun them),
    its clean-exit mark is set (what replaced it stopped it) and its heartbeat is now: the window starts in between ran
    on the install before, the first boot must not take them as missed (alert + pause, D-257). `state_actor`: who the writes of the
    runner's own state are audited as (default `actor`): a restore passes a runner actor, so that the cut-over driver's "used"
    check (tools/cutover_5e.py) reads them as the runner's upkeep and not as work done on the new install (5d X3b)."""
    for r in store.running_runs(conn):
        actions.run_end(conn, int(r["id"]), "interrupted", actor=str(r["actor"]), via="runner", error=why)
    now = store.now_iso()
    actions.runner_state_put(conn, {"clean_exit": True, "exited_at": now}, actor=state_actor or actor, via=via)
    actions.runner_job_set(conn, actions.RUNNER_ROW, actor=state_actor or actor, via=via, heartbeat_at=now)


def _failed(db: str, token: str, swapping: bool, e: BaseException, actor: str) -> None:
    """The error path: before the swap the fence ends and the live database is as it was (paused, with the reason);
    from the swap on the fence stays. Either way an alert (failstop). Never raises over the real error."""
    detail = f"{type(e).__name__}: {e}"
    try:
        if swapping:
            detail += ("; the swap had begun: the maintenance fence STAYS and nothing may write. The live database was "
                       f"copied to {db}.before-<utc> (see `python3 backup.py maintenance status`); look at the data "
                       "directory before ending the fence by hand")
        else:
            with_pause = f"a rollback failed before the swap ({type(e).__name__}); nothing was changed: check and resume"
            try:
                _pause(db, with_pause, actor)
            finally:       # the fence always ends before the swap, whatever the pause did: the live database is as it was
                store.fence_release(db, token)
    except Exception as e2:     # noqa: BLE001 - the error path: say so in the alert, never hide the real failure
        detail += f"; and the clean-up failed too ({type(e2).__name__}: {e2}): `python3 backup.py maintenance status`"
    failstop.fail("rollback", FAIL_SUBJECT, detail, pause=False)


def maintenance_status(db: Optional[str] = None) -> dict[str, Any]:
    f = store.fence_read(db)
    return {"fence": f, "file": store.fence_file(db)}


def maintenance_end(db: Optional[str] = None, force: bool = False) -> dict[str, Any]:
    """End a fence by hand (a killed rollback left it). One in phase `swapping` needs `force`: the swap may be half done.
    A move fence is refused: `backup.py unfence` (move.py) is its only way back."""
    f = store.fence_read(db)
    if f is None:
        raise RollbackError("there is no maintenance fence")
    if store.fence_kind(f) == "move":
        raise RollbackError("this is a move fence (this install moved to another server, or a move was killed): it is "
                            "not ended like a rollback's. Use `python3 backup.py unfence --new-server-not-running` "
                            "(only when the new server never ran: two installs must not run on one Claude login)")
    if f.get("phase") == "swapping" and not force:
        raise RollbackError("the fence is in phase `swapping`: a rollback was killed in its swap. Look at the data "
                            "directory first (the live database is copied to <db>.before-<utc>), then end it with "
                            "--force")
    return {"ended": store.fence_release(db)}


def main(argv: list[str]) -> int:
    """The CLI behind `backup.py rollback` and `backup.py maintenance` (backup.main dispatches here)."""
    ap = argparse.ArgumentParser(prog="backup.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rollback", help="roll the database back to an earlier moment (see rollback.py)")
    r.add_argument("--at", required=True, help="the moment, ISO 8601 with a time zone: 2026-12-05T10:00:00Z")
    r.add_argument("--dry-run", action="store_true", help="restore and check it, print what would change, change nothing")
    r.add_argument("--db", default=None)
    r.add_argument("--wait", type=float, default=LOCK_WAIT_S, help="seconds the running services get to stop")
    r.add_argument("--max-wait-drain", type=float, default=None, metavar="MIN",
                   help="minutes to wait for running session runs to end (default: the drain's own span)")
    r.add_argument("--force", action="store_true", help="skip the check for a session-window start within 30 minutes")
    r.add_argument("--across-move", action="store_true",
                   help="allow a moment from before the move to this server (it brings back the old server's state of that time)")
    m = sub.add_parser("maintenance", help="the maintenance fence")
    m.add_argument("op", choices=["status", "end"])
    m.add_argument("--force", action="store_true")
    m.add_argument("--db", default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "rollback":
            out: Any = rollback(parse_at(a.at), a.db, a.dry_run, a.wait,
                                max_wait_drain=timedelta(minutes=a.max_wait_drain) if a.max_wait_drain is not None else None,
                                force=a.force, across_move=a.across_move)
        elif a.op == "status":
            out = maintenance_status(a.db)
        else:
            out = maintenance_end(a.db, a.force)
    except (RollbackError, backup.BackupError, store.DBError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
