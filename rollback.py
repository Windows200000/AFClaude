#!/usr/bin/env python3
"""
rollback.py: roll the database back to an earlier moment (design §11.1 "Rollback"; phase 5c step B5 of
docs/phase5c_plan.md; D-175 point-in-time recovery, D-173 a restored install starts paused).

    python3 backup.py rollback --at 2026-12-05T10:00:00Z [--dry-run]
    python3 backup.py maintenance status | end [--force]
    python3 backup.py restore BUNDLE --into DIR --at 2026-12-05T10:00:00Z      (backup.restore, a bundle's archive)

The moment is resolved against the WAL archives next to the database: the active one (`wal-archive`, written
by Litestream) and the kept ones (`wal-archive.before-<utc>` from an earlier rollback, `wal-archive.restored-<utc>`
from a bundle's restore); the first whose window (oldest snapshot .. newest file) holds it is used. The precision
is Litestream's finest level (5 minutes; the newest archive file at or before the moment).

What a rollback does, in this order (everything that can fail runs BEFORE the fence; a failure up to the swap ends
the fence and leaves the live database as it was):
  1. the moment is restored from the archive into a work file in the data directory and checked
     (integrity_check, same install_id, schema not newer than this code; an older one is migrated);
     `--dry-run` stops here and prints what a rollback would do (nothing changed);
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
  5. on the new database: install.restored (install_epoch + 1, restored_from, paused: D-173), the runs still
     marked running at that moment are ended as interrupted (the runner would otherwise rerun them) and the
     runner's clean-exit mark is set (the rollback stopped it); then the fence ends and the locks are released.
A rollback only rewinds the database: sessions that ran and commits that were pushed meanwhile stay.

A failure after the swap began keeps the fence (nothing may write to a half-swapped state), alerts, and names the
copy to go back to. A killed rollback leaves the same: `maintenance status` shows its phase; `maintenance end` (after
looking at it; `--force` for a swapping one) ends it by hand.

Where it runs: NOT inside the runner's container (`docker exec`): the runner is that container's main process and
exits on the fence, which would end the rollback with it (refused here). Run it from a one-off container of the same
image on the same data volume, or on the host with the container stopped.
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import backup  # noqa: E402
import failstop  # noqa: E402
import identity  # noqa: E402
import store  # noqa: E402
import wal_archive  # noqa: E402

KEPT_PREFIX = "wal-archive."            # kept archives: wal-archive.before-<utc>, wal-archive.restored-<utc>
RUNNER_LOCK = os.path.join("run", "runner.lock")      # relative to the data directory (runner.lock_path)
WEB_LOCK = ".web.lock"                  # (web.LOCK)
LOCK_WAIT_S = 120.0                     # how long the writers get to see the fence and exit
LOCK_POLL_S = 1.0
FAIL_SUBJECT = "a rollback of the database failed"
REASON_MAX = 200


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


def pick_lineage(directory: str, at: datetime) -> tuple[str, datetime, datetime]:
    """The first archive whose window holds `at` -> (its directory, oldest, newest); RollbackError names every
    window when none does."""
    seen: list[str] = []
    for d in lineages(directory):
        try:
            lo, hi = wal_archive.window(d)
        except wal_archive.WalArchiveError as e:
            seen.append(f"{os.path.basename(d)}: unusable ({e})")
            continue
        if lo <= at <= hi + timedelta(seconds=1):
            return d, lo, hi
        seen.append(f"{os.path.basename(d)}: {wal_archive._iso(lo)} .. {wal_archive._iso(hi)}")
    raise RollbackError(f"no WAL archive covers {wal_archive._iso(at)}: " + ("; ".join(seen) or f"none in {directory}"))


def beside_runner() -> bool:
    """Is this process in the container whose main process is the runner (and not that process)?"""
    if not store.in_container() or os.getpid() == 1:
        return False
    try:
        with open("/proc/1/cmdline", "rb") as fh:
            argv = fh.read()
    except OSError:
        return False
    return b"runner" in argv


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


def _live_facts(db: str) -> dict[str, Any]:
    conn = store.connect(db)
    try:
        return {"install_id": store.get_meta(conn, "install_id"), "install_epoch": actions.install_epoch(conn),
                "schema_version": store.get_meta(conn, "schema_version"), "row_counts": backup.row_counts(conn)}
    finally:
        conn.close()


def _diff(live: dict[str, int], restored: dict[str, int]) -> dict[str, list[int]]:
    return {t: [live.get(t, 0), restored.get(t, 0)] for t in sorted(set(live) | set(restored))
            if live.get(t, 0) != restored.get(t, 0)}


def prepare(db: str, at: datetime, work: str) -> dict[str, Any]:
    """Step 1: restore the moment into work/afclaude.db and check it. -> the facts (lineage, window, row counts of
    both, the differences). RollbackError for anything wrong with it; the live database is not touched."""
    directory = data_dir(db)
    archive, lo, hi = pick_lineage(directory, at)
    live = _live_facts(db)
    restored = os.path.join(work, backup.DB_NAME)
    try:
        wal_archive.restore_to(archive, restored, at)
    except wal_archive.WalArchiveError as e:
        raise RollbackError(f"the moment can't be restored from {os.path.basename(archive)}: {e}") from e
    conn = sqlite3.connect(f"file:{restored}?mode=ro", uri=True)
    try:
        iid = backup._meta(conn, "install_id")
        raw = backup._meta(conn, "schema_version")
    finally:
        conn.close()
    if iid != live["install_id"]:
        raise RollbackError(f"the archive's database has install_id {iid}, the live one {live['install_id']}: "
                            "not this install's history")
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
    return {"at": wal_archive._iso(at), "archive": os.path.basename(archive), "archive_window":
            [wal_archive._iso(lo), wal_archive._iso(hi)], "install_id": iid, "schema_version": int(raw), "live_epoch": live["install_epoch"],
            "row_counts_live_vs_restored": _diff(live["row_counts"], counts)}


def _pause(db: str, reason: str, actor: str) -> None:
    conn = store.connect(db)
    try:
        actions.perform(conn, "automation.set", {"paused": True, "reason": reason[:REASON_MAX]}, actor=actor, via="cli")
    finally:
        conn.close()


def rollback(at: datetime, db: Optional[str] = None, dry_run: bool = False, wait: float = LOCK_WAIT_S,
             actor: Optional[str] = None) -> dict[str, Any]:
    """Roll the database `db` (default store.DB_PATH) back to `at` (aware UTC); see the module doc.
    -> {at, archive, ..., before, install_epoch, paused, reason}; with dry_run the facts only (nothing changed)."""
    db = os.path.abspath(db or store.DB_PATH)
    directory = data_dir(db)
    if beside_runner():
        raise RollbackError("this is the runner's own container: the runner exits on the maintenance fence and would end "
                            "the rollback with it. Run it from a one-off container of the same image on the same data "
                            "volume (or on the host with the container stopped)")
    if not os.path.isfile(db):
        raise RollbackError(f"no database at {db}")
    actor = actor or identity.cli_actor(db)
    work = tempfile.mkdtemp(prefix=".rollback-", dir=directory)
    try:
        facts = prepare(db, at, work)
        if dry_run:
            return dict(facts, dry_run=True)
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
        if os.path.isdir(active):
            os.rename(active, f"{active}.before-{tag}")
        meta = os.path.join(directory, "." + os.path.basename(db) + "-litestream")
        if os.path.isdir(meta):
            shutil.rmtree(meta)               # Litestream's local state of the replaced database: derived, not history
        res = _restored(db, facts, actor)
        store.fence_release(db, token)
        return dict(facts, before=before, install_epoch=res["install_epoch"], paused=res["paused"],
                    reason=res["reason"], kept_archive=f"{wal_archive.ARCHIVE_SUBDIR}.before-{tag}")
    except BaseException as e:
        _failed(db, token, swapping, e, actor)
        raise
    finally:
        for fd in locks:
            os.close(fd)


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
        res: dict[str, Any] = actions.perform(conn, "install.restored", {"source": source}, actor=actor, via="cli")
        for r in store.running_runs(conn):
            actions.run_end(conn, int(r["id"]), "interrupted", actor=str(r["actor"]), via="runner",
                            error=f"ended by a rollback to {facts['at']}: its process belongs to the install before it")
        actions.runner_state_put(conn, {"clean_exit": True, "exited_at": store.now_iso()}, actor=actor, via="cli")
        return res
    finally:
        conn.close()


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
            _pause(db, with_pause, actor)
            store.fence_release(db, token)
    except Exception as e2:     # noqa: BLE001 - the error path: say so in the alert, never hide the real failure
        detail += f"; and the clean-up failed too ({type(e2).__name__}: {e2}): `python3 backup.py maintenance status`"
    failstop.fail("rollback", FAIL_SUBJECT, detail, pause=False)


def maintenance_status(db: Optional[str] = None) -> dict[str, Any]:
    f = store.fence_read(db)
    return {"fence": f, "file": store.fence_file(db)}


def maintenance_end(db: Optional[str] = None, force: bool = False) -> dict[str, Any]:
    """End a fence by hand (a killed rollback left it). One in phase `swapping` needs `force`: the swap may be half done."""
    f = store.fence_read(db)
    if f is None:
        raise RollbackError("there is no maintenance fence")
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
    m = sub.add_parser("maintenance", help="the maintenance fence")
    m.add_argument("op", choices=["status", "end"])
    m.add_argument("--force", action="store_true")
    m.add_argument("--db", default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "rollback":
            out: Any = rollback(parse_at(a.at), a.db, a.dry_run, a.wait)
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
