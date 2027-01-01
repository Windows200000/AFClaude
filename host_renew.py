#!/usr/bin/env python3
"""The runner asks the host part to renew itself (docs/host_part_update_plan.md step 4; D-692, D-718, D-720; mypy --strict).

`step` (memory_watch's job, every minute) asks the installed kit once per version (`kit-renew VERSION FINGERPRINT`) at a quiet
moment (`busy`) and reads how it ends from `kit-version`, also after a restart in the middle. After a failure: one alert with the
reason and the line to type, and only the button (action `host.renew`, `tasks.py host renew`) or a deploy tries again.

State, in runner_state 'runner': `kit_renew` {version, fingerprint, at, by, outcome: asked|done|failed, reason, alerted} and
`kit_renew_press` {at, actor, answer} (the owner's press; `answer` once the runner has taken it). A renewal replaces the memory
guard: when it can't be told that no session works, nothing is asked. An open session that is idle (`not_idle`) is no obstacle: its
Claude and tmux go on untouched."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import actions  # noqa: E402
import driven  # noqa: E402
import failstop  # noqa: E402
import host as _host  # noqa: E402
import identity  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402

host: Any = _host                     # host.py is untyped legacy

COMPONENT = "host_renew"
ACTOR = "runner:host_renew"
STATE, PRESS, BROKEN = "kit_renew", "kit_renew_press", "kit_renew_broken"
SEEN = "kit_seen"                       # the last answer of the installed kit, for the Server page (the web container has no bridge)
NEAR = timedelta(minutes=30)          # no ask this close to a window start or a planned act
ASK_WAIT = timedelta(minutes=10)      # asked, and no word of how it ended: failed
BROKEN_AGAIN = timedelta(hours=6)
BOOT_QUIET = timedelta(minutes=15)    # after a runner start: a deploy lifts its drain with it and renews the part itself
KIT_BACKOFF = timedelta(minutes=10)   # host_exec.py's RENEW_BACKOFF: so long after a failure the kit refuses the next
ANSWER_WAIT = 90                      # seconds `host renew` waits for the runner's answer
LOST = re.compile(r"(?P<why>.*?); and going back to kit (?P<old>\d+) failed too(?:: (?P<second>.*?))?(?:\. Repair with.*)?\Z", re.S)
DENIED = re.compile(r"denied \(kit-renew: (.*?)\)?\Z", re.S)
RENEW_KIT = 19                        # the first kit that knows `kit-renew`
BERLIN = ZoneInfo("Europe/Berlin")

KUBERNETES_TEXT = ("AFClaude can't manage memory in Kubernetes. Set `resources.limits.memory` for its containers there. "
                   "Claude sessions need a server of their own.")
DEPLOY_TEXT = ". A session can't renew it during its own turn; the deploy does it: python3 tools/deploy.py"
NO_CHECKOUT_TEXT = "AFClaude can't renew its part on the server here"


# ---------------------------------------------------------------- platform and words

def platform(env: Optional[Mapping[str, str]] = None) -> str:
    """"kubernetes", "coolify" or "" (plain Docker, and everything unknown): only picks the words, and no ask there."""
    env = os.environ if env is None else env
    if env.get("KUBERNETES_SERVICE_HOST"):
        return "kubernetes"
    return "coolify" if env.get("COOLIFY_RESOURCE_UUID") else ""


def command_line() -> str:
    """The line the owner types on the server."""
    return (f"cd {host.repo_dir()} && docker/install_host_bridge.sh --renew {host.HOST_KIT_VERSION} "
            f"{host.kit_fingerprint()}")


def repair_line(old: str) -> str:
    """What the owner types when the way back failed too. Built here: the kit cuts its reason at 500 characters, and with it its
    own line."""
    return (f'cd "${{XDG_DATA_HOME:-$HOME/.local/share}}/afclaude/host-kit" && ln -sfn {old} current && '
            f"python3 {old}/guard_start.py ensure")


def _why(e: Exception) -> str:
    """A failed bridge call in words for the owner: no ssh command, no "host_exec: denied (...)" around the kit's reason."""
    if isinstance(e, subprocess.TimeoutExpired):
        return f"no answer within {e.timeout:g} seconds"
    denied = DENIED.search(str(e).strip())
    return denied[1] if denied else str(e)


def _taken_back(renew: Optional[Mapping[str, Any]]) -> bool:
    """Somebody went back from this code's version on the server (`--undo`, `--back`): only a person installs it again."""
    return renew is not None and renew.get("action") in ("undo", "back") and renew.get("from") == host.HOST_KIT_VERSION


def _hm(at: object) -> str:
    when = store.parse_iso(at) if isinstance(at, str) else None
    return when.astimezone(BERLIN).strftime("%H:%M") if when else "an unknown time"


def part_state(info: Mapping[str, Any], rec: Optional[Mapping[str, Any]], plat: str = "") -> dict[str, Any]:
    """How the installed part stands, from its kit-version answer `info` and this version's `kit_renew` entry `rec`: the one
    decision tree behind `describe` and the Server page. `state`: newer|current|installing|failed|ready|cannot; `failed` with
    `lost` (the old version) when the way back failed too; `paused` when the installed part is too old to start sessions."""
    want = host.HOST_KIT_VERSION
    have = str(info["kit_version"])
    got: dict[str, Any] = {"installed": have, "version": want}
    if host.kit_is_newer(have):
        return {**got, "state": "newer"}
    if have == want:
        return {**got, "state": "current"}
    renew = host.renewal_of(dict(info))
    if renew is not None and renew["state"] == "running" or rec and rec.get("outcome") == "asked":
        return {**got, "state": "installing", "since": (renew or {}).get("at") or (rec or {}).get("at")}
    if rec and rec.get("outcome") == "failed":
        lost = LOST.match(str(rec.get("reason")))
        return {**got, "state": "failed", "at": rec.get("ended"), "reason": str(rec.get("reason")),
                "lost": lost["old"] if lost else None}
    got["paused"] = not host.is_old_kit(info)
    if plat == "coolify":
        return {**got, "state": "ready"}
    if renew is None:
        return {**got, "state": "cannot", "why": "unasked"}
    if _taken_back(renew):
        return {**got, "state": "cannot", "why": "taken_back"}
    return {**got, "state": "ready"}


def describe(info: Optional[Mapping[str, Any]], rec: Optional[Mapping[str, Any]], plat: str = "") -> str:
    """The state of the part on the server in the words of the plan's section 3. `info`: its kit-version answer (None: it did
    not answer), `rec`: this version's `kit_renew` entry."""
    want = host.HOST_KIT_VERSION
    if plat == "kubernetes":
        return f"{NO_CHECKOUT_TEXT}: there is no server part in Kubernetes."
    if info is None:
        return "The server doesn't answer."
    part = part_state(info, rec, plat)
    have, kind = part["installed"], part["state"]
    if kind == "newer":
        return (f"Newer than this AFClaude. New sessions are paused. Update AFClaude on the server: "
                f"cd {host.repo_dir()} && git pull && python3 tools/deploy.py")
    if kind == "current":
        return f"Up to date (version {want})."
    if kind == "installing":
        return f"Being installed since {_hm(part['since'])}."
    if kind == "failed" and part["lost"]:
        return (f"The update failed at {_hm(part['at'])} and the old version could not be put back: {part['reason']}. "
                f"To repair it: {repair_line(part['lost'])}")
    if kind == "failed":
        return (f"The update failed at {_hm(part['at'])}: {part['reason']}. Version {have} is still running. "
                f"To try again: {command_line()}")
    paused = "Too old for this AFClaude. New sessions are paused. " if part["paused"] else ""
    if plat == "coolify":
        return f"{paused}An update is ready: version {want}, installed is {have}. Run this on the server: {command_line()}"
    if kind == "cannot" and part["why"] == "unasked":
        return (f"{paused}Can't be installed from here: the installed part (version {have}) can't be asked to renew itself. "
                f"Run this on the server: {command_line()}")
    if kind == "cannot":
        return (f"{paused}Version {want} was taken back on the server, version {have} is running. To install it again: "
                f"{command_line()}")
    if paused:
        return paused + "It is installed when no session is working."
    return (f"An update is ready: version {want}, installed is {have}. AFClaude keeps running and installs it when no "
            "session is working.")


def note(conn: Any, info: Optional[Mapping[str, Any]], error: Optional[str] = None, now: Optional[datetime] = None) -> None:
    """Keep what the installed kit last answered (or why it did not) for the Server page. `last_at`: its last answer."""
    now = now or datetime.now(timezone.utc)
    old = actions.runner_state_get(conn).get(SEEN)
    got = None if info is None else {k: info[k] for k in ("kit_version", "files", "renew", "platform") if k in info}
    last = store.iso(now) if info is not None else old.get("last_at") if isinstance(old, dict) else None
    _put(conn, SEEN, {"at": store.iso(now), "info": got, "error": error[:600] if error else None, "last_at": last})


def memory_state(conn: Any, info: Optional[Mapping[str, Any]], plat: str, now: Optional[datetime] = None) -> tuple[str, str]:
    """(ok|warn, words) of the memory protection (plan section 3's second table, section 4). A guard that is gone is
    memory_watch's to pause and alert; this only says it."""
    import memory_watch
    now = now or datetime.now(timezone.utc)
    if plat == "kubernetes":
        return "warn", KUBERNETES_TEXT
    if info is None:
        return "warn", "Unknown: the server doesn't answer."
    note = " Not tested under Coolify." if plat == "coolify" else \
        " Not tested on Windows." if (host.platform_of(dict(info)) or {}).get("wsl") else ""
    if int(info["kit_version"]) < host.GUARD_KIT:
        return "warn", "Needs the update above." + note
    beat = memory_watch.read_beat()
    if memory_watch.is_live(beat, now):
        at = store.parse_iso(str(beat["at"]))
        assert at is not None
        total = (beat.get("limits") or {}).get("total_mb")
        may = f" Claude's commands may use {memory_watch.size(int(total))} together." if total else ""
        return "ok", f"On. Last sign {max(0, round((now - at).total_seconds()))} seconds ago.{may}{note}"
    if conn is None:
        return "warn", "Unknown: it gives no sign, and without the database nobody can say whether a session runs." + note
    if not memory_watch.session_runs(conn):
        return "ok", "Starts with the next session." + note
    reason = f"its last sign was at {_hm(beat.get('at'))}" if beat.get("at") else "it has given no sign"
    paused = " New sessions are paused." if failstop.paused().get("paused") else ""
    return "warn", f"Not running: {reason}.{paused}{note}"


# ---------------------------------------------------------------- a quiet moment

def db_busy(conn: Any, now: datetime) -> Optional[str]:
    """Why now is no quiet moment, as far as the database says (no bridge call); None: it says nothing against it."""
    import runner
    if actions.runner_drain(conn) is not None:
        return "a deploy is under way"
    if any(runner._held_by_drain(conn, r) for r in store.running_runs(conn)):
        return "AFClaude is starting or working on a session"
    if store.list_requests(conn, "open"):
        return "a run-now request waits"
    if store.open_sprint(conn) is not None:
        return "a sprint is open"
    cfg = schedule.load()
    last, nxt = schedule.latest_session_start(now, cfg), schedule.next_session_start(now, cfg)
    if (last is not None and now - last < NEAR) or (nxt is not None and nxt - now <= NEAR):
        return "a session window starts within 30 minutes or has just started"
    for tm in store.manager_sessions(conn):
        for name, job in runner.JOBS.items():
            if job.planned:
                act = runner.planned_act(conn, runner_state.act_name(name, str(tm["session"])))
                if act is not None and abs(act[1] - now) <= NEAR:
                    return "a planned start or step of a session is due within 30 minutes"
    for row in store.list_jobs(conn, "pending"):
        at = store.parse_iso(str(row["run_at"]))
        if at is None or at - now <= NEAR:
            return "a scheduled job is due within 30 minutes"
    return None


def not_idle(sid: str, now: datetime) -> Optional[str]:
    """Why the open session `sid` counts as working, None: idle. Idle: no run is going on and neither it nor a subagent wrote for
    RUN_IDLE, no turn or subagent is at work, nothing it waits for is open (a timer counts too), and the owner isn't typing in it.
    What can't be read counts as working. The guard's heartbeat tells no command's work (only memory and a count), so a
    command that is neither the turn's nor a background task of the run is not seen here."""
    import keepalive
    ka: Any = keepalive                            # untyped legacy
    try:
        st = ka.load_state()
        if ka.current_session(sid, st) != sid:
            return "it was just cleared"
        path = ka.transcript_path(sid)
        if not path:
            return "its transcript is missing"
        if ka.run_active(sid, now, st) is not None:
            return "a run is going on"
        wrote = ka.newest_write([path, *ka.chain_subagent_files(path, ka.session_chain(sid, st))])
        if wrote is None or now - wrote < ka.RUN_IDLE:
            return f"it worked in the last {ka.RUN_IDLE.seconds // 60} minutes"
        why = ka.compaction_busy_reason(path, now, sid=sid, st=st)
        if why:
            return str(why)
        if ka.run_waits(sid, path, st, now) or ka.chat_waits(sid, path, st, now):
            return "something it waits for is still open"
        why = ka.owner_typing(sid, now)
        return str(why) if why else None
    except Exception as e:  # noqa: BLE001 - the reason is the answer: it counts as working, nothing is asked
        return f"it can't be told whether it is idle ({type(e).__name__}: {e})"[:300]


def busy(conn: Any, now: datetime) -> Optional[str]:
    """db_busy, and whether a session of AFClaude works or waits for something. Raises when tmux doesn't say what is open."""
    why = db_busy(conn, now)
    if why:
        return why
    import keepalive
    run_active: Any = getattr(keepalive, "run_active")   # untyped legacy
    for tm in store.manager_sessions(conn):
        if run_active(str(tm["session"]), now) is not None:
            return f"a run of the project {tm['name']} is going on"
    idle = 0
    for row in store.driven_sessions(conn, include_ended=False):
        if row["tmux"] and driven.tmux_alive(str(row["tmux"])):
            why = not_idle(str(row["session_id"]), now)
            if why:
                return f"the session {row['tmux']} is not idle: {why}"
            idle += 1
    import memory_watch
    beat = memory_watch.read_beat()                # the guard sees the processes: also a session no row names
    if memory_watch.is_live(beat, now) and sum(not s.get("ended") for s in beat.get("sessions") or []) > idle:
        return "a session runs on the server that AFClaude has no record of"
    return None


# ---------------------------------------------------------------- the course

def state(conn: Any) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """(this code's version's `kit_renew` entry, the press nobody has answered yet)."""
    doc = actions.runner_state_get(conn)
    rec, press = doc.get(STATE), doc.get(PRESS)
    if not isinstance(rec, dict) or rec.get("version") != host.HOST_KIT_VERSION:
        rec = None
    if not isinstance(press, dict) or press.get("answer") is not None:
        press = None
    return rec, press


def _put(conn: Any, key: str, value: Mapping[str, Any]) -> None:
    actions.runner_state_put(conn, {key: dict(value)}, actor=ACTOR, via="runner")


def _answer(conn: Any, press: Optional[Mapping[str, Any]], words: str) -> str:
    if press is not None:
        _put(conn, PRESS, dict(press, answer=words))
    return words


def _entry(rec: Optional[Mapping[str, Any]], now: datetime, **new: Any) -> dict[str, Any]:
    base = {"version": host.HOST_KIT_VERSION, "fingerprint": host.kit_fingerprint(), "at": store.iso(now), "by": "runner",
            "outcome": "asked", "reason": None, "ended": None, "alerted": False}
    return {**base, **(rec or {}), **new}


def _failed(conn: Any, rec: Optional[Mapping[str, Any]], now: datetime, reason: str) -> str:
    """Record the failure, and alert it once per version. A way back that failed too pauses (plan section 5), whatever was
    alerted before: then nobody knows what runs."""
    reason = " ".join(reason.split())[:600]
    lost = LOST.match(reason)
    if lost:
        reason = f"{lost['why']}; and going back to kit {lost['old']} failed too" + (f": {lost['second']}" if lost["second"] else "")
    reason = reason.rstrip(".") or "no reason given"
    new = _entry(rec, now, outcome="failed", reason=reason, ended=store.iso(now))
    if lost:
        line = repair_line(lost["old"])
        failstop.fail(COMPONENT, f"the server part could not be updated nor put back. Line: {line} Reason: {reason}",
                      f"{reason}\nTo repair it, on the server: {line}", pause=True)
        new["alerted"] = True
    elif not new["alerted"]:
        words = f"{NO_CHECKOUT_TEXT}: {reason}" if "git " in reason else reason
        failstop.fail(COMPONENT, f"the server part could not be updated. Line: {command_line()} Reason: {words}",
                      f"{words}\nTo try again: the button, a deploy, or on the server: {command_line()}",
                      pause=False)
        new["alerted"] = True
    _put(conn, STATE, new)
    return f"the host part's renewal failed: {reason}"


def _done(conn: Any, rec: Optional[Mapping[str, Any]], now: datetime) -> str:
    _put(conn, STATE, _entry(rec, now, outcome="done", reason=None, ended=store.iso(now)))
    return f"the host part is version {host.HOST_KIT_VERSION}"


def _nothing_to_ask(conn: Any) -> bool:
    """The last host check saw this code's own version or a newer one (or never looked): no bridge call for it."""
    row = next((r for r in store.host_check_rows(conn) if r["name"] == "kit"), None)
    if row is None or row["status"] == "skip":
        return True
    seen = str(row["kit_version"] or "")
    return (row["status"] == "ok" and seen == host.HOST_KIT_VERSION) or (seen.isdigit() and host.kit_is_newer(seen))


def _just_started(conn: Any, now: datetime) -> bool:
    boot = actions.runner_state_get(conn).get("boot")
    at = store.parse_iso(str(boot.get("started_at"))) if isinstance(boot, dict) else None
    return at is not None and now - at < BOOT_QUIET


def step(conn: Any, now: Optional[datetime] = None) -> str:
    """One look (module doc). -> what happened, for the job's log line; "" for nothing."""
    now = now or datetime.now(timezone.utc)
    if not host.in_container():
        return ""
    rec, press = state(conn)
    pending = rec is not None and rec.get("outcome") == "asked"
    settled = rec is not None and rec.get("outcome") != "done"     # done, and yet an older kit: somebody went back to it
    if not pending and press is None:
        if settled or _nothing_to_ask(conn) or platform() or _just_started(conn, now) or db_busy(conn, now):
            return ""
    asked = store.parse_iso(str(rec["at"])) if rec is not None else None
    late = pending and (asked is None or now - asked >= ASK_WAIT)
    try:
        info = host.kit_info(timeout=15)
    except (host.HostKitError, subprocess.TimeoutExpired) as e:
        silent = f"the server doesn't answer: {_why(e)}"
        note(conn, None, _why(e), now)
        return _failed(conn, rec, now, silent) if late else _answer(conn, press, silent[:300])
    if info is None:
        if late:
            return _failed(conn, rec, now, "no server part is installed any more")
        return _answer(conn, press, "no server part is installed")
    note(conn, info, None, now)
    have = str(info["kit_version"])
    if have == host.HOST_KIT_VERSION or host.kit_is_newer(have):
        words = _answer(conn, press, describe(info, rec))
        ended = host.renewal_of(info) or {}
        if pending and ended.get("state") == "failed" and LOST.match(str(ended.get("reason"))):
            return _failed(conn, rec, now, str(ended["reason"]))       # the link stayed on the new version
        return _done(conn, rec, now) if pending and have == host.HOST_KIT_VERSION else words if press else ""
    renew = host.renewal_of(info)
    if renew is None:
        if late:
            return _failed(conn, rec, now, f"version {have} is running, and it can't say how the update ended")
        return _answer(conn, press, describe(info, rec))
    if renew["state"] == "running":
        return _answer(conn, press, "it is being installed already")
    ours = renew["state"] == "failed" and renew.get("version") == host.HOST_KIT_VERSION
    if renew["state"] == "unknown":
        why_unknown = f"the server part can't say how its last renewal stands: {renew.get('reason')}"
        return _failed(conn, rec, now, why_unknown) if late else _answer(conn, press, why_unknown)
    if pending:
        if ours:
            return _failed(conn, rec, now, str(renew.get("reason")))
        if late:
            return _failed(conn, rec, now, "the server did not report how the update ended")
        return _answer(conn, press, "it is being installed already")
    if press is None:
        if _taken_back(renew):
            return ""
        if ours and not settled:               # a deploy's or an earlier one: one alert, no ask
            return _failed(conn, rec, now, str(renew.get("reason")))
        if settled:
            return ""
    failed_at = store.parse_iso(str(renew.get("at"))) if renew["state"] == "failed" else None
    if failed_at is not None and now - failed_at < KIT_BACKOFF:        # the kit would refuse, and the real reason be lost
        return _answer(conn, press, f"the last try failed at {_hm(renew['at'])}, the server takes the next one "
                                    f"{KIT_BACKOFF.seconds // 60} minutes later")
    plat = platform()
    if plat:
        return _answer(conn, press, describe(info, rec, plat))
    why = busy(conn, now)
    if why:
        by_session = press is not None and str(press.get("actor")).startswith("task-manager:")
        _answer(conn, press, f"not now: {why}" + (DEPLOY_TEXT if by_session else ""))
        return f"the host part's renewal waits: {why}"
    return _ask(conn, now, press)


def _ask(conn: Any, now: datetime, press: Optional[Mapping[str, Any]]) -> str:
    """Claim (one of two asks at once wins, and nothing began since `busy` looked), then `kit-renew`. Only a refusal is a failure
    at once: after a call that broke off the renewal may still begin, and `kit-version` tells."""
    by = str(press["actor"]) if press else "runner"
    try:
        rec = actions.perform(conn, "host.renew_claim", {"by": by}, actor=ACTOR, via="runner")
    except store.InvalidTransition as e:
        return _answer(conn, press, str(e))
    _answer(conn, press, "asked")
    try:
        host.request_kit_renew(timeout=15)
    except (host.HostKitError, subprocess.TimeoutExpired) as e:
        missing = f"the host part was asked to renew itself, the answer is missing: {_why(e)}"[:300]
        if isinstance(e, subprocess.TimeoutExpired) or "(rc 255)" in str(e):
            return missing
        try:
            info = host.kit_info(timeout=15)
        except (host.HostKitError, subprocess.TimeoutExpired):
            return missing
        renew = host.renewal_of(info) if info else None
        if info and str(info["kit_version"]) != host.HOST_KIT_VERSION and (renew or {}).get("state") != "running":
            return _failed(conn, rec, now, _why(e))
    return f"asked the host part to renew itself to version {host.HOST_KIT_VERSION}"


def watch(conn: Any, now: Optional[datetime] = None) -> str:
    """step() for the runner's job: whatever it raises is alerted without a pause (a renewal never holds a start), the same
    once in BROKEN_AGAIN."""
    now = now or datetime.now(timezone.utc)
    try:
        return step(conn, now)
    except Exception as e:  # noqa: BLE001 - alerted here; nothing was or will be asked without a sure answer
        told = actions.runner_state_get(conn).get(BROKEN)
        at = store.parse_iso(str(told)) if told else None
        words = f"{type(e).__name__}: {e}"[:600]
        if at is None or now - at >= BROKEN_AGAIN:
            failstop.fail(COMPONENT, "the look at the server part's update failed", words, pause=False)
            actions.runner_state_put(conn, {BROKEN: store.iso(now)}, actor=ACTOR, via="runner")
        return f"the host part's renewal was not looked at: {words}"


# ---------------------------------------------------------------- the press

def press_refusal(conn: Any, now: datetime) -> Optional[str]:
    """Why the button is refused at once, from the database alone (the action host.renew; the web container has no bridge)."""
    if platform() == "kubernetes":
        return KUBERNETES_TEXT
    if platform() == "coolify":
        return f"Under Coolify run this on the server: {command_line()}"
    rec, _ = state(conn)
    asked = store.parse_iso(str(rec["at"])) if rec and rec.get("outcome") == "asked" else None
    if asked is not None and now - asked < ASK_WAIT:
        return f"it is being installed since {_hm(rec and rec['at'])}"
    row = next((r for r in store.host_check_rows(conn) if r["name"] == "kit"), None)
    seen = str((row or {}).get("kit_version") or "")
    if row is not None and row["status"] == "ok" and seen == host.HOST_KIT_VERSION:
        return f"it is up to date (version {seen})"
    if seen.isdigit() and host.kit_is_newer(seen):
        return "the server part is newer than this AFClaude: update AFClaude on the server"
    if seen.isdigit() and int(seen) < RENEW_KIT:
        return f"the installed part (version {seen}) can't be asked: run this on the server: {command_line()}"
    why = db_busy(conn, now)
    return f"not now: {why}" if why else None


def main(conn: Any, press: Any, sleep: Callable[[float], object] = time.sleep) -> int:
    """`tasks.py host renew` / `afclaude host renew`. `press`: () -> runs the action host.renew as the caller. With a bridge
    it asks at once, else (the `afclaude` command: the mcp container) the runner does within a minute, and its answer is waited for."""
    now = datetime.now(timezone.utc)
    bridge = host.in_container() and os.environ.get("AFCLAUDE_SERVICE") not in ("mcp", "web")
    why = busy(conn, now) if bridge or not host.in_container() else db_busy(conn, now)
    if why:
        print(f"not now: {why}" + (DEPLOY_TEXT if os.environ.get(identity.SESSION_VAR) else ""), file=sys.stderr)
        return 1
    press()
    if bridge:
        print(step(conn, now) or json.dumps(state(conn)[0]))
        return 0
    for _ in range(ANSWER_WAIT // 3):
        sleep(3)
        said = (actions.runner_state_get(conn).get(PRESS) or {}).get("answer")
        if said is not None:
            print(said, file=sys.stdout if said == "asked" else sys.stderr)
            return 0 if said == "asked" else 1
    print("noted, but the runner has not taken it yet: does it run?", file=sys.stderr)
    return 1
