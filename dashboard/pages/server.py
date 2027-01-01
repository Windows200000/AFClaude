"""Server (docs/phase6c_plan.md §4.10, §5 S11). Checking again, copying, going back and moving stay for phase 7b;
the one write is the owner's "Install now" for the part on the server (action host.renew). Owners only (D-149), the
endpoints as the route.

The part on the server and its memory protection (docs/host_part_update_plan.md §3, §4) are read from what the runner
stored (host_renew's `kit_seen` and `kit_renew`, the memory watch's last look) and the guard's heartbeat file; the
server is never called. The checks shown beside them are set to agree with them, so one state is said one way.

Nothing is checked or computed here a second time: the checks are the stored results of the runner's host_check job
(`host_checks`), the background work `runner_jobs` and its heartbeat, the copies the `backups` table, disk and versions
the snapshot's `host` section and the moments one can go back to its `history` section (rollback.ranges, the code that
restores). What is missing, old or failed is named in `doubts` with since when, so the page never says all is fine
over it (D-235). Nothing of a host, an address or a key leaves: computers by their name and when they were last seen
(D-574), copies by their file name, the folders the page shows."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, get_args

from starlette.concurrency import run_in_threadpool

import actions
import host
import host_renew
import identity
import memory_watch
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
PRESS_SAID = timedelta(hours=1)         # how long the runner's answer to a press stays on the page
REASON_MAX = 300
# a reason is the server's or the bridge's own words: no address, path, account, host name or fingerprint leaves
SECRETS = re.compile(
    r"SHA256:\S+|\S+@\S+|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?|\b(?:[0-9a-fA-F]{1,4}:){2,}:?[0-9a-fA-F:]*[0-9a-fA-F]"
    r"|(?<![\w])(?:~|\.{1,2})?/[^\s'\",;:()]+|(?<=host )[^\s:,]+|\b[0-9a-f]{12,}\b"
    r"|\b(?:[A-Za-z0-9-]+\.){2,}[A-Za-z]{2,}\b")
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


def plain(text: str, keep: str = "") -> str:
    """`text` without anything of a host (SECRETS); `keep` (the line to type) stays as it is."""
    parts = text.split(keep) if keep else [text]
    return keep.join(SECRETS.sub("…", part) for part in parts)[:REASON_MAX + len(keep)]


def _number(text: object) -> int | None:
    return int(text) if isinstance(text, str) and text.isdigit() else None


def _part(seen: Mapping[str, Any] | None, rec: Mapping[str, Any] | None, plat: str, now: datetime) -> PartOut:
    """host_renew.part_state as the page shows it; old or unreadable is `unknown` or `silent`, never an old state."""
    info = seen.get("info") if seen else None
    want = _number(host.HOST_KIT_VERSION)
    if plat == "kubernetes":
        have = _number(info.get("kit_version")) if info else None
        if have is not None and want is not None and have < want and seen and not _older(seen.get("at"), CHECKS_OLD, now):
            return PartOut(state="available", version=want, installed=have, environment="kubernetes")
        return PartOut(state="unmanaged")
    if seen is None:
        return PartOut(state="unknown")
    if info is None:
        if not seen.get("error"):
            return PartOut(state="unknown", at=seen.get("at"))
        if _older(seen.get("at"), CHECKS_OLD, now):
            return PartOut(state="unknown", at=seen.get("last_at"))
        return PartOut(state="silent", at=seen.get("last_at"), reason=plain(str(seen["error"])))
    asked = rec is not None and rec.get("outcome") == "asked" and not _older(rec.get("at"), CHECKS_OLD, now)
    if _older(seen.get("at"), CHECKS_OLD, now) and not asked:
        return PartOut(state="unknown", at=seen.get("at"))
    got = host_renew.part_state(info, rec, plat)
    line, state = host_renew.command_line(), got["state"]
    base: dict[str, Any] = {"version": want, "installed": _number(got["installed"])}
    coolify = plat == "coolify"
    if state == "newer":
        return PartOut(state="newer", command=f"cd {host.repo_dir()} && git pull && python3 tools/deploy.py", **base)
    if state == "current":
        return PartOut(state="broken" if seen.get("error") else "current", **base)
    if state == "installing":
        return PartOut(state="installing", at=got["since"], **base)
    if state == "failed":
        if got["lost"]:
            return PartOut(state="failed", at=got["at"], reason=plain(got["reason"]),
                           command=host_renew.repair_line(got["lost"]), **base)
        if "git " in got["reason"]:         # no checkout to renew from (host_renew._failed's own test)
            return PartOut(state="available", environment="coolify" if coolify else "other", command=line, **base)
        return PartOut(state="failed", at=got["at"], reason=plain(got["reason"]), press=not coolify,
                       command=line if coolify else None, **base)
    if got.get("paused"):
        press = state == "ready" and not coolify
        return PartOut(state="old", press=press, command=None if press else line, **base)
    if state == "cannot":
        why = ("The installed part can't be asked to renew itself" if got["why"] == "unasked"
               else "This version was taken back on the server")
        return PartOut(state="cannot", reason=why, command=line, **base)
    if coolify:
        return PartOut(state="available", environment="coolify", command=line, **base)
    return PartOut(state="ready", press=True, **base)


def _guard(conn: sqlite3.Connection, seen: Mapping[str, Any] | None, plat: str, beating: bool,
           now: datetime) -> GuardOut:
    """The guard's heartbeat when it is fresh, else what the runner's last look found. `beating`: the runner reports."""
    if plat == "kubernetes":
        return GuardOut(state="unmanaged")
    info = seen.get("info") if seen else None
    have = _number(info.get("kit_version")) if info else None
    if have is not None and have < host.GUARD_KIT:
        return GuardOut(state="needsUpdate")
    beat = memory_watch.read_beat()
    if memory_watch.is_live(beat, now):
        limits = beat.get("limits")
        total = limits.get("total_mb") if isinstance(limits, dict) else None
        return GuardOut(state="on", last_at=str(beat["at"]), limit_mb=total if isinstance(total, int) else None)
    watch = actions.state_unflatten("memory_watch", store.state_rows(conn, "memory_watch"))
    found = watch.get("guard")
    if found == "down":
        trouble = watch.get("trouble")
        why = str(trouble.get("why")) if isinstance(trouble, dict) else "It gives no sign"
        return GuardOut(state="down", reason=plain(why))
    return GuardOut(state="idle" if found == "idle" and beating else "unknown")


def _host_out(conn: sqlite3.Connection, beat: str | None, now: datetime) -> OnServerOut:
    doc = actions.runner_state_get(conn)
    seen = doc.get(host_renew.SEEN)
    seen = seen if isinstance(seen, dict) else None
    rec, _ = host_renew.state(conn)
    plat = host_renew.platform()
    part = _part(seen, rec, plat, now)
    press = doc.get(host_renew.PRESS)
    asked, said = False, None
    if isinstance(press, dict) and not _older(press.get("at"), PRESS_SAID, now) and part.state in ("ready", "failed", "old"):
        answer = press.get("answer")
        if answer is None:
            asked = True
        elif answer != "asked":
            said = plain(str(answer), host_renew.command_line())
    return OnServerOut(platform="kubernetes" if plat == "kubernetes" else "coolify" if plat == "coolify" else "docker",
                   part=part, guard=_guard(conn, seen, plat, not _older(beat, memory_watch.STALE, now), now),
                   asked=asked, said=said)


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
    on_server = _host_out(conn, beat, now)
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
