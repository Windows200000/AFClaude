#!/usr/bin/env python3
"""
move.py: move AFClaude to another server: the move fence, `create --move` and `unfence` on the OLD server
(design §11.4; phase 5c step B6 of docs/phase5c_plan.md, brief 2 of docs/phase5c_b6_plan.md; D-375, D-379, D-173).

    python3 backup.py create --move --out DIR --undo-history take|leave [--dry-run] [--force]
                             [--live-sessions-saved | --no-session-check] [--db PATH]
    python3 backup.py unfence --new-server-not-running [--db PATH]

One command makes the old install read-only for good and writes a move bundle in the same fenced step, so no write
can land between the bundle and the fence and two installs never drive the same Claude account and repos. The bundle
is the one `backup.create(kind="move")` writes (format 2: snapshot, master key, with "take" the WAL archive and the
kept lineages inside the retention); restoring it on the new server is `backup.py restore` (backup.restore, brief 1).
Until 5d's export (X4) the bundle holds AFClaude's own data only (DB, undo history, master key): the Claude
credentials, transcripts and settings are not in it, and the result says so.

The undo history (D-375: the user decides whether the last `db_wal_retention_days` of the WAL archive come along;
D-379): at a terminal without `--undo-history` one question names the archive's size, window and the extra free
space, Enter = take; without a terminal the flag is required, no silent default. "leave" carries no archive and
deletes nothing: it stays on the old server, fenced. Daily bundles are not carried.

The sequence (everything that can fail without harm runs before the fence):
  0. refusals, nothing changed: inside a service container (rollback.inside_service: run it from a one-off container
     of the image on the same data volume or on the host with the containers stopped), a session-window start within
     30 min (`--force` skips only that), no database or install_id, the choice missing, no archive to take, the master
     key unreadable (backup._master_key_text: needs `cryptography`), too little free space (snapshot + the archive
     twice), a fence standing (a move fence: "already moved");
  1. `--dry-run` stops here and prints the facts and the plan, nothing changed;
  2. automation is paused (reason "moving to another server (D-161)") and the runner is drained (rollback.drain_runner,
     bounded: a session run that does not end is an error, D-234; the drain is lifted on a failure);
  3. the live AFClaude tmux sessions (driven_sessions rows that driven.tmux_alive reports alive) refuse the move unless
     `--live-sessions-saved` (the user confirms each wrote its hand-off and pushed; the names go into the audit row); a
     bridge that can't answer refuses unless `--no-session-check` (recorded in the audit row);
  4. the move FENCE (store.fence_acquire kind "move", phase `fenced`): every other process's write fails with kind
     `fence`, runner, web and MCP exit EXIT_MOVED (77), reads go on;
  5. the writers are gone (rollback.hold_locks) and one BEGIN IMMEDIATE (released at once) shows an in-flight write ended;
  6. "take": the archive is caught up (wal_archive.catch_up: Litestream once more until it has every WAL frame, then
     SIGTERM), phase `archived`;
  7. the bundle (backup.create kind "move": snapshot, key, archive + its newest moment checked against the snapshot,
     `.partial`, own verify, rename), phase `bundled`;
  8. record (action install.moved on the old DB only, after the bundle; audited), phase `moved`; this process stops
     holding the fence, the file stays: nobody writes, ever, until `unfence`.

Failure handling (D-234, D-235): before the fence (2-3) the error leaves the install paused with the reason "a move
failed before the fence: check and resume" and the drain lifted; from the fence to the renamed bundle (4-7) the fence is
released, no `.partial` is left and the install stays paused; once the bundle exists (8) the FENCE STAYS (unfencing would
let two installs run) and the alert names the bundle: finish the move with it, or delete it and `unfence`. A move killed
in phase `fenced`/`archived` leaves a fence whose phase says no bundle was finished: `unfence` ends it after a look at
`out` for a `.partial`. Every failure is alerted through failstop (pause=False: the move paused already).

The fence (store.py): `never goes stale`, its words say "moved to another server", the containers idle on it instead of
restarting, `maintenance end` refuses it. `unfence --new-server-not-running` is the only way back: the D-174 risk (one
Claude login on two servers logs one out) and two installs driving the same repos are why it needs that flag. The runner's
state is settled (runs marked running ended `interrupted`, clean exit, heartbeat now: D-380, D-257) so its first boot
raises no downtime alert. Automation stays paused; the owner resumes after checking. An install that was restored elsewhere and ran there must not be
unfenced; nothing remote can check it.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import timedelta
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import backup  # noqa: E402
import driven  # noqa: E402
import failstop  # noqa: E402
import identity  # noqa: E402
import rollback  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402
import wal_archive  # noqa: E402

CHOICES = actions.MOVE_UNDO_HISTORY
FAIL_SUBJECT = "moving AFClaude to another server failed"
PAUSE_REASON = "moving to another server (D-161)"
FENCE_REASON = "moving to another server"
NO_5D_NOTE = ("this bundle holds AFClaude's own data only (database, undo history, master key): the Claude "
              "credentials, transcripts, settings and hooks are not in it until phase 5d's export")


class MoveError(backup.BackupError):
    """A move or unfence that was refused or failed."""


def _free_dir(path: str) -> str:
    """The nearest existing directory of `path` (the out directory is made by the bundle, after the checks)."""
    p = os.path.abspath(path)
    while not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def archive_facts(db: str, directory: str, strict: bool = True, read_only: bool = False) -> dict[str, Any]:
    """What "take" would carry: the active archive and the kept lineages inside the retention (backup.create's own
    rule) -> {present, files, bytes, oldest_restorable, newest, kept: [names]}; present False: no archive to take.
    An archive that can't be read is a MoveError when `strict` (the user takes it), else (leave, a question) it only
    shows as present with the problem named: leaving it behind needs nothing from it. `read_only`: the database is
    opened with rollback._open(read_only), which writes nothing (a dry run must leave the file as it was)."""
    active = os.path.join(directory, wal_archive.ARCHIVE_SUBDIR)
    if not os.path.isdir(active):
        return {"present": False, "files": 0, "bytes": 0, "oldest_restorable": None, "newest": None, "kept": []}
    conn = rollback._open(db, read_only)
    try:
        retention = timedelta(days=int(actions.get_setting(conn, "db_wal_retention_days")))
    finally:
        conn.close()
    try:
        lo, hi = wal_archive.window(active)
    except wal_archive.WalArchiveError as e:
        if not strict:
            size, files = wal_archive._dir_size(active)
            return {"present": True, "files": files, "bytes": size, "oldest_restorable": None, "newest": None,
                    "kept": [], "problem": str(e)}
        raise MoveError(f"the WAL archive {active} is not usable, so it can't be carried: {e} "
                        "(`--undo-history leave` moves without it; nothing is deleted)") from e
    size, files = wal_archive._dir_size(active)
    kept = backup._kept_lineages(directory, retention)
    for k in kept:
        ks, kf = wal_archive._dir_size(k)
        size, files = size + ks, files + kf
    return {"present": True, "files": files, "bytes": size, "oldest_restorable": wal_archive._iso(lo),
            "newest": wal_archive._iso(hi), "kept": [os.path.basename(k) for k in kept]}


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):.0f} MB"


def ask_undo_history(facts: dict[str, Any], ask: Optional[Callable[[str], str]] = None,
                     out: Callable[[str], object] = lambda m: print(m, file=sys.stderr)) -> str:
    """The terminal question of D-375 (D-379): the archive's size, its window (oldest restorable moment .. now) and the
    extra free space it needs; Enter = take. -> "take" | "leave"; EOF or three unclear answers refuse."""
    a = facts["archive"]
    if not a["present"]:
        out("There is no WAL archive here, so there is no undo history to take along: the new server starts a new one.")
        return "leave"
    out(f"The undo history (the WAL archive: lets `rollback --at` go back to a moment of the last days):\n"
        f"  size {_mb(a['bytes'])} in {a['files']} files, restorable from {a['oldest_restorable']} to now "
        f"(newest file {a['newest']}); taking it along needs about {_mb(2 * a['bytes'])} more free space here "
        f"during the move and {_mb(a['bytes'])} on the new server.\n"
        "  take  = the move file carries it (a rollback on the new server can go back before the move)\n"
        "  leave = the move file is smaller and the new server's undo history starts at the restore "
        "(nothing is deleted here)")
    for _ in range(3):
        try:
            answer = (ask or input)("Take the undo history along? [take]/leave: ").strip().lower()
        except EOFError:
            break
        if answer in ("", "t", "take", "y", "yes"):
            return "take"
        if answer in ("l", "leave", "n", "no"):
            return "leave"
        out(f"{answer!r} is neither take nor leave")
    raise MoveError("no answer to the undo-history question: pass --undo-history take or --undo-history leave")


def live_sessions(conn: Any, alive: Callable[[str], bool] = driven.tmux_alive) -> list[dict[str, Any]]:
    """The AFClaude sessions that are running now: the driven_sessions rows of actions.DRIVEN_KINDS that `alive` (tmux on
    the host, over the bridge in the container) reports alive. A bridge that can't answer is a MoveError (D-235)."""
    out: list[dict[str, Any]] = []
    for r in store.driven_sessions(conn, include_ended=False):
        if r["kind"] not in actions.DRIVEN_KINDS or not r["tmux"]:
            continue
        try:
            up = alive(str(r["tmux"]))
        except Exception as e:  # noqa: BLE001 - the bridge failed: refuse, never guess (D-235)
            raise MoveError(f"can't tell whether AFClaude session {r['tmux']} runs ({type(e).__name__}: {e}); the "
                            "move is refused unless the check is skipped on purpose with --no-session-check") from e
        if up:
            out.append({"session_id": r["session_id"], "kind": r["kind"], "tmux": r["tmux"]})
    return out


def _windows(db: str, cfg: Optional[schedule.Config]) -> schedule.Config:
    """The install's session windows: `cfg` when given, else the ones saved in `db` (not the code defaults), read once
    by the entry point (plan, move) and used for every check of that call."""
    if cfg is not None:
        return cfg
    if not os.path.isfile(db):
        raise MoveError(f"no database at {db}")
    return rollback.schedule_of(db)


def _preflight(out_dir: str, db: str, undo_history: Optional[str], force: bool, dry_run: bool,
               cfg: schedule.Config, actor: Optional[str] = None) -> dict[str, Any]:
    """Step 0: every refusal that changes nothing. -> the facts (also what the dry run prints). `cfg`: the install's
    session windows, resolved once by the entry point (plan, move). `actor`: whose permission for install.moved is
    checked first (D-383); None (the dry run) checks none."""
    directory = rollback.data_dir(db)
    if rollback.inside_service():
        raise MoveError("this is a service container (runner, web or mcp): the service exits on the move fence, the "
                        "container with it, and the move with that. Run it from a one-off container of the same image "
                        "on the same data volume (`docker compose run --rm --entrypoint python3 <runner service> "
                        "backup.py create --move ...`), or on the host with the containers stopped")
    if not os.path.isfile(db):
        raise MoveError(f"no database at {db}")
    if undo_history is not None and undo_history not in CHOICES:
        raise MoveError(f"--undo-history is {' or '.join(CHOICES)}, not {undo_history!r}")
    if undo_history is None and not dry_run:
        raise MoveError("the user decides whether the undo history (the WAL archive) moves along (D-375): pass "
                        "--undo-history take (the move file carries it) or --undo-history leave (the new server "
                        "starts a new one; nothing is deleted here)")
    conn = rollback._open(db, dry_run)        # a dry run writes nothing, not even the journal mode (rollback._open)
    try:
        if actor is not None:
            actions.require_allowed(conn, "install.moved", {}, actor)     # before the fence, not after the bundle
        moved_at = store.get_meta(conn, "moved_at")
    finally:
        conn.close()
    fence = store.fence_read(db)
    if fence is not None:
        if store.fence_kind(fence) == "move":
            raise MoveError("already moved: " + store.fence_message(fence))
        raise MoveError("another maintenance holds the fence: " + store.fence_message(fence))
    if moved_at is not None:
        raise MoveError(f"this install already moved (meta.moved_at {moved_at}) and its fence is gone: if that move was "
                        "aborted and the new server never ran, clear the record with `python3 backup.py unfence "
                        "--new-server-not-running`; otherwise it must not move again")
    live = rollback._live_facts(db, read_only=dry_run)
    if not live["install_id"]:
        raise MoveError(f"the database {db} has no install_id: give it one first with `python3 backup.py stamp`")
    near = rollback.window_start_near(cfg=cfg)
    if near is not None and not force and not dry_run:
        raise MoveError(rollback._near_message(near))
    take = undo_history == "take"
    archive = archive_facts(db, directory, strict=take, read_only=dry_run)
    if take:
        if not archive["present"]:
            raise MoveError(f"no WAL archive at {os.path.join(directory, wal_archive.ARCHIVE_SUBDIR)} to take along: "
                            "use --undo-history leave")
        wal_archive.litestream_bin()       # the catch-up runs Litestream: a missing binary is found before the fence
    conn = rollback._open(db, dry_run)
    try:
        check = store.get_meta(conn, "master_key_check")
    finally:
        conn.close()
    if check is not None:
        backup._master_key_text(directory, check)     # unreadable key / no `cryptography`: before the fence
    size = os.path.getsize(db) + (os.path.getsize(db + "-wal") if os.path.exists(db + "-wal") else 0)
    extra = 2 * archive["bytes"] if take else 0
    free_in = _free_dir(out_dir)
    backup._check_space(free_in, db)
    need = backup.FREE_FACTOR * size + extra
    free = shutil.disk_usage(free_in).free
    if free < need:
        raise backup.DiskSpaceError(f"not enough free space in {free_in} for the move: {free} bytes free, {need} needed "
                                    f"({backup.FREE_FACTOR} x the database + {'twice the archive' if take else 'no archive'})")
    return {"db": db, "install_id": live["install_id"], "install_epoch": live["install_epoch"], "archive": archive,
            "undo_history": undo_history, "expected_bytes": size + (archive["bytes"] if take else 0),
            "free_bytes": free, "needed_bytes": need, "window_start_near": near}


def plan(out_dir: str, db: Optional[str] = None, undo_history: Optional[str] = None, force: bool = False,
         cfg: Optional[schedule.Config] = None, alive: Callable[[str], bool] = driven.tmux_alive) -> dict[str, Any]:
    """The dry run: the facts and the plan of `move`, nothing changed: the database is opened read-only throughout
    (rollback._open), so even its journal mode stays (a bridge that can't answer is told, not refused)."""
    db = os.path.abspath(db or store.DB_PATH)
    cfg = _windows(db, cfg)
    facts = _preflight(os.path.abspath(out_dir), db, undo_history, force, True, cfg)
    directory = rollback.data_dir(db)
    conn = rollback._open(db, True)
    try:
        try:
            sessions: Any = live_sessions(conn, alive)
        except MoveError as e:
            sessions = f"unknown: {e}"
    finally:
        conn.close()
    now = store._utcnow()
    nxt = schedule.session_slots(now, now + timedelta(hours=48), cfg)
    near = facts.pop("window_start_near")
    return dict(facts, dry_run=True, out=os.path.abspath(out_dir), runner_running=rollback.runner_alive(directory),
                session_runs=rollback.session_runs(db, read_only=True), live_sessions=sessions,
                next_window_start=wal_archive._iso(nxt[0][0]) if nxt else None,
                window_start_near=wal_archive._iso(near) if near is not None else None,
                steps=["pause automation and drain the runner", "refuse live AFClaude sessions unless confirmed saved",
                       "take the move fence (writes refused, reads go on)", "wait for the writers to be gone",
                       "catch the WAL archive up (take only)", "write and verify the move bundle",
                       "record install.moved, keep the fence for good"],
                note=NO_5D_NOTE)


def _bundle_since(out_dir: str, install_id: str, since: float) -> Optional[str]:
    """A finished move bundle of this install made since `since` (epoch seconds) in `out_dir`, else None: a move that
    ends in an error after create's rename must keep its fence, whatever the error was (M2)."""
    prefix = f"afclaude-move-{install_id[:8]}-"
    try:
        names = sorted(os.listdir(out_dir))
    except FileNotFoundError:
        return None
    for n in names:
        path = os.path.join(out_dir, n)
        if n.startswith(prefix) and n.endswith(backup.SUFFIX) and os.path.getmtime(path) >= since:
            return path
    return None


def _moved_reason(e: BaseException, before_fence: bool) -> str:
    return (f"a move to another server failed before the fence ({type(e).__name__}); nothing was changed: check and "
            "resume" if before_fence else
            f"a move to another server failed ({type(e).__name__}); the fence was lifted and nothing was changed: "
            "check and resume")


def _failed(db: str, token: Optional[str], bundle: Optional[str], drained: bool, e: BaseException, actor: str) -> None:
    """The error path (module doc): before the fence the pause stays and the drain is lifted; from the fence to the
    bundle the fence ends; once the bundle exists the fence STAYS. Either way an alert (failstop, pause=False: the move
    paused already). Never raises over the real error."""
    detail = f"{type(e).__name__}: {e}"
    try:
        if bundle is not None:
            detail += (f"; the move bundle {bundle} exists, so the maintenance fence STAYS (two installs must not run): "
                       "finish the move with that bundle (copy it, check it with `backup.py verify`, restore it on the "
                       "new server), or delete it and run `python3 backup.py unfence --new-server-not-running`; "
                       "`python3 backup.py maintenance status` shows the phase")
        else:
            try:
                rollback._pause(db, _moved_reason(e, token is None), actor)
            finally:       # the fence always ends before the bundle exists, whatever the pause did
                try:
                    if token is not None:
                        store.fence_release(db, token)
                finally:
                    if drained:
                        rollback.undrain(db)
    except Exception as e2:     # noqa: BLE001 - the error path: say so in the alert, never hide the real failure
        detail += f"; and the clean-up failed too ({type(e2).__name__}: {e2}): `python3 backup.py maintenance status`"
    failstop.fail("move", FAIL_SUBJECT, detail, pause=False)
    if bundle is not None:
        store.fence_handoff(db)         # the fence stays and nothing writes, this process included


def move(out_dir: str, db: Optional[str] = None, undo_history: Optional[str] = None, force: bool = False,
         sessions_saved: bool = False, no_session_check: bool = False, actor: Optional[str] = None,
         wait: float = rollback.LOCK_WAIT_S, max_wait_drain: Optional[timedelta] = None,
         catch_up_timeout: float = wal_archive.CATCH_UP_S, cfg: Optional[schedule.Config] = None,
         alive: Callable[[str], bool] = driven.tmux_alive) -> dict[str, Any]:
    """Move the install of `db` (default store.DB_PATH): the module doc's sequence. -> {bundle, size, sha256, manifest,
    undo_history, sessions, fence, next_steps, note}. Refusals (step 0) change nothing and raise MoveError."""
    db = os.path.abspath(db or store.DB_PATH)
    out_dir = os.path.abspath(out_dir)
    directory = rollback.data_dir(db)
    actor = actor or identity.cli_actor(db)
    cfg = _windows(db, cfg)
    facts = _preflight(out_dir, db, undo_history, force, False, cfg, actor)
    take = undo_history == "take"
    token: Optional[str] = None
    bundle: Optional[str] = None
    started = time.time() - 1
    drained = False
    locks: list[int] = []
    try:
        rollback._pause(db, PAUSE_REASON, actor)
        drained = rollback.drain_runner(db, directory, max_wait_drain)
        if not force:       # again: the drain's wait can be long (as rollback and tools/deploy.py check again)
            near = rollback.window_start_near(cfg=cfg)
            if near is not None:
                raise MoveError(rollback._near_message(near) + " (the drain's wait ran into it; the drain is lifted, "
                                "nothing was changed)")
        sessions: list[str] = []
        if not no_session_check:
            conn = store.connect(db)
            try:
                live = live_sessions(conn, alive)
            finally:
                conn.close()
            sessions = [str(s["tmux"]) for s in live]
            if live and not sessions_saved:
                raise MoveError("these AFClaude sessions are running: " + ", ".join(f"{s['tmux']} ({s['kind']})" for s in live)
                                + ". A session left running can still push to a repo or use the Claude login: let each "
                                "write its hand-off and push, then run the move again with --live-sessions-saved "
                                "(the names go into the audit row)")
        token = store.fence_acquire(db, FENCE_REASON, kind="move")
        locks = rollback.hold_locks(directory, wait)
        conn = store.connect(db)              # the holder: let through its own fence
        try:
            conn.execute("BEGIN IMMEDIATE")   # an in-flight write has ended; no new one can start (the fence)
            conn.rollback()
        finally:
            conn.close()
        caught: Optional[dict[str, Any]] = None
        if take:
            caught = wal_archive.catch_up(db, directory, catch_up_timeout)
        store.fence_phase(db, token, "archived")
        made = backup.create(out_dir, db, with_archive=take, kind="move")
        bundle = made["path"]
        store.fence_phase(db, token, "bundled")
        conn = store.connect(db)
        try:
            actions.perform(conn, "install.moved",
                            {"bundle": os.path.basename(made["path"]), "sha256": made["sha256"],
                             "undo_history": undo_history, "sessions_confirmed": sessions if sessions_saved else None,
                             "session_check": "skipped" if no_session_check else "checked"},
                            actor=actor, via="cli")
        finally:
            conn.close()
        store.fence_phase(db, token, "moved")
        store.fence_handoff(db)
        return {"bundle": made["path"], "size": made["size"], "sha256": made["sha256"], "manifest": made["manifest"],
                "undo_history": undo_history, "sessions_confirmed": sessions if sessions_saved else [],
                "session_check": "skipped" if no_session_check else "checked", "catch_up": caught,
                "fence": store.fence_file(db), "expected_bytes": facts["expected_bytes"],
                "next_steps": [f"copy {made['path']} to the new server and check it there: `python3 backup.py verify BUNDLE`",
                               "stop the containers here: `docker compose down` (the fence keeps them read-only if they "
                               "start again)",
                               "restore on the new server, once: `python3 backup.py restore BUNDLE --into <data dir>` "
                               "(an empty data folder, before the first start of the services)"],
                "note": NO_5D_NOTE + "; restore the bundle once, on one server only"}
    except BaseException as e:
        if bundle is None and token is not None:
            bundle = _bundle_since(out_dir, facts["install_id"], started)   # create finished its rename, then it was interrupted
        _failed(db, token, bundle, drained, e, actor)
        raise
    finally:
        for fd in locks:
            os.close(fd)


def unfence(db: Optional[str] = None, confirmed: bool = False, actor: Optional[str] = None) -> dict[str, Any]:
    """End a move fence (an aborted move: the only way back): refused without `confirmed` (`--new-server-not-running`).
    The fence ends, then the audited install.unfenced clears the moved_* meta. Automation stays paused. With no fence
    but meta.moved_at still set (the record failed after the release) only the record is written."""
    db = os.path.abspath(db or store.DB_PATH)
    if not confirmed:
        raise MoveError("unfence is refused without --new-server-not-running: an install that was restored on the new "
                        "server and ran there must stay fenced (one Claude login used on two servers logs one out, and "
                        "two installs would drive the same repos). Only for an aborted move, once you are sure the new "
                        "server never ran")
    f = store.fence_read(db)
    if f is not None and store.fence_kind(f) != "move":
        raise MoveError("this is a rollback's fence, not a move's: end it with `python3 backup.py maintenance end`")
    actor = actor or identity.cli_actor(db)
    conn = store.connect(db)
    try:
        actions.require_allowed(conn, "install.unfenced", {}, actor)    # D-383: before the fence ends
        moved_at = store.get_meta(conn, "moved_at")
    finally:
        conn.close()
    if f is None and moved_at is None:
        raise MoveError("there is no fence to end")
    if f is not None:
        try:
            locks = rollback.hold_locks(rollback.data_dir(db), 0)    # a running move holds them for its whole run
        except rollback.RollbackError as e:
            raise MoveError(f"a move (or a service) is still running on this install, so the fence stays: {e}") from e
        try:
            store.fence_release(db, None)
        finally:
            for fd in locks:
                os.close(fd)
    # else: the fence is gone but moved_at is still set (the install.unfenced record failed after an earlier release):
    # only the record is written now, the dead end of `create --move` step 0 that sends the user here
    conn = store.connect(db)
    try:
        res: dict[str, Any] = actions.perform(conn, "install.unfenced", {}, actor=actor, via="cli")
        # the runner was ended by the fence: its first boot must not take the time since as downtime (alert + pause,
        # D-257), as after a rollback or a restore (D-380)
        rollback.settle_runner(conn, "ended by a move fence that was undone (unfence): its process is gone", actor)
    finally:
        conn.close()
    note = ("automation stays paused: check the install, then `python3 tasks.py automation resume`; restart the "
            "containers")
    if f is None:
        note = ("there was no fence any more, only the moved record (meta.moved_at) was still set: it is cleared "
                "now; " + note)
    return {"ended": f, "recorded": res, "note": note}


def main(argv: list[str]) -> int:
    """The CLI behind `backup.py create --move` and `backup.py unfence` (backup.main dispatches here)."""
    ap = argparse.ArgumentParser(prog="backup.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="with --move: fence this install and write a move bundle (see move.py)")
    c.add_argument("--move", action="store_true", required=True)
    c.add_argument("--out", required=True, metavar="DIR")
    c.add_argument("--db", default=None)
    c.add_argument("--undo-history", choices=CHOICES, default=None,
                   help="take the 7-day undo history (the WAL archive) along or leave it (asked at a terminal)")
    c.add_argument("--dry-run", action="store_true", help="print the facts and the plan, change nothing")
    c.add_argument("--force", action="store_true", help="skip the check for a session-window start within 30 minutes")
    c.add_argument("--wait", type=float, default=rollback.LOCK_WAIT_S, help="seconds the running services get to stop")
    c.add_argument("--max-wait-drain", type=float, default=None, metavar="MIN",
                   help="minutes to wait for running session runs to end (default: the drain's own span)")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--live-sessions-saved", action="store_true",
                   help="live AFClaude sessions exist and each wrote its hand-off and pushed")
    g.add_argument("--no-session-check", action="store_true", help="do not look for live sessions (recorded)")
    u = sub.add_parser("unfence", help="undo an aborted move: end the move fence")
    u.add_argument("--new-server-not-running", action="store_true",
                   help="confirm the new server never ran (required)")
    u.add_argument("--db", default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "unfence":
            out: Any = unfence(a.db, a.new_server_not_running)
        else:
            choice = a.undo_history
            if a.dry_run:
                out = plan(a.out, a.db, choice, a.force)
            else:
                if choice is None and sys.stdin.isatty():
                    db = os.path.abspath(a.db or store.DB_PATH)
                    facts = {"archive": archive_facts(db, rollback.data_dir(db), strict=False)}
                    choice = ask_undo_history(facts)
                out = move(a.out, a.db, choice, a.force, a.live_sessions_saved, a.no_session_check,
                           wait=a.wait, max_wait_drain=timedelta(minutes=a.max_wait_drain)
                           if a.max_wait_drain is not None else None)
    except (backup.BackupError, wal_archive.WalArchiveError, store.DBError, OSError, ValueError, sqlite3.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
