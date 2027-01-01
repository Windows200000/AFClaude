#!/usr/bin/env python3
"""The runner's look at the memory guard (D-659, D-663, D-667; docs/memory_protection_plan.md, stage 3; mypy --strict).

The guard (memory_guard.py, started by the host kit) ends runaway commands of AFClaude's sessions. Every minute the runner's
`memory_watch` job (job) does four things here, each whatever became of the others:

  limits     the four settings memory_* -> memory_guard_limits.json in the data folder, whole or not at all. Only what is set is
             in it: for "auto" the guard's own formula holds. No file while nothing was ever set.
  events     what the guard wrote since the last look (memory_guard_events.jsonl): an ended command is a notice for the owner
             (never a pause: the guard did its work), a session at a limit STRIKES times in an hour, "no command to end" and "not
             proven to be a session's" are alerts, "could not end it" and "error" are failures.
  container  what the kernel ended for memory in the runner's own container (cgroup oom_kill): a notice.
  guard      the heartbeat (memory_guard.json). Older than STALE while a session with AFClaude's own Claude folder runs: the kit
             gets one try to bring the guard back (`guard-ensure`), else it is a failure. Coming back twice in an hour is one too.

A failure is failstop.fail: alert and pause (D-235). All of that is only on with kit GUARD_KIT or newer installed; with an older
one there is no guard to look at, and the host check says that the protection waits for the kit install.

Not seen from here: kills in the other containers (that needs docker, which the runner has no access to), a kill of the runner
itself (its next start reports the unclean exit), a guard whose first data folder is another install's (its events and heartbeat
are there; `guard-ensure` still answers whether it runs), sessions in the default Claude folder (not covered by the guard).
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat
import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import actions  # noqa: E402
import driven  # noqa: E402
import failstop  # noqa: E402
import host  # noqa: E402
import runner_jobs  # noqa: E402
import runner_state  # noqa: E402
import store  # noqa: E402
import workroot  # noqa: E402

COMPONENT = "memory_watch"
ACTOR = "runner:memory_watch"
BEAT_FILE, EVENTS_FILE, LIMITS_FILE = "memory_guard.json", "memory_guard_events.jsonl", "memory_guard_limits.json"
SETTINGS = {"memory_session_mb": "session_mb", "memory_total_mb": "total_mb", "memory_floor_mb": "floor_mb", "memory_procs": "procs"}

STALE = timedelta(seconds=60)
AGAIN = timedelta(hours=1)               # the guard brought back twice within this: it keeps stopping
RETRY = timedelta(minutes=10)            # while paused for a guard that can't be started: between two tries
STRIKES, STRIKE_SPAN = 3, timedelta(hours=1)
SAME = timedelta(hours=24)               # the same program in the same project: one notice in this time
NOTICES_MAX = 5                          # different ones in this time; then one that says so
ALERT_AGAIN = timedelta(hours=6)
RECENT = timedelta(hours=1)              # a failure the guard reported longer ago (the runner was down) is only logged
KEEP = timedelta(days=7)
READ_MAX = 2 * 1024 * 1024
NO_LINK = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC      # the data folder is shared with the host

# failure and alert subjects (owner_text.RULES has the owner's words for each)
NOT_RUNNING = "the memory guard is not running"
KEEPS_STOPPING = "the memory guard keeps stopping"
NOT_ENDED = "the memory guard can't end a command"
GUARD_ERROR = "the memory guard reports an error"
BAD_LIMITS = "the memory limits can't be used"
LOOK_FAILED = "the look at the memory guard failed"
KEEPS_HITTING = "a session keeps hitting the memory limits"
NO_VICTIM = "too much memory is used and the memory guard finds no command to end"
OUTSIDE = "a command that may be a session's uses too much memory and is not ended"

TITLE_MEMORY = "AFClaude ended a command that used too much memory"
TITLE_PROCS = "AFClaude ended a command that started too many processes"
TITLE_BOX = "AFClaude ended a container that used too much memory"
TITLE_BOX_PROCS = "AFClaude ended a container that started too many processes"
TITLE_MANY = "AFClaude ended many commands that used too much memory"
TEXT_MANY = ("Today AFClaude had to end more different commands than it writes single messages about. More of them get no message of "
             "their own until tomorrow; the task-manager can look them up. The work goes on.")
TITLE_CONTAINER = "A background job of AFClaude used too much memory"
TEXT_CONTAINER = ("The server ended a background job of AFClaude, because the jobs together went over their memory limit{limit}. "
                  "The other jobs go on, and the ended one runs again at its next time.")

# the runner container's own memory cgroup: (count of kills, limit), cgroup v1 and v2
CGROUPS = (("/sys/fs/cgroup/memory/memory.oom_control", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
           ("/sys/fs/cgroup/memory.events", "/sys/fs/cgroup/memory.max"))
PID1_STAT = "/proc/1/stat"


# ---------------------------------------------------------------- the host

def guard_kit() -> bool:
    """Is a kit with the guard installed? Asks it; raises when the bridge does not say."""
    return bool(host.has_guard_kit(timeout=30))  # type: ignore[no-untyped-call]  # host.py is untyped legacy


def bring_back() -> tuple[bool, str]:
    """The kit's `guard-ensure` -> (the guard runs now, what was done or why it does not; "" when it ran already)."""
    r = host.run_on_host(["guard-ensure"], timeout=120)  # type: ignore[no-untyped-call]  # host.py is untyped legacy
    lines = [line.strip() for line in str(r.stderr or "").splitlines() if line.strip()]
    said = lines[-1][:400] if lines else ""
    return r.returncode == 0, said if r.returncode == 0 or said else f"the kit answered with exit code {r.returncode}"


def session_runs(conn: Any) -> bool:
    """Does a session of AFClaude's own Claude folder run now? (A phone message is no such row: it can start no process.)"""
    for row in store.driven_sessions(conn, include_ended=False):
        if row["kind"] in actions.DRIVEN_KINDS and row["tmux"] and row["config_dir"] not in (None, "", workroot.DEFAULT_DIR) \
                and driven.tmux_alive(str(row["tmux"])):
            return True
    return False


# ---------------------------------------------------------------- the data folder

def _path(name: str) -> str:
    return os.path.join(runner_state.data_dir(), name)


def _read(path: str, inode: int = 0, offset: int = 0) -> Optional[tuple[bytes, int, int]]:
    """(content from `offset` on if it is still the file `inode`, else from its start; its inode; where that began); None: no file."""
    try:
        fd = os.open(path, os.O_RDONLY | NO_LINK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path} is no regular file")
        begin = offset if st.st_ino == inode and offset <= st.st_size else 0
        fh.seek(begin)
        return fh.read(READ_MAX), st.st_ino, begin


def read_beat() -> dict[str, Any]:
    """The guard's heartbeat, {} without a usable one."""
    got = _read(_path(BEAT_FILE))
    try:
        beat = json.loads(got[0]) if got else {}
    except ValueError:
        return {}
    return beat if isinstance(beat, dict) else {}


def _when(value: object) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def is_live(beat: dict[str, Any], now: datetime) -> bool:
    at = _when(beat.get("at"))
    return at is not None and abs(now - at) <= STALE and not beat.get("stopped") and not beat.get("dry_run")


def new_lines(seen: Optional[list[int]]) -> tuple[list[str], Optional[list[int]]]:
    """The whole event lines since `seen` ([inode, offset]), also the end of the file that moved to .1 meanwhile."""
    inode, offset = seen or (0, 0)
    lines: list[str] = []
    for part in (".1", ""):
        got = _read(_path(EVENTS_FILE) + part, inode, offset)
        if got is None or (part and got[1] != inode):
            continue
        data = got[0][:got[0].rfind(b"\n") + 1]               # a line still being written is read next time
        lines += data.decode("utf-8", "replace").splitlines()
        seen = [got[1], got[2] + len(data)]
        if part and got[2] + len(got[0]) < os.path.getsize(_path(EVENTS_FILE) + part):
            break                                             # more of the old file is left than one look reads
    return lines, seen


# ---------------------------------------------------------------- words

def plain_name(name: object, instead: str) -> str:
    """A program's or project's name as a notice may show it (actions.notice_unreadable refuses file names, underscores ...)."""
    text = " ".join(re.sub(r"[^\w .:+-]", " ", str(name)).split())[:60]
    for this in (text, re.sub(r"\.\w{1,5}$", "", text).replace("_", " ").strip()):
        if re.search(r"\w", this) and not actions.notice_unreadable("", f'"{this}"'):
            return this
    return instead


def size(mb: int) -> str:
    return f"{mb} MB" if mb < 1024 else f"{mb / 1024:.1f}".removesuffix(".0") + " GB"


def notice_for(event: dict[str, Any], project: Optional[str], before: int) -> tuple[str, str]:
    """(title, text) of the notice about one ended command or container; `before`: how often it happened since the last notice about it."""
    program, limit = plain_name(event["program"], ""), event["limit"]
    box = bool(event.get("container"))
    called = plain_name(event.get("container_name") or "", "") if box else ""
    if called:
        head = f'AFClaude ended the container "{called}"'
    elif box:
        head = "AFClaude ended a container" + (f' with the program "{program}"' if program else "")
    else:
        head = "AFClaude ended " + (f'the program "{program}"' if program else "a program")
    named = plain_name(project, "") if project else ""
    head += f" in the project {named}" if named else " in one of its Claude sessions"
    title, used = TITLE_BOX if box else TITLE_MEMORY, f"it had grown to {size(int(event['size_mb']))}"
    if limit == "procs":
        title = TITLE_BOX_PROCS if box else TITLE_PROCS
        text = (f"{head}: {int(event['measured'])} processes were running in its session. One session may run {int(event['allowed'])}, "
                "so that the server keeps answering.")
    elif limit == "floor":
        text = (f"{head}: {used} while the server had only {size(int(event['measured_mb']))} of memory left. AFClaude always keeps "
                f"{size(int(event['allowed_mb']))} free.")
    else:
        who = {"session": "one Claude session", "total": "all Claude sessions of AFClaude"}[limit]
        text = f"{head}: {used}. The commands of {who} may use {size(int(event['allowed_mb']))} together, so that the server keeps answering."
    # docker leaves a container it was told to kill off, whatever its restart policy ("always": until docker itself starts again)
    text += " The container stays off until somebody starts it again." if box else " The work goes on."
    if before:
        text += f" Since the last message about it, this happened {before} more time{'s' if before > 1 else ''}."
    return title, text


# ---------------------------------------------------------------- one look

class Look:
    def __init__(self, conn: Any, doc: dict[str, Any], now: datetime) -> None:
        self.conn, self.doc, self.now = conn, doc, now
        self.failures: dict[str, str] = {}      # subject: detail
        self._kit: Optional[bool] = None
        for part in ("noticed", "strikes", "told"):
            doc.setdefault(part, {})

    def _within(self, at: object, span: timedelta) -> bool:
        when = _when(at)
        return when is not None and self.now - when < span

    def kit_on(self) -> bool:
        """Is the check on: kit GUARD_KIT or newer. While the last host check saw an older one and no guard ever wrote here, it is
        not asked again. A bridge that does not answer is only a failure when the guard was there: else the host check's."""
        if self._kit is None:
            recorded = next((str(r["kit_version"] or "") for r in store.host_check_rows(self.conn) if r["name"] == "kit"), "")
            had = recorded.isdigit() and int(recorded) >= host.GUARD_KIT
            if recorded.isdigit() and not had and not os.path.lexists(_path(BEAT_FILE)):
                self._kit = False
            else:
                try:
                    self._kit = guard_kit()
                except Exception as e:  # noqa: BLE001 - see the docstring: raised, or said in the log
                    if had:
                        raise
                    sys.stderr.write(f"memory_watch: the installed kit could not be asked: {type(e).__name__}: {e}\n")
                    self._kit = False
        return self._kit

    def alert(self, subject: str, key: str, detail: str) -> None:
        """An alert without a pause, the same one again only after ALERT_AGAIN."""
        if not self._within(self.doc["told"].get(key), ALERT_AGAIN):
            self.doc["told"][key] = store.iso(self.now)
            failstop.fail(COMPONENT, subject, detail, pause=False)

    def post(self, title: str, text: str, source: str) -> None:
        actions.perform(self.conn, "notice.post_once", {"title": title, "text": text, "source": source}, actor=ACTOR, via="runner")

    # limits

    def limits(self) -> str:
        wanted: dict[str, int] = {}
        for key, name in SETTINGS.items():
            value, source = actions.effective_setting(self.conn, key)
            if source.startswith("invalid"):      # e.g. the database moved to a smaller host: the guard keeps what it has
                self.failures[BAD_LIMITS] = f"the setting {key} is {source}; the limits file stays as it is"
                return "limits not written"
            if value != "auto":
                wanted[name] = int(value)
        path = _path(LIMITS_FILE)
        try:
            have = _read(path)
        except OSError:                           # a link: replaced below, never followed
            have = (b"", 0, 0)
        text = (json.dumps(wanted, sort_keys=True) + "\n").encode()
        if (have is None and not wanted) or (have is not None and have[0] == text):
            return "limits unchanged"
        new = path + ".new"
        try:
            os.unlink(new)
        except FileNotFoundError:
            pass
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NO_LINK, 0o644), "wb") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(new, path)
        return f"limits written: {text.decode().strip()}"

    # events

    def events(self) -> str:
        lines, seen = new_lines(self.doc.get("events"))
        ended, broken = 0, []
        for line in lines:
            try:
                event = json.loads(line)
                at, kind = _when(event["at"]), event["kind"]
                if at is None:
                    raise ValueError(f"no time: {event['at']!r}")
                if kind == "ended" and self.now - at < SAME:
                    self.ended(event, at)
                    ended += 1
                elif kind in ("not_ended", "error") and self.now - at < RECENT:
                    what = event["why"] if kind == "not_ended" else event["what"]
                    self.failures.setdefault(NOT_ENDED if kind == "not_ended" else GUARD_ERROR, f"{event['at']}: {what}"[-1500:])
                elif kind == "no_victim" and self.now - at < RECENT:
                    other = plain_name(event.get("other_program") or "", "")
                    most = f' (the most uses "{other}": {size(int(event["other_mb"]))})' if other else ""
                    self.alert(NO_VICTIM + most, f"no_victim {event['limit']}", line[:600])
                elif kind == "outside" and self.now - at < RECENT:
                    self.alert(OUTSIDE, "outside", line[:600])
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                broken.append(f"{type(e).__name__}: {e}")
        if broken:
            self.failures.setdefault(LOOK_FAILED, f"{len(broken)} line(s) of the guard's event file can't be read, the first: {broken[0]}")
        self.doc["events"] = seen
        self.tidy()
        return f"{len(lines)} event(s), {ended} command(s) ended"

    def ended(self, event: dict[str, Any], at: datetime) -> None:
        cwd = str(event.get("session_cwd") or "")
        project = store.get_project(self.conn, cwd) if cwd.startswith("/") else None
        name = str(project["name"]) if project else None
        what = f"container {event.get('container_name') or event['program']}" if event.get("container") else plain_name(event["program"], "")
        key = f"{name or cwd}|{what}"
        source = f"memory:{event['id']}:{event['at']}"
        noticed = self.doc["noticed"]
        last = noticed.get(key)
        title, text = notice_for(event, name, int(last["more"]) if last else 0)       # first: a broken line changes nothing
        if last and self._within(last["at"], SAME):
            noticed[key] = {**last, "more": int(last["more"]) + 1}
        elif sum(1 for n in noticed.values() if self._within(n["at"], SAME)) >= NOTICES_MAX:
            self.post(TITLE_MANY, TEXT_MANY, f"memory:many:{self.now:%Y-%m-%d}")
        else:
            self.post(title, text, source)
            noticed[key] = {"at": store.iso(self.now), "more": 0}
        session = str(int(event["session_pid"]))
        hits = [t for t in self.doc["strikes"].get(session, []) if at - (_when(t) or at) < STRIKE_SPAN] + [str(event["at"])]
        self.doc["strikes"][session] = hits[-STRIKES:]
        if len(hits) >= STRIKES:
            self.alert(KEEPS_HITTING, f"strikes {session}", f"{len(hits)} commands of the session with pid {session} in {cwd or 'an unknown folder'} "
                       f"were ended within an hour, the last one: {plain_name(event['program'], 'a program')}, {event['size_mb']} MB, "
                       f"limit {event['limit']}. The session goes on.")

    def tidy(self) -> None:
        for part in ("noticed", "strikes", "told"):
            self.doc[part] = {k: v for k, v in self.doc[part].items()
                              if self._within(v["at"] if isinstance(v, dict) else v[-1] if isinstance(v, list) else v, KEEP)}

    # the runner's own container

    def container(self) -> str:
        found = container_kills()
        if found is None:
            return "container kills not visible"
        life, count, limit_mb = found
        last = self.doc.get("container") or {}
        new = count - (int(last["count"]) if last.get("life") == life else 0)
        self.doc["container"] = {"life": life, "count": count}
        if new > 0 and not self._within(self.doc["told"].get("container"), SAME):
            self.doc["told"]["container"] = store.iso(self.now)
            self.post(TITLE_CONTAINER, TEXT_CONTAINER.format(limit=f" of {size(limit_mb)}" if limit_mb else ""), f"memory:container:{life}:{count}")
        return f"{max(new, 0)} job(s) ended for memory in this container"

    # the guard

    def guard(self) -> str:
        beat = read_beat()
        self.doc.pop("guard", None)             # "on" | "idle" | "down": what this look found, for the Server page
        if is_live(beat, self.now):
            self.doc["guard"] = "on"
            self.doc.pop("trouble", None)
            if beat.get("limits_error"):
                self.failures.setdefault(GUARD_ERROR, str(beat["limits_error"])[:600])
            return f"guard runs, {len(beat.get('sessions') or [])} session(s)"
        if not self.kit_on():
            return "no guard yet: the protection waits for the kit install"
        if not session_runs(self.conn):
            self.doc.pop("trouble", None)
            self.doc["guard"] = "idle"
            return "no guard and no session"
        trouble = self.doc.get("trouble")
        if trouble and self._within(trouble["at"], RETRY) and failstop.paused()["paused"]:
            self.failures[NOT_RUNNING] = str(trouble["why"])
            self.doc["guard"] = "down"
            return "guard still not running"
        runs, said = bring_back()
        old = f"last heartbeat {beat.get('at') or 'never'}"
        if not runs:
            self.doc["trouble"] = {"at": store.iso(self.now), "why": f"{said} ({old})"}
            self.failures[NOT_RUNNING] = f"{said} ({old}); a session runs without it, and no new one starts"
            self.doc["guard"] = "down"
            return "guard could not be started"
        self.doc.pop("trouble", None)
        self.doc["guard"] = "on"
        if not said:
            return "guard runs" if is_live(read_beat(), store._utcnow()) else "guard runs, but reports in the data folder of another install"
        if self._within(self.doc.get("brought_back"), AGAIN):
            self.failures[KEEPS_STOPPING] = (f"it was brought back at {self.doc['brought_back']} and again now ({said}, {old}); its log on the "
                                             "host, memory_guard.log beside the kit, says why it ended")
        self.doc["brought_back"] = store.iso(self.now)
        return f"WARN: the guard was gone ({old}): {said}"


def container_kills() -> Optional[tuple[str, int, int]]:
    """(this container's life, processes the kernel ended for memory in it, its limit in MB or 0); None outside a container or
    where the kernel does not count them."""
    if not host.in_container():
        return None
    for events, limit in CGROUPS:
        try:
            with open(events, encoding="ascii") as fh:
                counts = dict(line.split() for line in fh if len(line.split()) == 2)
        except FileNotFoundError:
            continue
        if "oom_kill" not in counts:
            continue
        with open(limit, encoding="ascii") as fh:
            most = fh.read().strip()
        with open(PID1_STAT, encoding="utf-8", errors="replace") as fh:
            began = fh.read().rpartition(")")[2].split()[19]
        mb = int(most) // 1024 ** 2 if most.isdigit() else 0
        return f"{socket.gethostname()}:{began}", int(counts["oom_kill"]), mb if mb < actions.host_ram_mb() else 0
    return None


def look(conn: Any, now: Optional[datetime] = None) -> tuple[str, dict[str, str]]:
    """One look -> (the log line, the failures {subject: detail}; reported here already)."""
    doc = runner_state.load(COMPONENT, default={})
    if getattr(doc, "unavailable", False):
        raise RuntimeError("the state of the last look can't be read")
    this = Look(conn, doc, now or datetime.now(timezone.utc))
    said: list[str] = []
    parts: tuple[Callable[[], str], ...] = (this.limits, this.events, this.container, this.guard)
    for part in parts:
        try:
            said.append(part())
        except Exception as e:  # noqa: BLE001 - reported below like every failure; the other parts still run
            this.failures.setdefault(LOOK_FAILED, f"{part.__name__}: {type(e).__name__}: {e}"[:600])
    runner_state.save(COMPONENT, doc, conn=conn)
    line = "; ".join(said)
    if this.failures:
        try:
            on = this.kit_on()
        except Exception:  # noqa: BLE001 - the guard was there: its failures count (and this one is among them)
            on = True
        if not on:
            return f"{line}; not reported, the protection waits for the kit install: {this.failures}", {}
        for subject, detail in this.failures.items():
            failstop.fail(COMPONENT, subject, detail)
        line += "; FAILED: " + ", ".join(this.failures)
    return line, this.failures


def renewal(conn: Any) -> str:
    """The host part's renewal (host_renew.py), once a minute with the guard's look; it alerts for itself and never pauses."""
    import host_renew
    return host_renew.watch(conn)


def job() -> str:
    """The runner's `memory_watch` job (runner_jobs.memory_watch_tick)."""
    conn = store.connect()
    try:
        line, failures = look(conn)
        line = "; ".join(part for part in (line, renewal(conn)) if part)
    finally:
        conn.close()
    if failures:
        raise runner_jobs.Reported(line)
    return line


if __name__ == "__main__":
    print(job())
