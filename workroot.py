#!/usr/bin/env python3
"""workroot.py: the working root and the Claude config dir of a launch (phase 5d X1, docs/phase5d_plan.md
§3.1, D-165, D-173, D-180, D-187, D-051, D-235).

Pure rules, no DB and no host call, so the settings checks (actions.SETTINGS), the launch path (keepalive.fire,
hostcheck's end-to-end session) and the tests share one copy:

  check_root()   the refusals of the `working_root` setting (absolute, normalised, not `/`, not a home dir, not
                 the data dir or inside it, not inside another configured root); what the container can know
                 without a host call. The setup (X3) repeats them on the host with the kit (exists, writable).
  launch_plan()  where one launch runs: the working root (None = unset: no session starts, WorkingRootUnset),
                 the Claude config dir (`separate`: <root>/.claude-afclaude; `shared`, and the owner's own
                 stalled sessions: the default dir, no CLAUDE_CONFIG_DIR) and the one trust root. A resumed
                 session keeps the config dir its row names.
  legacy_root()  the deploy step that records this install's current launch root as the working root with the
                 marker `working_root_origin = legacy` (actions install.legacy_root): D-187's "no default" is met
                 by writing today's root down explicitly; it is accepted only with that marker.

`python3 workroot.py legacy-root [--root DIR] [--db PATH]` runs the deploy step (the task-manager, after the merge).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

MODE_SEPARATE, MODE_SHARED = "separate", "shared"
MODES = (MODE_SEPARATE, MODE_SHARED)
ORIGIN_SETUP, ORIGIN_RESTORE, ORIGIN_LEGACY = "setup", "restore", "legacy"
ORIGINS = (ORIGIN_SETUP, ORIGIN_RESTORE, ORIGIN_LEGACY)
DEFAULT_DIR = "default"                  # driven_sessions.config_dir of a launch in ~/.claude (the kit's id for it)
CONFIG_SUBDIR = ".claude-afclaude"       # AFClaude's own config dir, <working root>/.claude-afclaude (plan §0)
STALL_KIND = "stall"                     # the owner's approved stalled sessions: F2, resumed in the default dir
# Separate mode needs the host kit to pass --config-dir (kit version 9) and X0's
# findings on where Claude keeps .claude.json under CLAUDE_CONFIG_DIR (it is in the dir; X2 flipped this on). A kit that
# cannot pass --config-dir (kit 8) denies the call (host_exec.py's argument check) and keepalive.fire's alert applies; the
# `separate` setting stays refused while the working root is the legacy one, so no live launch is affected until 5e.
SEPARATE_ENABLED = True
HOME_PATTERNS = (re.compile(r"^/home/[^/]+$"), re.compile(r"^/Users/[^/]+$"), re.compile(r"^/root$"))
BAD_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class WorkingRootError(RuntimeError):
    """A launch cannot be placed (D-235): the caller alerts and aborts; nothing was started."""


class WorkingRootUnset(WorkingRootError):
    """No working root is chosen: a new install starts no session until the setup chose one (D-187)."""


class SetupUnfinished(WorkingRootError):
    """The setup of a new or restored install is not finished (setupstate.gate): no session starts before it is done."""


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def check_root(value: Any, *, home_dirs: Sequence[str] = (), data_dirs: Sequence[str] = (),
               other_roots: Sequence[str] = ()) -> str:
    """The `working_root` value: an absolute, normalised path that is not `/`, a home dir, the data dir or inside
    it, or inside another configured root. A `~` is refused (Claude Code does not expand it for the credentials
    file, plan §0). -> the value; a ValueError says why."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"must be an absolute path, got {value!r}")
    if BAD_CHARS.search(value):
        raise ValueError("must not contain control characters")
    if not value.startswith("/"):
        raise ValueError(f"must be an absolute path (a `~` is not expanded), got {value!r}")
    if os.path.normpath(value) != value:
        raise ValueError(f"must be normalised (no `..`, `.`, `//` or trailing `/`): {os.path.normpath(value)!r}, "
                         f"got {value!r}")
    if value == "/":
        raise ValueError("must not be `/`")
    if value in home_dirs or any(p.match(value) for p in HOME_PATTERNS):
        raise ValueError("must not be a home directory: pick a dedicated folder")
    for d in data_dirs:
        if _under(value, d):
            raise ValueError(f"must not be the data directory {d!r} or inside it (the container writes there)")
    for r in other_roots:
        if _under(value, r):
            raise ValueError(f"must not be inside another configured root ({r!r}): its transcripts would not "
                             "be separable")
    return value


def check_ancestors(root: str, conf: Mapping[str, Any]) -> None:
    """What check_root can't know in the container, from the installed host.json (`conf`): the root is not an ancestor of the
    data folder or another root (X1 review, note 8: `/home` or `/mnt` would hold them), nor one of them or inside one (a root
    inside the data folder is the container's to write). AFClaude's checkout (`repo`) may lie inside the root, like every other
    project (D-396); the root is not the checkout itself nor inside it. The setup, the restore and the host check share it. A
    ValueError says why."""
    others = [p for p in [conf.get("data"), *(conf.get("data_dirs") or []),
                          *(r for r in (conf.get("roots") or []) if r != root)]
              if isinstance(p, str) and p]       # the root itself may be listed already (the installer ran before)
    for p in others:
        if _under(p, root):
            raise ValueError(f"must not be, or hold, {p!r} (the data folder or another root of the host kit): its sessions and "
                             "files would not be separable")
        if _under(root, p):
            raise ValueError(f"must not be inside {p!r} (the data folder or another root of the host kit)")
    repo = conf.get("repo")
    if isinstance(repo, str) and repo and _under(root, repo):
        raise ValueError(f"must not be, or be inside, AFClaude's checkout {repo!r} (the checkout may lie inside the working folder, "
                         "not the other way round)")


@dataclass(frozen=True)
class LaunchPlan:
    root: str                        # the working root = the trust root
    config_dir: str                  # what driven_sessions.config_dir stores: an absolute path, or DEFAULT_DIR
    cwd: str

    @property
    def config_arg(self) -> Optional[str]:
        """ka_resume.sh --config-dir's value; None = the default dir (no CLAUDE_CONFIG_DIR is set)."""
        return None if self.config_dir == DEFAULT_DIR else self.config_dir


def afclaude_config_dir(root: str) -> str:
    return os.path.join(root, CONFIG_SUBDIR)


def launch_plan(values: Mapping[str, Any], kind: Optional[str], cwd: Optional[str], *,
                row_config_dir: Optional[str] = None,
                bridge_readers: bool = True) -> LaunchPlan:
    """Where a launch runs. `values`: the settings working_root, working_root_origin, claude_config_mode and
    owner_session_continuation (effective values); `kind`: the session's driven_sessions kind (None: unknown);
    `cwd`: the launch directory (an absolute host path; None = the working root itself); `row_config_dir`: what the session's row already
    names (a resumed session keeps its dir). Raises WorkingRootUnset while no root is chosen and
    WorkingRootError for everything else that does not add up (D-235): a root without its origin, the legacy
    marker with a separate config dir, a cwd outside the root (the owner's stalled sessions excepted), a
    config dir that is not an absolute path, a separate dir with the readers on the mounts."""
    root = values.get("working_root")
    if root is None:
        raise WorkingRootUnset("no working root is set (D-187): a new install starts no session until the setup "
                               "chose one")
    origin = values.get("working_root_origin")
    if origin not in ORIGINS:
        raise WorkingRootError(f"working_root {root!r} has no origin ({origin!r}): it was not set by the setup, a "
                               "restore or the legacy-root step, so it is not trusted")
    mode = values.get("claude_config_mode")
    if mode not in MODES:
        raise WorkingRootError(f"claude_config_mode must be one of {'|'.join(MODES)}, got {mode!r}")
    if origin == ORIGIN_LEGACY and mode != MODE_SHARED:
        raise WorkingRootError("the legacy working root goes with claude_config_mode = shared only (it is the "
                               "root of this install's shared Claude dir until the move)")
    cwd = root if cwd is None else cwd
    if not os.path.isabs(cwd) or os.path.normpath(cwd) != cwd:
        raise WorkingRootError(f"the launch cwd must be an absolute, normalised path, got {cwd!r}")
    owner = kind == STALL_KIND
    if owner and not values.get("owner_session_continuation", True) and mode == MODE_SEPARATE:
        raise WorkingRootError("an owner's stalled session is not resumed: owner_session_continuation is off")
    if not owner and not _under(cwd, root):
        raise WorkingRootError(f"the launch cwd {cwd!r} is outside the working root {root!r}")
    if row_config_dir is not None:
        config_dir = row_config_dir
    elif mode == MODE_SHARED or owner:
        config_dir = DEFAULT_DIR
    else:
        config_dir = afclaude_config_dir(root)
    if config_dir != DEFAULT_DIR:
        if not SEPARATE_ENABLED:
            raise WorkingRootError(f"a separate Claude config dir ({config_dir!r}) is not usable yet: the host kit "
                                   "cannot pass --config-dir before phase 5d X2 (claude_config_mode = shared)")
        if not os.path.isabs(config_dir) or os.path.normpath(config_dir) != config_dir:
            raise WorkingRootError(f"the config dir must be an absolute, normalised path (CLAUDE_CONFIG_DIR is "
                                   f"not ~-expanded), got {config_dir!r}")
        if not bridge_readers:
            raise WorkingRootError(f"the config dir {config_dir!r} is not the default one: its transcripts are "
                                   "readable only with AFCLAUDE_READERS=bridge (the mounts show ~/.claude only)")
    return LaunchPlan(root, config_dir, cwd)


def legacy_default_root() -> str:
    """Today's launch root: what the kit's host.json root names (afclaude_config.trust_root(): the local file's, else the
    working_root setting; a ConfigError when neither is there: `legacy-root` then needs --root)."""
    import afclaude_config
    return afclaude_config.trust_root()


def legacy_root(root: Optional[str] = None, db: Optional[str] = None, actor: Optional[str] = None,
                via: str = "cli") -> dict[str, Any]:
    """install.legacy_root on the database at `db` (default store.DB_PATH) for `root` (default: today's launch
    root, legacy_default_root())."""
    import actions
    import identity
    import store
    conn = store.connect(db)
    try:
        actor = actor or identity.cli_actor(db)
        out: dict[str, Any] = actions.perform(conn, "install.legacy_root",
                                              {"root": root or legacy_default_root()}, actor=actor, via=via)
        return out
    finally:
        conn.close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("legacy-root", help="record this install's current launch root as the working root "
                       "(working_root_origin = legacy, claude_config_mode = shared); the deploy step of 5d X1")
    p.add_argument("--root", help="the root (default: today's launch root, afclaude_config.trust_root())")
    p.add_argument("--db", help="the database (default: the install's)")
    a = ap.parse_args(argv)
    import json
    try:
        out = legacy_root(a.root, a.db)
    except Exception as e:   # noqa: BLE001 - the command line reports the reason and exits non-zero (D-235)
        print(f"legacy-root failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
