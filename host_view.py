#!/usr/bin/env python3
"""The Server page's "Part on the server" and memory protection as stored state tells them (host part plan §3, §4; D-692,
D-729; mypy --strict). Reading only: what the runner kept (host_renew's `kit_seen` and `kit_renew`, the memory watch's last
look) and the guard's heartbeat file; the server is never called, so the web container can use it. Old or unreadable is
"unknown" or "silent", never an old state as if new (D-235)."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import actions
import host
import host_renew
import memory_watch
import store

CHECKS_OLD = timedelta(hours=3)         # the host check runs hourly
PRESS_SAID = timedelta(hours=1)         # how long the runner's answer to a press stays on the page
REASON_MAX = 300
# a reason is the server's or the bridge's own words: no address, path, account, host name or fingerprint leaves
SECRETS = re.compile(
    r"SHA256:\S+|\S+@\S+|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?|\b(?:[0-9a-fA-F]{1,4}:){2,}:?[0-9a-fA-F:]*[0-9a-fA-F]"
    r"|(?<![\w])(?:~|\.{1,2})?/[^\s'\",;:()]+|(?<=host )[^\s:,]+|\b[0-9a-f]{12,}\b"
    r"|\b(?:[A-Za-z0-9-]+\.){2,}[A-Za-z]{2,}\b")


def older(text: str | None, than: timedelta, now: datetime) -> bool:
    at = store.parse_iso(text)
    return at is None or now - at > than


def plain(text: str, keep: str = "") -> str:
    """`text` without anything of a host (SECRETS); `keep` (the line to type) stays as it is."""
    parts = text.split(keep) if keep else [text]
    return keep.join(SECRETS.sub("…", part) for part in parts)[:REASON_MAX + len(keep)]


def _number(text: object) -> int | None:
    return int(text) if isinstance(text, str) and text.isdigit() else None


def _part(seen: Mapping[str, Any] | None, rec: Mapping[str, Any] | None, plat: str, now: datetime) -> dict[str, Any]:
    """host_renew.part_state as the page shows it; old or unreadable is `unknown` or `silent`, never an old state."""
    info = seen.get("info") if seen else None
    want = _number(host.HOST_KIT_VERSION)
    if plat == "kubernetes":
        have = _number(info.get("kit_version")) if info else None
        if have is not None and want is not None and have < want and seen and not older(seen.get("at"), CHECKS_OLD, now):
            return dict(state="available", version=want, installed=have, environment="kubernetes")
        return dict(state="unmanaged")
    if seen is None:
        return dict(state="unknown")
    if info is None:
        if not seen.get("error"):
            return dict(state="unknown", at=seen.get("at"))
        if older(seen.get("at"), CHECKS_OLD, now):
            return dict(state="unknown", at=seen.get("last_at"))
        return dict(state="silent", at=seen.get("last_at"), reason=plain(str(seen["error"])))
    asked = rec is not None and rec.get("outcome") == "asked" and not older(rec.get("at"), CHECKS_OLD, now)
    if older(seen.get("at"), CHECKS_OLD, now) and not asked:
        return dict(state="unknown", at=seen.get("at"))
    got = host_renew.part_state(info, rec, plat)
    line, state = host_renew.command_line(), got["state"]
    base: dict[str, Any] = {"version": want, "installed": _number(got["installed"])}
    coolify = plat == "coolify"
    if state == "newer":
        return dict(state="newer", command=f"cd {host.repo_dir()} && git pull && python3 tools/deploy.py", **base)
    if state == "current":
        return dict(state="broken" if seen.get("error") else "current", **base)
    if state == "installing":
        return dict(state="installing", at=got["since"], **base)
    if state == "failed":
        if got["lost"]:
            return dict(state="failed", at=got["at"], reason=plain(got["reason"]),
                           command=host_renew.repair_line(got["lost"]), **base)
        if "git " in got["reason"]:         # no checkout to renew from (host_renew._failed's own test)
            return dict(state="available", environment="coolify" if coolify else "other", command=line, **base)
        return dict(state="failed", at=got["at"], reason=plain(got["reason"]), press=not coolify,
                       command=line if coolify else None, **base)
    if got.get("paused"):
        press = state == "ready" and not coolify
        return dict(state="old", press=press, command=None if press else line, **base)
    if state == "cannot":
        why = ("The installed part can't be asked to renew itself" if got["why"] == "unasked"
               else "This version was taken back on the server")
        return dict(state="cannot", reason=why, command=line, **base)
    if coolify:
        return dict(state="available", environment="coolify", command=line, **base)
    return dict(state="ready", press=True, **base)


def _guard(conn: sqlite3.Connection, seen: Mapping[str, Any] | None, plat: str, beating: bool,
           now: datetime) -> dict[str, Any]:
    """The guard's heartbeat when it is fresh, else what the runner's last look found. `beating`: the runner reports."""
    if plat == "kubernetes":
        return dict(state="unmanaged")
    info = seen.get("info") if seen else None
    have = _number(info.get("kit_version")) if info else None
    if have is not None and have < host.GUARD_KIT:
        return dict(state="needsUpdate")
    beat = memory_watch.read_beat()
    if memory_watch.is_live(beat, now):
        limits = beat.get("limits")
        total = limits.get("total_mb") if isinstance(limits, dict) else None
        return dict(state="on", last_at=str(beat["at"]), limit_mb=total if isinstance(total, int) else None)
    watch = actions.state_unflatten("memory_watch", store.state_rows(conn, "memory_watch"))
    found = watch.get("guard")
    if found == "down":
        trouble = watch.get("trouble")
        why = str(trouble.get("why")) if isinstance(trouble, dict) else "It gives no sign"
        return dict(state="down", reason=plain(why))
    return dict(state="idle" if found == "idle" and beating else "unknown")


def read(conn: sqlite3.Connection, beat: str | None, now: datetime) -> dict[str, Any]:
    """The section "Part on the server" as stored state tells it; `beat`: the runner's heartbeat."""
    doc = actions.runner_state_get(conn)
    seen = doc.get(host_renew.SEEN)
    seen = seen if isinstance(seen, dict) else None
    rec, _ = host_renew.state(conn)
    plat = host_renew.platform()
    part = _part(seen, rec, plat, now)
    press = doc.get(host_renew.PRESS)
    asked, said = False, None
    if isinstance(press, dict) and not older(press.get("at"), PRESS_SAID, now) and part["state"] in ("ready", "failed", "old"):
        answer = press.get("answer")
        if answer is None:
            asked = True
        elif answer != "asked":
            said = plain(str(answer), host_renew.command_line())
    return {"platform": plat if plat in ("kubernetes", "coolify") else "docker", "part": part,
            "guard": _guard(conn, seen, plat, not older(beat, memory_watch.STALE, now), now), "asked": asked, "said": said}
