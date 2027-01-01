#!/usr/bin/env python3
"""runner_jobs.py: the resident runner's child side (phase 3a, docs/phase3a_plan.md §3.1, §3.2).

    python3 runner_jobs.py <job> [--key K]
    python3 runner_jobs.py at --key <scheduled job id>     an at-job (phase 3a S4, at_job)
    python3 runner_jobs.py request --key <request id>      a run-now request (phase 3b S5, run_now.run)

runner.py starts one of these per run, in its own process group, with a timeout. It first raises its
oom_score_adj (D-659: a container out of memory ends the job, not the runner). It runs the
job's existing code the way its cron line does: the same script with the same arguments (runpy,
so the script's own `__main__` error handling runs too) in the repo directory, its stdout appended
to the same log file, and the same `flock -n` lock where the cron line has one. On its ORIGINAL
stdout (the runner's pipe) it prints one JSON result line: {"status": "ok"|"skipped", "next_due":
ISO|null, "note": text}.
Its stderr stays the runner's pipe: the runner appends it to the job's log file (cron's 2>&1) and
keeps the tail of a failed run in runner_runs.error.

Exit codes (runner.py records the run by them):
  0      ok, or skipped (another copy holds the job's lock: what cron's flock -n does)
  3      failed, and the handler already reported it: failstop.fail ran inside (an alert, and a
         pause unless the handler said otherwise). The runner records the failure and does NOT
         report it a second time
  other  failed without a report (a crash, a non-zero exit, an unknown job, a missing setting):
         the runner reports it (failstop.fail, D-234/D-235)

An at-job (`at --key ID`): the scheduled job's command (scheduled_jobs, stored by `at -t`; the runner
claimed it in the run's own begin, actions.run_begin(claim=)) runs with /bin/sh in its working
directory, as this child (same process group: the runner's timeout ends it), not detached; its
stdout goes to data/at_shim.log (the at-jobs' log since the at-shim's cron runner, gone since 3a S9). A fail() inside the command is seen through failstop.REPORTS_ENV (exit 3).

The window start's inner timeouts (window_start_inner) and the ticks' (tick_inner, S3) are here
too: the runner's outer timeout for each must exceed their sum (actions.SETTINGS runner_timeout_*;
test_runner), so a slow run within its own limits is never killed by the runner.
"""
from __future__ import annotations

import argparse
import fcntl
import importlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, TextIO

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import host  # noqa: E402  (to_local: a stored command that names the host repo)
import runner_state  # noqa: E402

EXIT_OK = 0
EXIT_REPORTED = 3
EXIT_USAGE = 2
WAITS_LOGIN = "waits_login"     # the result status of a request left open until the Claude sign-in works (D-685)
# D-659: in a container that runs out of memory the kernel ends a job (or what it started), not the runner above it
JOB_OOM_SCORE_ADJ = 500
OOM_SCORE_FILE = "/proc/self/oom_score_adj"


class Reported(Exception):
    """A job function's failure the job has already dealt with (logged, counted, told the owner as far as it is
    meant to be): the run is recorded as failed and exits EXIT_REPORTED, so the runner adds no alert of its own
    (a check that alerts only after several failures in a row, D-366, raises this for every failed check)."""


@dataclass(frozen=True)
class Handler:
    """A job's existing code: `script` (in the repo) run with `args` as its cron line runs it.
    log: its log file under the data dir (the one its cron line wrote to before 3a); lock: its flock file under
    the data dir, or None. "{session}" in args is the task-manager session the start continues, from
    the registry (keepalive.start_session, phase 3b S3), "{key}" the run's key (a keyed run: the window start's schedule.start_key, S5)."""
    script: str
    args: tuple[str, ...]
    log: str
    lock: Optional[str] = None


HANDLERS: dict[str, Handler] = {
    "stall_scan": Handler("stalled.py", ("scan",), "stall_scan.log"),
    "sampler": Handler("usage_sampler.py", (), "sampler.log", ".sampler.lock"),
    "dispatcher": Handler("dispatcher.py", ("--arm", "--once"), "dispatcher.log"),
    "quickview": Handler("export_quickview.py", (), "quickview_export.log", ".quickview.lock"),
    "docs_import": Handler("project_docs.py", ("import", "--cron"), "docs_import.log", ".docs_import.lock"),
    "prune_logs": Handler("store.py", ("prune-logs",), "prune_logs.log", ".prune_logs.lock"),
    "usage_review": Handler("usage_review.py", (), "keepalive/keepalive.log"),
    # S5: the start the runner planned (--start-key: keepalive refuses it unless it is still the current
    # one, and claims it in its "window_starts" dedup)
    "window_start": Handler("keepalive.py", ("--session", "{session}", "--window-start", "--start-key", "{key}",
                                             "--arm", "--take-over-idle"), "keepalive/keepalive.log"),
}
# Jobs whose code is a function here, not a script: name -> (log file, function -> note).
FUNCTIONS: dict[str, tuple[str, Callable[[], str]]] = {}
# S6: the keep-alive watcher's passes, run in this process as keepalive.runner_pass(job, key) (the
# sessions: every task-manager of the registry, phase 3b S3; armed, as the watcher ran), their
# output appended to the keep-alive's log as the watcher's was. The ticks plan; the acts (a key: the
# run key their plan stored) type into the session. -> the result line's status, note and next_due.
PASS_LOG = "keepalive/keepalive.log"
PASSES: tuple[str, ...] = ("watch", "prompt_watch", "run_readings", "compaction_check", "last_stretch", "deferred_start", "fillup",
                           "sprint", "pace", "compaction")
AT_JOB = "at"               # the at-jobs (runner.JOBS "at", keyed by the scheduled job's id): at_job()
AT_LOG = "at_shim.log"      # the at-jobs' log (the name it had under cron)
# phase 3b S5: the run-now requests (runner.JOBS "request", keyed by the action_requests id): run_now.run(key),
# its lines in the keep-alive's log (it starts and continues sessions as the starts do)
REQUEST_JOB = "request"


def log_path(job: str) -> str:
    """The job's log file (what its stdout is appended to, and the runner appends its stderr to)."""
    rel = (AT_LOG if job == AT_JOB else HANDLERS[job].log if job in HANDLERS
           else PASS_LOG if job in PASSES or job == REQUEST_JOB else FUNCTIONS[job][0])
    return os.path.join(runner_state.data_dir(), rel)


def prune_runs() -> str:
    """The daily retention prune of the runner's run records (actions runner.prune, audited)."""
    import actions
    import store
    conn = store.connect()
    try:
        r = actions.perform(conn, "runner.prune", {}, actor="runner:prune_runs", via="runner")
    finally:
        conn.close()
    line = f"runner_runs: deleted {r['deleted']} run record(s) started before {r['cutoff']}"
    print(line)
    return line


FUNCTIONS["prune_runs"] = ("prune_logs.log", prune_runs)


def mds_refresh_tick() -> str:
    """Phase 6b (§3.2): the daily check of the FIDO metadata list (dashboard.mds_cache). A failure is only
    logged here: it raises, so the runner alerts and pauses. A transient one below the cap (D-367) is the run's
    note instead: the job is due again at the held time (runner._mds_refresh_pending)."""
    import store
    from dashboard import mds_cache
    conn = store.connect()
    try:
        result = mds_cache.refresh(conn, actor="runner:mds", via="runner",
                                   alert=lambda subject, body: print(f"{subject}: {body}"))
    except mds_cache.MdsHeld as exc:
        line = f"FIDO metadata list: fetch held, {exc}"
        print(line)
        return line
    finally:
        conn.close()
    line = f"FIDO metadata list: serial {result.serial}, {result.outcome}"
    print(line)
    return line


FUNCTIONS["mds_refresh"] = ("mds_refresh.log", mds_refresh_tick)


def status_snapshot_tick() -> str:
    """The status snapshot (S9(b), status_snapshot.py): the usage, next-run, threshold and runner
    sections replaced in the DB. Runs while paused (paused="runs"): the pause is part of what it shows."""
    snapshot: Any = importlib.import_module("status_snapshot")      # display code over untyped model modules
    line = str(snapshot.run())
    if "error in" in line:
        print(line)             # the log gets the minutes with an error section, not every quiet minute
    return line


FUNCTIONS["status_snapshot"] = ("status_snapshot.log", status_snapshot_tick)

def proposal_alert_tick() -> str:
    """Phase 5a A4 (§3.7, D-188): tell the owner once about the open agent proposals older than
    proposal_alert_hours, marking them (proposal.alert) first so the next tick stays quiet: at most once, even
    if the tick dies between the two steps. A failing alert fails the run (D-235: alert + pause) and the error
    names the proposals, which stay marked: the failure is the owner's notice, not a retry."""
    import actions
    import notify
    import store
    conn = store.connect()
    try:
        found = actions.overdue_proposal_alert(conn, store._utcnow())
        if found is None:
            return "no open proposal is overdue"
        subject, body, ids = found
        actions.perform(conn, "proposal.alert", {"ids": ids}, actor="runner:proposal_alert", via="runner")
        try:
            notify.notify(subject, body)
        except Exception as e:
            raise RuntimeError(f"the alert for proposals {ids} was marked sent but notify failed: {e}") from e
    finally:
        conn.close()
    line = f"alerted: {subject}"
    print(line)
    return line


FUNCTIONS["proposal_alert"] = ("proposal_alert.log", proposal_alert_tick)


def host_check_tick() -> str:
    """Phase 5b K6 (§3.6): every scheduled host check (hostcheck.run_job), recorded in host_checks. A failing
    blocking check pauses and alerts through failstop inside it (the runner then records the failure as
    reported); no host kit installed is a fail of the kit check. Then the daily look for newer Claude models
    (D-408, models.tick: throttled there, never fails the run)."""
    import models
    hostcheck: Any = importlib.import_module("hostcheck")
    import store
    conn = store.connect()
    try:
        line = str(hostcheck.run_job(conn))
    finally:
        conn.close()
    line += "; " + models.tick()
    print(line)
    return line


FUNCTIONS["host_check"] = ("host_check.log", host_check_tick)

def backup_tick() -> str:
    """Phase 5c B3 (D-287): the daily database backup (backup.daily_job): a bundle in <data>/backups, verified and
    recorded write-once, then pruned to backup_keep. A failure is reported there (failstop: alert + pause)."""
    import backup
    return backup.daily_job()


FUNCTIONS["backup"] = ("backup.log", backup_tick)


def wal_check_tick() -> str:
    """Phase 5c B4 (D-175): the WAL archive's lag and WAL-size checks (wal_archive.check_job); a failure is
    reported there (failstop: alert + pause) and raised."""
    import wal_archive
    return wal_archive.check_job()


FUNCTIONS["wal_check"] = ("wal_check.log", wal_check_tick)


def refusals_import_tick() -> str:
    """D-425: the refused permission prompts from the hook's file into the database (permission_log.import_queue)."""
    import permission_log
    import store
    conn = store.connect()
    try:
        line = permission_log.import_queue(conn, datetime.now(timezone.utc))
    finally:
        conn.close()
    print(line)
    return line


FUNCTIONS["refusals_import"] = ("refusals_import.log", refusals_import_tick)


def memory_watch_tick() -> str:
    """D-659, D-663: the memory guard on the host (memory_watch.job): it reports the failures itself (failstop: alert + pause)."""
    import memory_watch
    line = memory_watch.job()
    print(line)
    return line


FUNCTIONS["memory_watch"] = ("memory_watch.log", memory_watch_tick)

# phase 3a S7 (docs/phase3a_plan.md §5 S7): the inbox's own passes (inbox_worker.py), replacing the
# legacy mode's worker thread (gone since S9).
INBOX_LOG = "inbox_worker.log"


def inbox_tick() -> str:
    """The `inbox` job: triage the new messages, then deliver every "now" one (inbox_worker.process).
    runner.POLL_PENDING["inbox"] (inbox_worker.pending) is its while-there-is-work check (§3.2)."""
    import inbox_worker
    import store
    conn = store.connect()
    try:
        counts = inbox_worker.process(conn)
    finally:
        conn.close()
    note = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) if counts else "nothing pending"
    print(f"inbox: {note}")
    return note


def inbox_verify_tick() -> str:
    """The `inbox_verify` job: one check per pending post-send verification (inbox_worker.verify_tick);
    a restart resumes each from its stored runner_state entry (§3.3/§3.4)."""
    import inbox_worker
    import store
    conn = store.connect()
    try:
        counts = inbox_worker.verify_tick(conn)
    finally:
        conn.close()
    note = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) if counts else "nothing pending"
    print(f"inbox_verify: {note}")
    return note


FUNCTIONS["inbox"] = (INBOX_LOG, inbox_tick)
FUNCTIONS["inbox_verify"] = (INBOX_LOG, inbox_verify_tick)


def phone_push_tick() -> str:
    """The `phone_push` job: one try of the phone message that waits longest (phone_push.tick)."""
    import phone_push
    line = phone_push.tick()
    print(line)
    return line


FUNCTIONS["phone_push"] = ("phone_push.log", phone_push_tick)

# ---- the window start's inner timeouts (docs/phase3a_plan.md §3.2: outer = their sum + a margin)
#
# keepalive.py --window-start, worst case: the usage refresh (/usage, the token-refresh request,
# /usage again), the preflight (agents list, tmux checks), the owner-typing check, the wait for a
# running compaction (COMPACT_LOCK_WAIT), the take-over of an idle holder (stop + TAKE_OVER_WAIT),
# the resume and its verification (VERIFY_TIMEOUT); or, for a start that does not fire at once, the
# window-start ping (D-277: its request, WINDOW_PING_TIMEOUT; the wait, WINDOW_PING_VERIFY_AFTER; a
# second usage refresh). Phase 3b S4: the project pick passes over up to keepalive.PICK_MAX_PASS_OVER
# owner-held projects, one preflight each (PICK_PREFLIGHT_CALLS); a project's first start
# (create_task_manager) adds the free tmux name's checks (a taken name and a free one), a timed-out
# launch's tmux check and the wait for the new transcript (NEW_TRANSCRIPT_WAIT); its launch and reply
# are the continue's (fire 120, VERIFY_TIMEOUT). All paths are summed (the safe side). The host
# calls' timeouts are literals in keepalive.py: (function, seconds of one call, calls); test_runner
# checks them against the source.
WINDOW_START_HOST_CALLS: tuple[tuple[str, int, int], ...] = (
    ("refresh_usage", 120, 4), ("poke_auth", 180, 2), ("agent_entries", 60, 1), ("tmux_has", 30, 1),
    ("tmux_pids", 30, 1), ("owner_typing", 30, 2), ("fire", 60, 1), ("fire", 120, 1), ("tmux_has", 30, 3),
)
PICK_PREFLIGHT_CALLS: tuple[tuple[str, int, int], ...] = (
    ("agent_entries", 60, 1), ("tmux_has", 30, 1), ("tmux_pids", 30, 1),
)
WINDOW_START_CONSTANTS = ("COMPACT_LOCK_WAIT", "VERIFY_TIMEOUT", "TAKE_OVER_WAIT", "WINDOW_PING_TIMEOUT",
                          "WINDOW_PING_VERIFY_AFTER", "NEW_TRANSCRIPT_WAIT")
OUTER_MARGIN = timedelta(minutes=5)


def window_start_inner() -> dict[str, timedelta]:
    """{what: worst-case time} of one session-window start's inner timeouts (keepalive's own
    constants, read from it, plus its host calls)."""
    ka = importlib.import_module("keepalive")
    out: dict[str, timedelta] = {}
    for name in WINDOW_START_CONSTANTS:
        v = getattr(ka, name)
        out[name] = v if isinstance(v, timedelta) else timedelta(seconds=float(v))
    for fn, secs, calls in WINDOW_START_HOST_CALLS:
        out[f"host:{fn}"] = out.get(f"host:{fn}", timedelta(0)) + timedelta(seconds=secs * calls)
    for fn, secs, calls in PICK_PREFLIGHT_CALLS:
        out[f"host:{fn}"] += timedelta(seconds=secs * calls * ka.PICK_MAX_PASS_OVER)
    return out


def window_start_min_timeout() -> timedelta:
    """The least outer timeout of a window start (also of a run-now request that continues a task-manager as a
    start does): its inner timeouts + OUTER_MARGIN."""
    return sum(window_start_inner().values(), timedelta(0)) + OUTER_MARGIN


def window_start_job_min_timeout() -> timedelta:
    """The least outer timeout of the window_start job: the start's, plus the blocking host checks it runs first
    (phase 5b K6: keepalive.window_start_pass -> hostcheck.pre_start, each check at its budget; of the acts only
    deferred_start runs them, for a start postponed for a database problem in them: act_inner; the requests
    that continue a task-manager do not)."""
    pre = timedelta(seconds=float(importlib.import_module("hostcheck").PRE_START_WORST_CASE))
    return window_start_min_timeout() + pre


# ---- the ticks' inner timeouts (S3: a tick's outer timeout is above their sum + TICK_MARGIN)
#
# One run's worst case, every host call hitting its own timeout: (module, function, seconds of one
# call, calls), plus the module constants it waits for. test_runner checks each (module, function,
# seconds) against a literal `timeout=` in that function's source, and each tick's default timeout
# (runner.JOBS, actions.SETTINGS) against the sum. The jobs not listed (docs_import, prune_logs,
# prune_runs, stall_scan) only read and write the DB; nor do `backup` and `wal_check` (their own checks: backup.py, wal_archive.py).
TICK_HOST_CALLS: dict[str, tuple[tuple[str, str, int, int], ...]] = {
    # the usage refresh with its one token-refresh retry (keepalive.refresh_usage_checked), the usage
    # cache, `claude agents`, the hourly Haiku judgements (budgeted for two active sessions)
    "sampler": (("keepalive", "refresh_usage", 120, 2), ("keepalive", "poke_auth", 180, 1),
                ("host", "usage_cache", 30, 1), ("usage_sampler", "agents_snapshot", 60, 1),
                ("usage_sampler", "haiku_judgement", 180, 2)),
    # one approved stalled continue (usage refresh, preflight, resume) and one tmux clean-up
    # (keepalive.tmux_has: both dispatcher's own check, dispatcher.py:548, and the generic one,
    # tmux_alive delegates to it without a timeout of its own)
    "dispatcher": (("keepalive", "refresh_usage", 120, 2), ("keepalive", "poke_auth", 180, 1),
                   ("keepalive", "agent_entries", 60, 1), ("keepalive", "tmux_has", 30, 1),
                   ("keepalive", "tmux_pids", 30, 1), ("host", "proc_snapshot", 30, 1),
                   ("keepalive", "fire", 60, 1), ("keepalive", "fire", 120, 1),
                   ("keepalive", "tmux_has", 30, 1), ("dispatcher", "kill_tmux", 30, 1)),
    # the usage refresh and one review start (the resume), after its lock wait (TICK_CONSTANTS)
    "usage_review": (("keepalive", "refresh_usage", 120, 2), ("keepalive", "poke_auth", 180, 1),
                     ("keepalive", "fire", 60, 1), ("keepalive", "fire", 120, 1),
                     ("keepalive", "tmux_has", 30, 1)),
    "quickview": (("keepalive", "tmux_has", 30, 1),),   # S9: watcher_running reads the DB, no host call
    # S9(b): the usage cache read (host.usage_cache) once for the sections and once by the last-mile slot
    "status_snapshot": (("host", "usage_cache", 30, 2),),
    # the first tmux question that hangs ends the look; the others answer at once
    "memory_watch": (("memory_watch", "guard_kit", 30, 1), ("driven", "tmux_alive", 30, 2), ("memory_watch", "bring_back", 120, 1),
                     # the host part's renewal (host_renew.step): kit-version, one session question, is it idle, kit-renew, kit-version
                     ("host_renew", "step", 15, 1), ("host_renew", "_ask", 15, 2), ("driven", "tmux_alive", 30, 1),
                     ("keepalive", "owner_typing", 30, 2)),
}
# S6, the keep-alive watcher's ticks. The watch: the usage cache read by the detection, the last-stretch
# plan, its next slot start and the fill-up plan (+ one spare), and the fill-up's usage refresh ahead of
# its start (with its one token-refresh retry). The run readings: one usage refresh with its retry and the
# cache reads around it. The compaction check: the holds (the usage cache twice, the preflight's tmux /
# `claude agents` / process calls, the owner-typing check's two tmux reads) and, for a start soon, the
# read-only pick (start_continues, 3c S1: its passes over owner-held projects, TICK_PICKS); once per tick,
# 3c S2's detector (keepalive.long_running_check: one usage cache read, at most LONG_RUN_TMUX_MAX tmux
# checks; TICK_ONCE_CALLS, not part of the compaction act, which re-runs only the check).
TICK_HOST_CALLS.update({
    # the watch's 6th usage_cache: an open sprint's plan (one sprint, one session)
    "watch": (("host", "usage_cache", 30, 6), ("keepalive", "refresh_usage", 120, 2),
              ("keepalive", "poke_auth", 180, 1)),
    # one session's prompt: the two looks and the kit's Escape, then the message (send_to_idle: preflight twice, the
    # owner-typing check twice, the send) in its last try; the waits before it: TICK_CONSTANTS
    "prompt_watch": (("permission_prompt", "_pane", 30, 2), ("permission_prompt", "_refuse", 60, 1),
                     ("keepalive", "agent_entries", 60, 2), ("keepalive", "tmux_has", 30, 3),
                     ("keepalive", "tmux_pids", 30, 2), ("host", "proc_snapshot", 30, 2),
                     ("keepalive", "owner_typing", 30, 4), ("keepalive", "fire", 120, 1)),
    "run_readings": (("host", "usage_cache", 30, 4), ("keepalive", "refresh_usage", 120, 2),
                     ("keepalive", "poke_auth", 180, 1)),
    "compaction_check": (("host", "usage_cache", 30, 2), ("keepalive", "tmux_has", 30, 1),
                         ("keepalive", "tmux_pids", 30, 1), ("keepalive", "agent_entries", 60, 1),
                         ("host", "proc_snapshot", 30, 1), ("keepalive", "owner_typing", 30, 2)),
})
TICK_PICKS = ("compaction_check",)   # ticks that run pick_start's passes (PICK_PREFLIGHT_CALLS, defined below)
# a tick's once-per-tick part (keepalive.TICK_ONCE): (module, function, timeout s, the keepalive constant
# that bounds its calls, or None for one call)
TICK_ONCE_CALLS: dict[str, tuple[tuple[str, str, int, str | None], ...]] = {
    "watch": (("host", "usage_cache", 30, None),),           # a stored week goal: its weekly reset (week_goal_tick)
    "compaction_check": (("host", "usage_cache", 30, None), ("keepalive", "tmux_has", 30, "LONG_RUN_TMUX_MAX")),
    "run_readings": (("keepalive", "poke_auth", 180, None),),     # an expired login (login_probe_tick; + PROBE_BUDGET)
}
TICK_CONSTANTS: dict[str, tuple[tuple[str, str], ...]] = {
    # D-288: the approved continue of an rc thread (rc_continue.send replaces the resume): the Haiku
    # sender's host call (the bridge's ssh timeout), then the poll for the thread's reply
    "dispatcher": (("rc_continue", "SEND_TIMEOUT"), ("rc_continue", "VERIFY_SECONDS")),
    "prompt_watch": (("permission_prompt", "LOOK_AGAIN"), ("permission_prompt", "GO_ON_WITHIN"), ("permission_prompt", "SETTLE")),
    # waits this long for another pass, then once a day the score of the shown model error (D-684)
    "usage_review": (("usage_review", "LOCK_WAIT"), ("usage_review", "MODEL_ERROR_TIME")),
    "run_readings": (("hostcheck", "PROBE_BUDGET"), ("hostcheck", "PROBE_KILL")),
    "host_check": (("hostcheck", "RUN_WORST_CASE"), ("models", "CHECK_BUDGET")),   # every check at its own budget (seconds)
}
TICK_MARGIN = timedelta(minutes=1)


def tick_inner(job: str, once: bool = True) -> dict[str, timedelta]:
    """{what: worst-case time} of one run of the tick `job` (TICK_HOST_CALLS, TICK_CONSTANTS, and with
    `once` its once-per-tick part, TICK_ONCE_CALLS)."""
    out: dict[str, timedelta] = {}
    for mod, name in TICK_CONSTANTS.get(job, ()):
        v = getattr(importlib.import_module(mod), name)
        out[f"{mod}.{name}"] = v if isinstance(v, timedelta) else timedelta(seconds=float(v))
    for mod, fn, secs, calls in TICK_HOST_CALLS.get(job, ()):
        k = f"{mod}.{fn}"
        out[k] = out.get(k, timedelta(0)) + timedelta(seconds=secs * calls)
    if job in TICK_PICKS:
        ka = importlib.import_module("keepalive")
        for fn, secs, calls in PICK_PREFLIGHT_CALLS:
            k = f"keepalive.{fn}"
            out[k] = out.get(k, timedelta(0)) + timedelta(seconds=secs * calls * ka.PICK_MAX_PASS_OVER)
    for mod, fn, secs, bound in TICK_ONCE_CALLS.get(job, ()) if once else ():
        n = int(getattr(importlib.import_module("keepalive"), bound)) if bound else 1
        k = f"{mod}.{fn}"
        out[k] = out.get(k, timedelta(0)) + timedelta(seconds=secs * n)
    return out


def tick_min_timeout(job: str) -> timedelta:
    """The least outer timeout of the tick `job`: its inner timeouts + TICK_MARGIN."""
    return sum(tick_inner(job).values(), timedelta(0)) + TICK_MARGIN


# ---- the watcher passes' acts (S6): outer timeout = their inner timeouts + OUTER_MARGIN
#
# A start (last_stretch, deferred_start, fillup) re-plans and then fires as a session-window start does
# (handle_fire): its inner timeouts are the window start's (window_start_inner, the ping included: the
# safe side). The compaction re-runs its check (the compaction_check tick's calls), then waits for the
# turn to end twice (before the save prompt and before /clear), for the hand-off, the new session after
# /clear and the reply to the hand-off, and types three times (the save prompt, /clear, the hand-off).
# A sprint's act sends one message per run, as a start does, without its pick and ping (the safe side again).
# The pace line (keepalive._act_pace) is one message too.
START_ACTS = ("last_stretch", "deferred_start", "fillup", "sprint", "pace")
COMPACTION_CONSTANTS: tuple[tuple[str, int], ...] = (("COMPACT_IDLE_WAIT", 2), ("SAVE_TIMEOUT", 1),
                                                     ("CLEAR_TIMEOUT", 1), ("VERIFY_TIMEOUT", 1))
COMPACTION_HOST_CALLS: tuple[tuple[str, int, int], ...] = (("fire", 120, 3),)


def act_inner(job: str) -> dict[str, timedelta]:
    """{what: worst-case time} of one run of the act `job` (a start or the compaction)."""
    if job in START_ACTS:
        out = window_start_inner()
        if job == "deferred_start":   # a start postponed for a database problem in its host checks runs them first (K6)
            out["hostcheck:pre_start"] = timedelta(seconds=float(importlib.import_module("hostcheck").PRE_START_WORST_CASE))
        return out
    if job != "compaction":
        raise KeyError(f"{job} is not an act")
    ka = importlib.import_module("keepalive")
    out = dict(tick_inner("compaction_check", once=False))
    for name, n in COMPACTION_CONSTANTS:
        out[name] = out.get(name, timedelta(0)) + getattr(ka, name) * n
    for fn, secs, calls in COMPACTION_HOST_CALLS:
        out[f"host:{fn}"] = out.get(f"host:{fn}", timedelta(0)) + timedelta(seconds=secs * calls)
    return out


def act_min_timeout(job: str) -> timedelta:
    """The least outer timeout of the act `job`: its inner timeouts + OUTER_MARGIN."""
    return sum(act_inner(job).values(), timedelta(0)) + OUTER_MARGIN


# ---- a run-now request (phase 3b S5): outer timeout = the worst of its kinds' inner timeouts + OUTER_MARGIN
#
# work_on_now continues a task-manager as a start does (keepalive._start_session / _first_start: the
# window start's inner timeouts, window_start_inner, the safe side); continue_now is one dispatcher
# continue (the dispatcher tick's calls) after the wait for the pass's lock (dispatcher.CONTINUE_LOCK_WAIT);
# review_now is one review start (the usage_review tick's calls and its lock wait).
def request_inner(kind: str) -> dict[str, timedelta]:
    """{what: worst-case time} of one run-now request of `kind`."""
    if kind in ("work_on_now", "proposal_review"):      # proposal_review (5a A5): a work_on_now start
        return window_start_inner()
    if kind == "continue_now":
        out = dict(tick_inner("dispatcher"))
        out["dispatcher.CONTINUE_LOCK_WAIT"] = importlib.import_module("dispatcher").CONTINUE_LOCK_WAIT
        return out
    if kind == "review_now":
        return tick_inner("usage_review")
    if kind == "sprint_start":                          # sprint mode: one live usage reading, then a row write
        return {"host:refresh_usage": timedelta(seconds=120 * 2), "host:poke_auth": timedelta(seconds=180)}
    if kind == "sprint_stop":                           # a row write
        return {}
    raise KeyError(f"{kind} is not a request kind")


def request_min_timeout() -> timedelta:
    """The least outer timeout of a request run: its slowest kind's inner timeouts + OUTER_MARGIN."""
    return max(sum(request_inner(k).values(), timedelta(0))
               for k in ("work_on_now", "continue_now", "review_now", "proposal_review")) + OUTER_MARGIN


# ---- an at-job (phase 3a S4)

def at_job(key: str) -> int:
    """Run the claimed scheduled job `key` (module doc). -> the exit code: 0 its command exited 0,
    EXIT_REPORTED a fail() inside it reported its failure, else 1 (or the command's own code)."""
    import failstop
    import store
    conn = store.connect()
    try:
        row = store.retrying(lambda: store.get_job(conn, key), conn)
    finally:
        conn.close()
    if row is None or row["status"] != "started":
        print(f"runner_jobs: scheduled job {key} is " + ("unknown" if row is None else
              f"{row['status']}, not claimed by this run"), file=sys.stderr)
        return 1
    # a job scheduled before the code moved to /app still names the host repo path (host.to_local)
    cwd = host.to_local(row["cwd"] or "")
    cwd = cwd if os.path.isdir(cwd) else "/"
    run_dir = os.path.join(runner_state.data_dir(), "run")
    os.makedirs(run_dir, exist_ok=True)
    fd, marks = tempfile.mkstemp(prefix=f".at-{key}-", suffix=".reports", dir=run_dir)
    os.close(fd)
    try:
        sys.stdout.flush()
        code = subprocess.call(["/bin/sh", "-c", host.to_local(str(row["cmd"]))], cwd=cwd, stdin=subprocess.DEVNULL,
                               env=dict(os.environ, **{failstop.REPORTS_ENV: marks}))
        with open(marks, encoding="utf-8") as fh:
            reported = [ln for ln in fh.read().splitlines() if ln.strip()]
    finally:
        os.unlink(marks)
    what = f"at-job {key} ({' '.join(str(row['cmd']).split())[:200]})"
    if reported:
        print(f"runner_jobs: {what} exited {code} and reported its failure itself: {'; '.join(reported)[:500]}",
              file=sys.stderr)
        return EXIT_REPORTED
    if code != 0:
        print(f"runner_jobs: {what} " + (f"ended by signal {-code}" if code < 0 else f"exited {code}"),
              file=sys.stderr)
        return code if 0 < code < 256 and code != EXIT_REPORTED else 1
    print(f"runner_jobs: {what} exited 0")
    return EXIT_OK


# ---- running one job

class _Reports:
    """Counts failstop.fail calls made inside the handler (it reported a failure itself)."""
    def __init__(self) -> None:
        self.subjects: list[str] = []

    def install(self) -> None:
        import failstop
        orig = failstop.fail

        def spy(*a: Any, **kw: Any) -> dict[str, Any]:
            out: dict[str, Any] = orig(*a, **kw)
            if not (isinstance(out, dict) and out.get("waits_login")):      # an expired login is no failure (D-685)
                self.subjects.append(str(a[1] if len(a) > 1 else kw.get("subject", "?")))
            return out
        failstop.fail = spy


def _exit_code(e: SystemExit) -> int:
    """sys.exit's value as the process would exit with it (a text: printed, exit 1)."""
    if e.code is None:
        return 0
    if isinstance(e.code, int):
        return e.code
    print(e.code, file=sys.stderr)
    return 1


def _redirect_stdout(path: str) -> TextIO:
    """Point fd 1 (and sys.stdout) at the job's log file (append), as the cron redirect does;
    -> the original stdout (the runner's pipe), for the result line."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sys.stdout.flush()
    result = os.fdopen(os.dup(1), "w", encoding="utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    os.dup2(fd, 1)
    os.close(fd)
    return result


def _lock(name: str) -> Optional[int]:
    """flock -n on the data dir's lock file: the fd, or None if another copy holds it."""
    path = os.path.join(runner_state.data_dir(), name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _argv(h: Handler, key: Optional[str] = None) -> Optional[list[str]]:
    """The handler's command line. None: it needs a task-manager and there is nothing to start yet
    (keepalive.start_session)."""
    session = ""
    if "{session}" in h.args:     # the registry's task-manager for this start
        session = importlib.import_module("keepalive").start_session()
        if session is None:
            return None
    if "{key}" in h.args and not key:
        raise RuntimeError(f"{h.script}: this job needs --key (its run's key)")
    subst = {"{session}": session, "{key}": key or ""}
    return [os.path.join(HERE, h.script)] + [subst.get(a, a) for a in h.args]


def run(job: str, key: Optional[str] = None) -> int:
    """Run `job` (see the module doc). -> the exit code."""
    if job not in HANDLERS and job not in FUNCTIONS and job not in PASSES and job not in (AT_JOB, REQUEST_JOB):
        print(f"runner_jobs: unknown job {job!r}", file=sys.stderr)
        return EXIT_USAGE
    if job in (AT_JOB, REQUEST_JOB) and not key:
        print(f"runner_jobs: {job} needs --key <its id>", file=sys.stderr)
        return EXIT_USAGE
    os.chdir(HERE)          # the cron lines' `cd $AFCLAUDE_DIR`
    out = _redirect_stdout(log_path(job))
    if job == AT_JOB:
        try:
            code = at_job(str(key))
        except BaseException:   # noqa: BLE001 - a crash (the job unreadable, ...): its traceback is the error
            traceback.print_exc()
            code = 1
        sys.stdout.flush()
        if code == EXIT_OK:
            _result(out, "ok", f"scheduled job {key}")
        return code
    h = HANDLERS.get(job)
    if h is not None and h.lock is not None and _lock(h.lock) is None:
        _result(out, "skipped", f"another copy holds {h.lock} (cron's flock -n)")
        return EXIT_OK
    reports = _Reports()
    reports.install()
    note, status, next_due = "", "ok", None
    handled = False
    try:
        if job == REQUEST_JOB:
            run_now = importlib.import_module("run_now")
            note = str(run_now.run(str(key)))
            if note == run_now.WAITS:
                status = WAITS_LOGIN
            code = 0
        elif job in PASSES:
            res = importlib.import_module("keepalive").runner_pass(job, key)
            note, status, next_due = str(res.get("note") or ""), str(res.get("status") or "ok"), res.get("next_due")
            code = 0
        elif h is not None:
            argv = _argv(h, key)
            if argv is None:
                note, status = importlib.import_module("keepalive").NO_TASK_MANAGER, "skipped"
                code = 0
            else:
                saved = sys.argv
                sys.argv = argv
                try:
                    runpy.run_path(argv[0], run_name="__main__")
                    code = 0
                finally:
                    sys.argv = saved
        else:
            note = FUNCTIONS[job][1]()
            code = 0
    except SystemExit as e:
        code = _exit_code(e)
    except Reported as e:
        print(f"runner_jobs: {job} failed, handled by the job itself: {e}", file=sys.stderr)
        code, handled = 1, True
    except BaseException:   # noqa: BLE001 - a crash: its traceback is the runner's error text
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    if handled:
        return EXIT_REPORTED
    if reports.subjects:
        print(f"runner_jobs: {job} reported its failure itself: {'; '.join(reports.subjects)[:500]}",
              file=sys.stderr)
        return EXIT_REPORTED
    if code != 0:
        print(f"runner_jobs: {job} exited {code}", file=sys.stderr)
        return code if 0 < code < 256 and code != EXIT_REPORTED else 1
    _result(out, status, note, next_due)
    return EXIT_OK


def _result(out: TextIO, status: str, note: str = "", next_due: Optional[str] = None) -> None:
    out.write(json.dumps({"status": status, "next_due": next_due, "note": note[:500]}) + "\n")
    out.flush()


def prefer_oom_victim(path: str = OOM_SCORE_FILE) -> None:
    """Raise this process's oom_score_adj to JOB_OOM_SCORE_ADJ (never lower it; every process it starts inherits it).
    A platform without the file has no such score; any other failure raises, and the runner reports the run (D-235)."""
    try:
        with open(path, encoding="ascii") as fh:
            current = int(fh.read())
    except FileNotFoundError:
        return
    if current >= JOB_OOM_SCORE_ADJ:
        return
    with open(path, "w", encoding="ascii") as fh:
        fh.write(str(JOB_OOM_SCORE_ADJ))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Run one resident-runner job (runner.py starts these).")
    ap.add_argument("job", help=f"one of {', '.join(sorted(set(HANDLERS) | set(FUNCTIONS) | set(PASSES) | {AT_JOB, REQUEST_JOB}))}")
    ap.add_argument("--key", default=None, help="the run's key (a keyed run: a window start, ...)")
    args = ap.parse_args(argv)
    prefer_oom_victim()
    return run(args.job, args.key)


if __name__ == "__main__":
    sys.exit(main())
