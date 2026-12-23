#!/usr/bin/env python3
"""setupstate.py: where an install's setup stands (phase 5d X3, docs/phase5d_plan.md §3.3; D-187, D-180, D-235).

Pure rules, no host call: the steps in their order, the record `meta.setup_state` keeps of them, and the check the
launch path makes (actions.launch_plan): no AFClaude session starts while the setup is unfinished (one exception: the
test session of a restore's validation, `gate`). The record is
written only by the action `install.setup_step`, which refuses a step whose predecessors are not done (no skipping
ahead), so the CLI (`afclaude setup`, setup_steps.py) and the dashboard wizard (6a) share one order and one state.

The record: {"version": 1, "install_id", "install_epoch", "mode": "new" | "restore" | null, "steps": {name: {"at",
"detail"}}, "finished_at"}. A record whose install_id or install_epoch is not the database's is another
install's (a restore bumps the epoch): it counts as no record, the setup starts again.

An install that predates the setup (the legacy working root, working_root_origin = legacy, written by the deploy
step of X1) has no record and needs none: it runs unchanged until its move (5e).
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Optional

META_KEY = "setup_state"
VERSION = 1
# The order of the setup. The first two are the host-side part (5c B7: the data folder and new-or-restore); the
# rest runs against the database, in the container (the bridge to the host kit is there).
STEPS = ("data_dir", "install_mode", "host_checks", "working_root", "config_mode", "claude_plan", "provision", "login",
         "trust", "machine", "time_zone", "finish")
# each step in the owner's words (the refusal to resume a restored install names the next one)
STEP_WORDS = {"data_dir": "choosing the data folder", "install_mode": "choosing new install or restore",
              "host_checks": "checking the host", "working_root": "choosing the working folder",
              "config_mode": "choosing which Claude folder the sessions use", "claude_plan": "naming the Claude plan",
              "provision": "setting up AFClaude's Claude folder", "login": "signing in to Claude",
              "trust": "accepting the sessions' permissions", "machine": "registering this server as a machine",
              "time_zone": "the time zone", "finish": "the last step, which closes the setup"}
MODES = ("new", "restore")
KEYS = ("version", "install_id", "install_epoch", "mode", "steps", "finished_at")
STEP_KEYS = ("at", "detail")


class SetupStateError(ValueError):
    """The saved record is not one this code wrote (D-235: never read as 'no record')."""


def empty(install_id: Optional[str], epoch: int) -> dict[str, Any]:
    return {"version": VERSION, "install_id": install_id, "install_epoch": epoch, "mode": None, "steps": {},
            "finished_at": None}


def parse(raw: Optional[str], install_id: Optional[str], epoch: int) -> dict[str, Any]:
    """The record of `raw` (meta.setup_state) as it stands for this database: an empty one when there is none or it
    belongs to another install or epoch; SetupStateError when it is damaged."""
    if raw is None:
        return empty(install_id, epoch)
    try:
        rec = json.loads(raw)
    except ValueError:
        rec = None
    if not isinstance(rec, dict) or set(rec) != set(KEYS) or rec["version"] != VERSION:
        raise SetupStateError(f"meta.{META_KEY} is not a setup record (version {VERSION})")
    steps = rec["steps"]
    if not isinstance(steps, dict) or not set(steps) <= set(STEPS) or rec["mode"] not in (None, *MODES) \
            or not all(isinstance(v, dict) and set(v) == set(STEP_KEYS) for v in steps.values()):
        raise SetupStateError(f"meta.{META_KEY} has steps or a mode this setup does not know")
    done = [s for s in STEPS if s in steps]
    if done != list(STEPS[:len(done)]):
        raise SetupStateError(f"meta.{META_KEY} records steps out of order: {done}")
    if rec["install_id"] != install_id or rec["install_epoch"] != epoch:
        return empty(install_id, epoch)
    return dict(rec)


def next_step(rec: Mapping[str, Any]) -> Optional[str]:
    """The first step not done; None when all are."""
    for s in STEPS:
        if s not in rec["steps"]:
            return s
    return None


def finished(rec: Mapping[str, Any]) -> bool:
    return next_step(rec) is None and rec["finished_at"] is not None


def pending(raw: Optional[str], install_id: Optional[str], epoch: int, origin: Optional[str],
            restored: bool) -> Optional[str]:
    """The next step of a NEW install's setup that was never finished (the runner's jobs that need a set-up install
    wait meanwhile), or None. Not pending: the legacy root, a finished setup, and a restored or moved install
    (`restored`), whatever its setup still lacks: it has its projects and starts paused, and its quickview and message
    box must work for the owner to resume it. The launch check (`gate`) still refuses its sessions until the setup is
    finished (all but the validation's one test session). SetupStateError when the record is damaged."""
    if origin == "legacy":
        return None
    rec = parse(raw, install_id, epoch)
    return None if restored or finished(rec) else next_step(rec)


def add_step(rec: Mapping[str, Any], step: str, detail: Mapping[str, Any], at: str) -> dict[str, Any]:
    """`rec` with `step` recorded as done at `at`: refused when the step is unknown, already done or has a step before
    it not done (no skipping ahead); `install_mode` carries the mode; `finish` sets finished_at."""
    if step not in STEPS:
        raise ValueError(f"unknown setup step {step!r} (steps: {', '.join(STEPS)})")
    want = next_step(rec)
    if step in rec["steps"]:
        raise ValueError(f"setup step {step} is already done")
    if step != want:
        raise ValueError(f"setup step {step} can't be done before {want}: the steps go in order ({', '.join(STEPS)})")
    out: dict[str, Any] = json.loads(json.dumps(rec))
    out["steps"][step] = {"at": at, "detail": dict(detail)}
    if step == "install_mode":
        mode = detail.get("mode")
        if mode not in MODES:
            raise ValueError(f"install_mode needs a detail mode of {' or '.join(MODES)}, got {mode!r}")
        out["mode"] = mode
    if step == "finish":
        out["finished_at"] = at
    return out


def gate(rec: Mapping[str, Any], origin: Optional[str], *, for_validation: bool = False) -> Optional[str]:
    """Why no session may start now (D-187: no session before the setup is done), or None. `origin`:
    working_root_origin; the legacy root (an install that predates the setup) is let through. `for_validation`:
    the launch is the test session of the post-restore validation (part B item 7), which runs before the owner's part
    of the setup: let through for a restore whose steps up to `provision` are done (parse keeps the steps in order)."""
    if origin == "legacy":
        return None
    if finished(rec):
        return None
    if for_validation and rec["mode"] == "restore" and "provision" in rec["steps"]:
        return None
    nxt = next_step(rec)
    return (f"the setup is not finished (next step: {nxt}): run `afclaude setup`, in the container, to continue it; "
            "no AFClaude session starts before it is done (D-187)")
