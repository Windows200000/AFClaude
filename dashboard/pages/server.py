"""Server (docs/phase6c_plan.md §4.10, §5 S11). Checking again, copying, going back and moving stay for phase 7b;
the one write is the owner's "Install now" for the part on the server (action host.renew). Owners only (D-149), the
endpoints as the route.

The part on the server and its memory protection (docs/host_part_update_plan.md §3, §4) are read from what the runner
stored (host_renew's `kit_seen` and `kit_renew`, the memory watch's last look) and the guard's heartbeat file; the
server is never called (host_view, which only reads). The checks shown beside them are set to agree with them, so one state is said one way.

Nothing is checked or computed here a second time: the checks are the stored results of the runner's host_check job
(`host_checks`), the background work `runner_jobs` and its heartbeat, the copies the `backups` table, disk and versions
the snapshot's `host` section and the moments one can go back to its `history` section (rollback.ranges, the code that
restores). What is missing, old or failed is named in `doubts` with since when, so the page never says all is fine
over it (D-235). Nothing of a host, an address or a key leaves: computers by their name and when they were last seen
(D-574), copies by their file name, the folders the page shows."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Literal, get_args

from starlette.concurrency import run_in_threadpool

import actions
import host_view
import identity
import store
from dashboard import login, snapshot_models
from dashboard.api_types import Model
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

CheckName = Literal["bridge", "kit", "tmux", "claude", "logged_in", "mcp", "claude_version", "doctor", "usage",
                    "disk", "clock", "owner_login", "machine", "working_root", "claude_config",
                    "memory"]     # hostcheck.CHECKS
CheckStatus = Literal["ok", "warn", "fail", "skip"]
DoubtKind = Literal["checks_never", "checks_old", "checks_skipped", "backup_none", "backup_old",
                    "continuous_unchecked", "history_unread", "history_unknown", "disk_unknown"]
CHECKS_OLD = timedelta(hours=3)         # the job runs hourly
BACKUP_OLD = timedelta(hours=36)        # a daily copy
WAL_OLD = timedelta(minutes=15)         # the check runs every minute
COPIES_MAX = 1000                       # the newest: the response has a cap
COMPUTERS_MAX = 200
PartKind = Literal["current", "ready", "installing", "failed", "old", "newer", "silent", "cannot", "unmanaged",
                   "available", "broken", "unknown"]
GuardKind = Literal["on", "idle", "down", "needsUpdate", "unmanaged", "unknown"]
Platform = Literal["docker", "coolify", "kubernetes"]
Environment = Literal["coolify", "kubernetes", "other"]
BACKUP_FOLDER = "data/backups"          # backup.py restore takes a path: the one from AFClaude's folder


class CheckOut(Model):
    name: CheckName
    status: CheckStatus


class DiskOut(Model):
    place: Literal["data", "claude", "projects"]
    free_bytes: int


class JobOut(Model):
    name: str
    last_at: str | None                 # the last run that worked
    next_at: str | None
    fails: int


class BackupOut(Model):
    at: str | None                      # the latest daily or weekly copy
    verified_at: str | None
    bytes: int
    kept: int


class BackupProblemOut(Model):
    since: str
    failures: int
    cause: Literal["disk", "other"]


class CopyOut(Model):
    id: str                             # what `backup.py restore` takes
    at: str
    tier: Literal["daily", "weekly", "manual"]
    bytes: int


class GapOut(Model):
    start: str
    end: str | None                     # None: until now


class DoubtOut(Model):
    """A part that can't be counted as fine: never run, old, or not readable."""
    kind: DoubtKind
    since: str | None


class ComputerOut(Model):
    id: int
    name: str
    last_seen_at: str | None


class PartOut(Model):
    """The part installed on the server (plan section 3)."""
    state: PartKind
    version: int | None = None          # this AFClaude's
    installed: int | None = None
    at: str | None = None               # installing since, failed at, or the last answer
    reason: str | None = None
    command: str | None = None          # the line to type on the server
    environment: Environment | None = None      # `available`: where the update has to be made
    press: bool = False                 # the button may be shown


class GuardOut(Model):
    """The memory protection (plan section 3, second table)."""
    state: GuardKind
    last_at: str | None = None
    limit_mb: int | None = None
    reason: str | None = None


class OnServerOut(Model):
    platform: Platform
    part: PartOut
    guard: GuardOut
    asked: bool                         # a press the runner hasn't answered yet
    said: str | None                    # the runner's answer to a press, when it did not ask


class RenewResponse(Model):
    asked: bool


class ServerResponse(Model):
    """GET /api/v1/server."""
    now: str
    checked_at: str | None              # the oldest result shown
    checks: tuple[CheckOut, ...]
    disks: tuple[DiskOut, ...]          # empty: not known (a doubt says so)
    disk_warn_bytes: int
    disk_fail_bytes: int
    heartbeat_at: str | None
    jobs: tuple[JobOut, ...]
    backup: BackupOut
    backup_problem: BackupProblemOut | None
    wal_problem: BackupProblemOut | None
    wal_checked_at: str | None
    database_bytes: int | None
    version: str | None
    claude_version: str | None
    projects_folder: str | None
    data_folder: str | None             # None: AFClaude runs in a container and doesn't know the server's folder
    copies: tuple[CopyOut, ...]
    copying: bool
    history_from: str | None
    gaps: tuple[GapOut, ...]
    doubts: tuple[DoubtOut, ...]
    computers: tuple[ComputerOut, ...]
    host: OnServerOut


def _agreeing(checks: list[CheckOut], on: OnServerOut) -> tuple[CheckOut, ...]:
    """The checks of the same things, set to what the section says: an update that only waits is no fault; a failed,
    outdated or silent part and a protection that doesn't run never pass for fine."""
    found: dict[str, CheckStatus] = {c.name: c.status for c in checks}
    part, guard = on.part.state, on.guard.state
    kit = found.get("kit")
    if part in ("current", "ready", "installing", "available") and kit == "warn":
        found["kit"] = "ok"
    elif part in ("failed", "cannot", "broken") and kit != "fail":
        found["kit"] = "warn"
    elif part in ("old", "newer"):
        found["kit"] = "fail"
    elif part == "silent" and found.get("bridge") != "fail":
        found["bridge"] = "fail"
    if guard in ("on", "idle"):
        found["memory"] = "ok"
    elif guard != "unknown" and found.get("memory") != "fail":
        found["memory"] = "warn"
    names = [c.name for c in checks]
    names += [n for n in get_args(CheckName) if n in found and n not in names]
    return tuple(CheckOut(name=n, status=found[n]) for n in names)


def _older(text: str | None, than: timedelta, now: datetime) -> bool:
    at = store.parse_iso(text)
    return at is None or now - at > than


def _problem(rows: list[store.Row], source: str) -> BackupProblemOut | None:
    row = next((r for r in rows if r["source"] == source), None)
    if row is None:
        return None
    return BackupProblemOut(since=row["since"], failures=row["failures"], cause="disk" if row["cause"] == "disk" else "other")


def _is_this_server(conn: sqlite3.Connection, user_id: int, tokens: list[store.Row]) -> bool:
    """The machine user the set-up made for this server itself (`tasks.py machine register-host`): an owner whose
    tokens were issued for this host's name and never used under another. The name alone is not enough, since a
    computer names itself. Anything less certain stays in the list."""
    host = identity.host_name().casefold()
    return (all(str(t["hostname_at_issue"] or "").casefold() == host
                and str(t["last_hostname"] or host).casefold() == host for t in tokens)
            and any(g["scope"] == "owner" for g in store.list_grants(conn, user_id)))


def _computers(conn: sqlite3.Connection) -> tuple[ComputerOut, ...]:
    """The other computers that can still get in: machine users not revoked and with an unrevoked token, without
    this server's own (D-574)."""
    tokens = store.list_machine_tokens(conn, active_only=True)
    out = []
    for user in store.list_users(conn, "machine"):
        own = [t for t in tokens if t["user_id"] == user["id"]]
        if user["revoked_at"] is None and own and not _is_this_server(conn, user["id"], own):
            seen = [str(t["last_seen_at"]) for t in own if t["last_seen_at"]]
            out.append(ComputerOut(id=user["id"], name=user["label"], last_seen_at=max(seen, default=None)))
    return tuple(out[:COMPUTERS_MAX])


def build(conn: sqlite3.Connection, now: datetime) -> ServerResponse:
    settings = actions.settings(conn)
    doubts: list[DoubtOut] = []

    def doubt(kind: DoubtKind, since: str | None = None) -> None:
        doubts.append(DoubtOut(kind=kind, since=since))

    rows = [r for r in store.host_check_rows(conn) if r["name"] in get_args(CheckName)]
    checked_at = min((str(r["ran_at"]) for r in rows), default=None)
    if checked_at is None:
        doubt("checks_never")
    elif _older(checked_at, CHECKS_OLD, now):
        doubt("checks_old", checked_at)
    elif any(r["status"] == "skip" for r in rows) and not any(r["status"] in ("warn", "fail") for r in rows):
        doubt("checks_skipped", checked_at)

    jobs = store.runner_job_rows(conn)
    beat = jobs.pop("runner", {}).get("heartbeat_at")

    copies = sorted(store.backup_rows(conn), key=lambda r: str(r["created_at"]), reverse=True)
    scheduled = [r for r in copies if r["tier"] != "manual"]
    latest = scheduled[0] if scheduled else None
    problems = store.backup_problem_rows(conn)
    backup_problem = _problem(problems, "backup")
    if backup_problem is None:
        if latest is None:
            doubt("backup_none")
        elif _older(latest["created_at"], BACKUP_OLD, now):
            doubt("backup_old", latest["created_at"])

    wal_problem = _problem(problems, "wal_archive")
    wal_checked = jobs.get("wal_check", {}).get("last_ok_at")
    if wal_problem is None and _older(wal_checked, WAL_OLD, now):
        doubt("continuous_unchecked", wal_checked)

    sections = snapshot_models.read(conn, now)
    found = sections.get("host")
    host = found.data if found is not None and not found.stale else None
    if not isinstance(host, snapshot_models.Host):
        host = None
        doubt("disk_unknown", found.computed_at if found is not None else None)
    found = sections.get("history")
    history = found.data if found is not None and not found.stale else None
    if not isinstance(history, snapshot_models.History):
        history = None
        doubt("history_unknown", found.computed_at if found is not None else None)
    elif history.unreadable:
        doubt("history_unread")

    running = sections.get("runner")
    copying = (running is not None and not running.stale and isinstance(running.data, snapshot_models.Runner)
               and any(r.job == "backup" for r in running.data.running))
    on_server = OnServerOut.model_validate(host_view.read(conn, beat, now))
    return ServerResponse(
        host=on_server,
        now=now.strftime("%Y-%m-%dT%H:%M:%SZ"), checked_at=checked_at,
        checks=_agreeing([CheckOut(name=r["name"], status=r["status"]) for r in rows], on_server),
        disks=tuple(DiskOut(place=d.place, free_bytes=d.free_bytes) for d in host.disks) if host else (),
        disk_warn_bytes=int(float(settings["host_disk_warn_gb"]["value"]) * 1e9),
        disk_fail_bytes=int(float(settings["host_disk_fail_gb"]["value"]) * 1e9),
        heartbeat_at=beat,
        jobs=tuple(JobOut(name=name, last_at=j["last_ok_at"], next_at=j["next_due"],
                          fails=j["consecutive_failures"]) for name, j in jobs.items()),
        backup=BackupOut(at=latest["created_at"] if latest else None,
                         verified_at=latest["verified_at"] if latest else None,
                         bytes=latest["size"] if latest else 0, kept=len(scheduled)),
        backup_problem=backup_problem, wal_problem=wal_problem, wal_checked_at=wal_checked,
        database_bytes=host.database_bytes if host else None,
        version=host.app_version if host else None, claude_version=host.claude_version if host else None,
        projects_folder=settings["working_root"]["value"],
        data_folder=None if store.in_container() else store.data_dir(),
        copies=tuple(CopyOut(id=f"{BACKUP_FOLDER}/{r['file']}", at=r["created_at"], tier=r["tier"], bytes=r["size"])
                     for r in copies[:COPIES_MAX]),
        copying=copying,
        history_from=history.oldest if history else None,
        gaps=tuple(GapOut(start=g.start, end=g.end) for g in history.gaps) if history else (),
        doubts=tuple(doubts), computers=_computers(conn))


async def server(call: Call) -> Reply:
    def read(conn: sqlite3.Connection) -> ServerResponse:
        return build(conn, datetime.now(timezone.utc))

    return Reply(await login._db(call.ctx.db_path, read))


def _renew(db_path: str | None, user_id: int) -> None:
    conn = store.connect(db_path)
    try:
        actions.perform(conn, "host.renew", {}, actor=f"user:{user_id}", via="dashboard")
    except store.InvalidTransition as e:        # the action's own plain words (host_renew.press_refusal)
        raise ApiError(409, "conflict", str(e)) from e
    finally:
        conn.close()


async def renew(call: Call) -> Reply:
    if call.principal is None:
        raise RuntimeError("a session endpoint without a principal")
    await run_in_threadpool(_renew, call.ctx.db_path, call.principal.user_id)
    return Reply(RenewResponse(asked=True))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("server", "GET", "/api/v1/server", "session", None, ServerResponse, server,
             "How the server stands: checks, safety copies, the moments one can go back to, computers. Owners only.",
             role="owner"),
    Endpoint("server_renew", "POST", "/api/v1/server/renew", "session", None, RenewResponse, renew,
             "Ask for the part on the server to be renewed now; the runner does it. Owners only, with a fresh sign-in. "
             "409: refused, with the reason.", role="owner", step_up=True),
)
