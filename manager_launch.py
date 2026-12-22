#!/usr/bin/env python3
"""The model and effort a project's task-manager session runs on (D-260).

    "Option per project to set nanager model" (D-260)

A project has two optional settings, projects.manager_model and projects.manager_effort (NULL =
the code default below, which is what every task-manager ran on before D-260). The owner sets
them with the audited action project.manager_launch (owner-only, like every setting: `tasks.py
project launch P --model M --effort E`, the MCP tool afclaude_project action=launch). They apply
whenever the keep-alive starts or resumes that project's task-manager session (keepalive.fire ->
ka_resume.sh --model/--effort: the session window starts, the last stretch, a fill-up, the
dispatcher, an inbox delivery that has to resume it); a session that is already running keeps
its model until its next start/resume (ka_resume.sh only types into a live tmux session).

The model names a class (opus, sonnet); what runs is always the newest version of it AFClaude knows to work
(models.py; D-408, D-410): a stored older version is lifted at the launch, the stored value stays as typed.

Values are checked when they are written (a ValueError says why) and again when a start reads
them (for_session): a stored value that is not known, or two projects managed by the same
session that ask for different launches, raise LaunchError, and the start is aborted with an
alert (D-235: no silent fallback to the default).
"""
from __future__ import annotations

import sqlite3
from typing import Any

import compact_timing
import models

# The task-manager launch when nothing is set (D-043): the newest Opus (default_model), high effort.
DEFAULT_FAMILY = "opus"
DEFAULT_EFFORT = "high"

# `claude --effort` levels (docker/host_exec.py allows the same for ka_resume.sh).
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Full model ids only, and only those compact_timing has a price for (its own or a preset): its compaction
# break-even fits the session's model and fails on an unknown one. Haiku is left out: ka_resume.sh runs a Haiku session in
# permission mode dontAsk (auto falls back to manual prompts there), where a task-manager can't
# work unattended. FAMILIES: the classes a task-manager can run on; EXAMPLES: ids for help texts and errors.
FAMILIES = tuple(f for f in models.FAMILIES if f != "haiku")
EXAMPLES = tuple(models.SEED[f] for f in FAMILIES)
# What project.manager_launch accepts to clear a value back to the default.
RESET = ("", "default")


class LaunchError(ValueError):
    """A stored launch setting a start can't use (unknown value, conflicting projects)."""


def default_model(conn: sqlite3.Connection) -> str:
    """The model of a task-manager whose project sets none: the newest Opus (D-043, D-408). Raises when the
    DB can't be read (models.newest, D-235)."""
    return models.newest(conn, DEFAULT_FAMILY)


def check_model(conn: sqlite3.Connection, v: Any) -> str:
    """A full model id of FAMILIES, with a price and not above the newest version known to work, else ValueError."""
    s = v.strip() if isinstance(v, str) else ""
    got = models.parse(s)
    tops = {f: models.newest(conn, f) for f in FAMILIES}
    top = models.parse(tops[got[0]]) if got and got[0] in tops else None
    if got is None or top is None or got[1] > top[1] or compact_timing.price_base(s) is None:
        raise ValueError(f"model must be a full model id up to {' or '.join(tops.values())} (the newest version "
                         f"of the class is what runs), got {v!r}")
    return s


def check_effort(v: Any) -> str:
    """An effort level (EFFORTS, case-insensitive), else ValueError."""
    s = v.strip().lower() if isinstance(v, str) else None
    if s is None or s not in EFFORTS:
        raise ValueError(f"effort must be one of {'|'.join(EFFORTS)}, got {v!r}")
    return s


def for_session(conn: sqlite3.Connection, session_id: str) -> dict[str, str]:
    """The launch overrides for session_id: {"model": .., "effort": ..} with only the keys a project
    it manages sets, the model lifted to the newest of its class ({} = not a task-manager, or nothing set: the caller's defaults). Raises
    LaunchError on a stored value that fails its check, or when the projects it manages ask for
    different launches (an unset value counts as the default there)."""
    rows = conn.execute("SELECT name, manager_model, manager_effort FROM projects WHERE manager_session=? "
                        "ORDER BY id", (session_id,)).fetchall()
    picks: dict[tuple[str | None, str | None], list[str]] = {}
    for name, model, effort in (tuple(r) for r in rows):
        try:
            pick = (models.lift(conn, check_model(conn, model)) if model is not None else None,
                    check_effort(effort) if effort is not None else None)
        except ValueError as e:
            raise LaunchError(f"project {name!r}: stored task-manager launch is invalid: {e}") from None
        picks.setdefault(pick, []).append(name)
    if len(picks) > 1:
        raise LaunchError(f"session {session_id[:8]} manages projects with different task-manager launches: "
                          + "; ".join(f"{', '.join(names)}: model {m or 'default'}, effort {e or 'default'}"
                                      for (m, e), names in picks.items()))
    if not picks:
        return {}
    model, effort = next(iter(picks))
    return {k: v for k, v in (("model", model), ("effort", effort)) if v is not None}


def view(conn: sqlite3.Connection, p: Any) -> dict[str, Any]:
    """A project row's launch for display: {model, effort, source: {model, effort}: project|default}; the model
    is the one that runs (the newest of the set one's class)."""
    stored = p["manager_model"]
    return {"model": models.lift(conn, stored) if stored else default_model(conn), "effort": p["manager_effort"] or DEFAULT_EFFORT,
            "source": {"model": "project" if stored else "default",
                       "effort": "project" if p["manager_effort"] else "default"}}
