#!/usr/bin/env python3
"""Host checks (phase 5b K6, docs/phase5b_plan.md §3.6, design §10.5; D-164, D-120, D-121, D-338).

AFClaude runs in a container; its Claude sessions run on the host behind the SSH bridge (the host kit,
docker/host-kit/host_exec.py). These checks validate that host setup: the bridge answers, the installed kit
is the one this code needs, tmux works, Claude Code runs and is logged in, the MCP server starts, usage is
readable, `claude doctor` is clean, the disks have room and the clocks agree.

    python3 hostcheck.py check [name ...] [--blocking]   run the checks (all scheduled ones, or those named; `e2e`
                                                         only by name), record and print them. `afclaude host check`.
    python3 hostcheck.py status                          print the latest recorded results

Where it runs: the runner's hourly `host_check` job (runner_jobs.host_check_tick) and, right before a
session-window start, the blocking subset (pre_start, called by keepalive.window_start_pass). Each run
records one row per check in `host_checks` (actions.hostcheck_put) and writes one app_log line.

Severity (the plan's list): a check is blocking or not. A FAIL of a blocking check (bridge, kit, tmux, claude,
logged_in, mcp) is `failstop.fail("hostcheck", ...)`: alert + pause until the task-manager has looked at it
and cleared it (D-257, D-283, D-235); the start is not attempted. failstop alerts once per pause (the subject
is stable: "host check <name> failed"). A FAIL of another check (usage, doctor, disk, clock) alerts once per
episode and does not pause (the episode is the row's `since`; its `alerted_at` says it was alerted, so a fail a
manual run recorded first is still alerted by the next scheduled one; a skip neither starts nor ends an episode,
store.put_host_check: fail, skip, fail is alerted once). A WARN is recorded and shown, never
alerted. A check that does not answer within its budget is a FAIL (D-234); an exception inside a check is a
FAIL naming it (D-235): a flaky check is fixed here, not muted.

An expired login is no failure (D-685): a logged_in fail that says "not logged in" (Result.login: the folder) is stored as
claude_auth's state and told as that (failstop.fail with its subject: once per expiry, no pause); the start waits for it. Any
other logged_in fail (no answer, no status) pauses like the rest.

A check whose precondition failed is `skip`ped with the reason: if the bridge or the kit check fails (or no kit
is installed, below), the rest of the run is skipped, not failed one by one. No host kit installed (the legacy
bridge answers, `host.check_host()` returns None) is a fail of the `kit` check like any other (D-341: the
transitional no-kit mode ended with the K7 cut-over). The older kit this code still runs with (host.OLD_KITS) is a warn:
no pause, no alert, the other checks run.

Working root and Claude config dir (phase 5d X7, docs/phase5d_plan.md §3.7): working_root (settings coherent, host.json lists the
root, the root exists on the host, a legacy root warns), claude_config (AFClaude's own config dir against what the setup
applied, the guard hooks against the owner's originals: D-296 warn on drift), logged_in (in separate mode the login of that
dir), owner_login (the owner's default dir, while owner_session_continuation is on: D-320), machine (this host has a machine
user). Reads through the kit only (D-338); a check that needs a kit command the installed kit lacks warns "needs the host
bridge reinstall" (the install runs kit 8 until the owner reinstalls) and never fails for it. Never a fail on an install
that predates the setup (legacy root, shared mode, no setup state).

e2e (on demand only, never on a schedule): a Haiku session in the tmux session `afc-check-e2e`: start it with
ka_resume.sh, wait for its reply, kill it.
"""
from __future__ import annotations

import json
import os
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Optional
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import claudehome  # noqa: E402
import export  # noqa: E402
import failstop  # noqa: E402
import host  # noqa: E402  (untyped: looked up per call below, tests patch it)
import identity  # noqa: E402
import owner_words  # noqa: E402
import remote_control  # noqa: E402
import runner_state  # noqa: E402
import setupstate  # noqa: E402
import workroot  # noqa: E402
import store  # noqa: E402

COMPONENT = "hostcheck"
HOST_KIT_ERROR: type[Exception] = getattr(host, "HostKitError")
HOST_KIT_TOO_NEW: type[Exception] = getattr(host, "HostKitTooNew")
ACTOR = "runner:host_check"        # the runner job and the pre-start hook
CLI_ACTOR = "cli"                  # `afclaude host check` (a manual run records its results too)
BERLIN = ZoneInfo("Europe/Berlin")
STATUSES = ("ok", "warn", "fail", "skip")
KIT_FIX = "re-run the host kit install on the host (docker/install_host_bridge.sh, D-121)"
KIT_FIX_NEWER = ("the installed kit is newer than this code: deploy the matching code (tools/deploy.py from the checkout "
                 "with that kit version); re-running the install from this checkout would downgrade the kit")
E2E_TMUX = "afc-check-e2e"
E2E_WAIT = 150.0                    # seconds the e2e check waits for the reply
E2E_POLL = 5.0
PROBE_BUDGET = 240.0                # seconds own_login_works may take (start, E2E_WAIT) ...
PROBE_KILL = 30.0                   # ... and the end of its session after that (haiku_turn)
TOO_BIG = re.compile(r"prompt is too long|context (window|limit)|exceeds the (maximum )?context|too many tokens", re.I)   # Claude Code's answer to a context the model cannot take
USAGE_WARN_MIN = 90.0               # minutes since the usage cache was fetched: warn, fail at USAGE_FAIL_MIN
USAGE_FAIL_MIN = 360.0
CLOCK_WARN_S = 5.0                  # plan §3.6
CLOCK_FAIL_S = 60.0
BRIDGE_FIRST_TRY = 30.0             # seconds the bridge check's first call may take (keepalive's tmux_has allows
                                    # 30 s too); the retry gets the rest of its budget (CHECKS: 40)
_VERSION_LINE = re.compile(r"Running:[^(\n]*\(([0-9]+(?:\.[0-9]+)*)\)")

Fn = Callable[["Ctx"], "Result"]


@dataclass
class Result:
    status: str
    detail: str = ""
    fix: str = ""
    kit_version: Optional[str] = None
    login: Optional[str] = None     # the place (claude_auth) whose login this fail found expired


@dataclass
class Check:
    name: str
    blocking: bool
    budget: float                   # seconds: the whole check must answer within it, else it fails (D-234)
    fn: Fn
    scheduled: bool = True          # False: only by name (e2e)


@dataclass
class Outcome:
    name: str
    blocking: bool
    status: str
    detail: str
    fix: str
    duration_ms: int
    kit_version: Optional[str]
    login: Optional[str] = None
    seen: Optional[dict[str, Any]] = None       # the kit check alone: the installed kit's kit-version answer


@dataclass
class Ctx:
    """One run's shared state: the DB connection (settings), the kit's answer, the calls shared by two checks, and
    the current check's deadline (call() never waits beyond it)."""
    conn: Any
    kit: Optional[dict[str, Any]] = None
    auth: Optional[dict[str, Any]] = None
    seen: Optional[dict[str, Any]] = None       # the kit-version answer, also of a kit the check fails
    doctor: Optional[tuple[int, str]] = None
    deadline: float = 0.0
    budget: float = 0.0
    gate: Optional[str] = None      # why the rest of the run is skipped (a failed bridge or kit)
    for_validation: bool = False        # this run is validation part B's item 7: its e2e session passes the setup gate

    def remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired("host check", self.budget)
        return left

    def call(self, argv: list[str], input: Optional[str] = None, cap: Optional[float] = None,
             multiplex: bool = True) -> "subprocess.CompletedProcess[str]":
        """host.run_on_host(argv), within the check's remaining budget (TimeoutExpired = the check fails) and, given
        `cap`, within cap seconds (a call the check retries leaves room for the retry). multiplex=False: not over
        the shared ssh master socket (host.ssh_argv; a retry after the master did not answer)."""
        run: Callable[..., Any] = getattr(host, "run_on_host")
        left = self.remaining()
        timeout = left if cap is None else min(left, cap)
        r: subprocess.CompletedProcess[str] = (run(argv, input=input, timeout=timeout) if multiplex
                                               else run(argv, input=input, timeout=timeout, multiplex=False))
        return r

    def setting(self, key: str) -> Any:
        return actions.get_setting(self.conn, key)


def _first(text: str, n: int = 300) -> str:
    return " ".join(text.split())[:n]


def _bytes_gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


# ------------------------------------------------------------------ the checks

def check_bridge(ctx: Ctx) -> Result:
    """The ssh handshake: a harmless whitelisted command both the legacy bridge and the kit answer (tmux
    has-session: 0 or 1 = reached the host and ran tmux). Retried once on ssh rc 255 or no answer within
    BRIDGE_FIRST_TRY (a stale ControlMaster socket, a loaded host): one blip must not pause automation and hold a
    window start; the retry gets the rest of the budget, goes over a connection of its own (not the master
    socket: a hung master would hang it too), and its answer decides."""
    argv = ["tmux", "has-session", "-t", "=afc-check"]
    retried = ""
    try:
        r = ctx.call(argv, cap=BRIDGE_FIRST_TRY)
    except subprocess.TimeoutExpired:
        r = None
        retried = f" (retried once after no answer within {BRIDGE_FIRST_TRY:g} s)"
    if r is not None and r.returncode == 255:
        retried = f" (retried once after ssh rc 255: {_first(r.stderr or r.stdout, 160)})"
    if r is None or r.returncode == 255:
        r = ctx.call(argv, multiplex=False)
    if r.returncode in (0, 1):
        return Result("ok", "the host bridge answers" + retried)
    err = _first(r.stderr or r.stdout)
    if r.returncode == 255:
        return Result("fail", f"the bridge refused or could not be reached (ssh rc 255){retried}: {err}",
                      "check that the host's authorized_keys line for the bridge key has a from= covering the "
                      "runner's network, that the host key in known_hosts is current, and that sshd runs")
    return Result("fail", f"the bridge answered rc {r.returncode}{retried}: {err}", "see the host's host_exec log")


def check_kit(ctx: Ctx) -> Result:
    """The installed kit against this code (host.check_host: version, file hashes, host.json's repo)."""
    check_host: Callable[..., Any] = getattr(host, "check_host")
    try:
        info = check_host(timeout=30)
    except HOST_KIT_ERROR:
        try:                        # which version it is, for the Server page; the check fails with its own reason
            ctx.seen = getattr(host, "kit_info")(timeout=15)
        except (HOST_KIT_ERROR, subprocess.TimeoutExpired):
            pass
        raise
    ctx.seen = info
    if info is None:
        return Result("fail", "kit not installed: the host bridge is still the legacy docker/host_exec.py, the other "
                      "checks need the host kit", KIT_FIX)
    ctx.kit = info
    is_old_kit: Callable[[Any], bool] = getattr(host, "is_old_kit")
    if is_old_kit(info):
        return Result("warn", f"the installed host kit {info['kit_version']} is older than this code's "
                      f"{getattr(host, 'HOST_KIT_VERSION')}: AFClaude runs as before, but what needs the new kit is off"
                      + ("; the memory protection waits for the kit install"
                         if int(info["kit_version"]) < getattr(host, "GUARD_KIT") else "")
                      + ". " + _kit_words(ctx, info),
                      KIT_FIX, kit_version=str(info["kit_version"]))
    n = len(info.get("commands") or [])
    return Result("ok", f"host kit {info['kit_version']} ({n} commands), files and repo path match this code",
                  kit_version=str(info["kit_version"]))


def check_memory(ctx: Ctx) -> Result:
    """The memory protection on the server, in the words per state and platform (host_renew.memory_state; the plan's sections 3
    and 4). Never a fail: a guard that is gone is memory_watch's to pause and alert."""
    import host_renew
    status, words = host_renew.memory_state(ctx.conn, ctx.kit, host_renew.platform())
    return Result(status, words)


def _kit_words(ctx: Ctx, info: dict[str, Any]) -> str:
    """The server part's own state in the plan's words, with what its renewal did (host_renew.describe)."""
    import host_renew
    rec = host_renew.state(ctx.conn)[0] if ctx.conn is not None else None        # the check works without a database
    return host_renew.describe(info, rec, host_renew.platform())


def check_tmux(ctx: Ctx) -> Result:
    """The kit creates, sees and kills the tmux session afc-check."""
    r = ctx.call(["tmux-check"])
    if r.returncode == 0 and r.stdout.strip() == "ok":
        return Result("ok", "tmux creates, sees and kills a session")
    if r.returncode == 124:
        return Result("fail", "tmux-check stopped by the kit after its time limit", "check that tmux is installed "
                      "and not hanging on the host (the kit's own limit fired)")
    return Result("fail", f"tmux-check failed (rc {r.returncode}): {_first(r.stderr or r.stdout)}",
                  "install tmux on the host (or check its server: `tmux kill-server` on an idle host)")


def _auth_status(ctx: Ctx) -> tuple[int, str]:
    r = ctx.call(["claude", "auth", "status"])
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def check_claude(ctx: Ctx) -> Result:
    """Claude Code is installed and runs: `claude auth status` answers (the kit's answer is kept for logged_in)."""
    rc, text = _auth_status(ctx)
    if rc == 124:
        return Result("fail", "`claude auth status` stopped by the kit after its time limit",
                      "run `claude auth status` on the host by hand: it should answer at once")
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and "loggedIn" in doc:
        ctx.auth = doc
        return Result("ok", "Claude Code runs (`claude auth status` answers)")
    if rc == 1 and re.search(r"not logged in", text, re.I):     # the CLI's own text, not the kit's denial
        ctx.auth = {"loggedIn": False}
        return Result("ok", "Claude Code runs (`claude auth status` answers: not logged in)")
    return Result("fail", f"`claude auth status` gave no status (rc {rc}): {_first(text)}",
                  "check that Claude Code is installed on the host and that host.json's `claude` names it")


def check_logged_in(ctx: Ctx) -> Result:
    """The login AFClaude's sessions use: the owner's default dir (`claude auth status`, kept by the claude check) in shared
    mode and on an install that predates the setup; AFClaude's own config dir in separate mode (the kit's `claude-config
    auth-status`, X7)."""
    if _separate_in_use(ctx):
        return _config_login(ctx)
    a = ctx.auth
    if a is None:
        return Result("skip", "the claude check did not answer")
    if not a.get("loggedIn"):
        return Result("fail", "Claude Code on the host is not logged in",
                      "log in on the host (`claude auth login`, or /login in a session)", login=claude_auth.DEFAULT)
    method = str(a.get("authMethod") or "?")
    plan = f", {a['subscriptionType']}" if a.get("subscriptionType") else ""
    if method != "claude.ai":
        return Result("warn", f"logged in with {method!r}{plan}, not a claude.ai subscription login: the usage "
                      "numbers AFClaude plans with are the subscription's",
                      "log in with the subscription: `claude auth login`")
    return Result("ok", f"logged in with claude.ai{plan}")


def _doctor(ctx: Ctx) -> tuple[int, str]:
    if ctx.doctor is None:
        r = ctx.call(["claude", "doctor"])
        ctx.doctor = (r.returncode, (r.stdout or "") + (("\n" + r.stderr) if r.stderr else ""))
    return ctx.doctor


def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in text.split("."))


def check_claude_version(ctx: Ctx) -> Result:
    """The running version (from `claude doctor`: "Running: native (2.1.325)") against the tested prefix."""
    rc, text = _doctor(ctx)
    m = _VERSION_LINE.search(text)
    if rc != 0 or m is None:
        return Result("warn", f"no version in the `claude doctor` answer (rc {rc}): {_first(text, 160)}",
                      "hostcheck._VERSION_LINE parses `Running: <install> (<version>)`")
    tested = str(ctx.setting("host_claude_tested_version"))
    have = version_tuple(m.group(1))
    limit = version_tuple(tested)
    if have[:len(limit)] > limit:
        return Result("warn", f"Claude Code {m.group(1)} is newer than the tested {tested}.x",
                      f"after a look at the release notes, raise the setting host_claude_tested_version")
    return Result("ok", f"Claude Code {m.group(1)} (tested up to {tested}.x)")


def check_doctor(ctx: Ctx) -> Result:
    """`claude doctor` (read-only): settings errors fail; Remote Control not eligible warns while every RC
    category setting is off (D-042/D-269), else fails; anything else it prints that is not clean warns."""
    rc, text = _doctor(ctx)
    if rc == 124:
        return Result("fail", "`claude doctor` stopped by the kit after its time limit",
                      "run `claude doctor` on the host by hand")
    if rc != 0:
        return Result("fail", f"`claude doctor` failed (rc {rc}): {_first(text)}", "run `claude doctor` on the host")
    if re.search(r"No installation issues found", text):
        return Result("ok", "no installation issues")
    bad = [ln.strip() for ln in text.splitlines() if re.search(r"settings", ln, re.I) and re.search(r"error|invalid", ln, re.I)]
    if bad:
        return Result("fail", f"settings errors: {_first(' | '.join(bad))}", "fix the named settings file on the host")
    rc_lines = [ln.strip() for ln in text.splitlines()
                if re.search(r"remote control", ln, re.I) and re.search(r"not eligible|ineligible|unavailable|not available", ln, re.I)]
    if rc_lines:
        view = remote_control.view(ctx.conn)
        on = sorted(c for c, v in view.items() if v["enabled"] is not False)
        if on:
            return Result("fail", f"Remote Control is not available but is enabled for {', '.join(on)}: "
                          f"{_first(' | '.join(rc_lines))}", "turn those categories' remote_control_* settings off, "
                          "or make the account eligible")
        return Result("warn", f"Remote Control is not available ({_first(' | '.join(rc_lines), 160)}); every category is off")
    return Result("warn", f"`claude doctor` printed something not clean that this check does not know: {_first(text, 240)}",
                  "extend hostcheck.check_doctor for this text")


def check_usage(ctx: Ctx) -> Result:
    """The usage cache is readable and fresh (the sampler refreshes it every 15 minutes)."""
    cache_fn: Callable[[], Any] = getattr(host, "usage_cache")
    cache = cache_fn()
    ms = cache.get("fetchedAtMs") if isinstance(cache, dict) else None
    if not isinstance(ms, (int, float)) or ms <= 0:
        return Result("fail", "the host's usage cache has no reading", "the usage sampler should have refreshed it: "
                      "run `claude -p /usage` on the host and look at the sampler's log")
    age = (time.time() * 1000 - ms) / 60000
    text = f"the usage cache was fetched {age:.0f} min ago"
    if age > USAGE_FAIL_MIN:
        return Result("fail", text, "the usage sampler is not refreshing it: look at its log")
    if age > USAGE_WARN_MIN:
        return Result("warn", text, "the sampler refreshes every 15 min: look at its log")
    return Result("ok", text)


def check_mcp(ctx: Ctx) -> Result:
    """The MCP server's stdio form (what `afclaude mcp` and the registrations run) starts and lists tools."""
    tools = mcp_tools([sys.executable, os.path.join(HERE, "mcp_server.py"), "stdio"], ctx.remaining())
    if not tools:
        return Result("fail", "the MCP server answered tools/list with no tools", "look at mcp_server.py's startup")
    return Result("ok", f"the MCP server (stdio) lists {len(tools)} tools")


def mcp_tools(argv: list[str], timeout: float) -> list[str]:
    """Start `argv` as an MCP server on stdio, do the initialize handshake and `tools/list` (newline-delimited
    JSON-RPC), kill it. -> the tool names. TimeoutExpired when it does not answer in `timeout` s; RuntimeError
    when it exits or answers an error."""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, cwd=HERE,
                                env=dict(os.environ))
        stdin, stdout = proc.stdin, proc.stdout
        assert stdin is not None and stdout is not None
        fd = stdout.fileno()
        buf = b""

        def send(msg: dict[str, Any]) -> None:
            stdin.write((json.dumps(msg) + "\n").encode())
            stdin.flush()

        def reply(want: int) -> dict[str, Any]:
            nonlocal buf
            while True:
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue            # not JSON-RPC (a stray log line): not ours
                    if isinstance(msg, dict) and msg.get("id") == want:
                        return msg
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                ready, _, _ = select.select([fd], [], [], min(left, 1.0))
                if ready:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        err.seek(0)
                        raise RuntimeError(f"the MCP server exited (rc {proc.poll()}): "
                                           f"{_first(err.read().decode(errors='replace'))}")
                    buf += chunk
        try:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "afclaude-hostcheck", "version": "1"}}})
            first = reply(1)
            if "error" in first:
                raise RuntimeError(f"initialize failed: {_first(json.dumps(first['error']))}")
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            second = reply(2)
            if "error" in second:
                raise RuntimeError(f"tools/list failed: {_first(json.dumps(second['error']))}")
            return [str(t.get("name")) for t in (second.get("result") or {}).get("tools") or []]
        finally:
            proc.kill()
            proc.wait()
            stdin.close()
            stdout.close()


def check_disk(ctx: Ctx) -> Result:
    """Free space of the data directory (here) and of the host's Claude and repo directories (the kit's df)."""
    warn, fail = float(ctx.setting("host_disk_warn_gb")) * 1e9, float(ctx.setting("host_disk_fail_gb")) * 1e9
    free = {"data directory": float(shutil.disk_usage(runner_state.data_dir()).free)}
    r = ctx.call(["df"])
    if r.returncode != 0:
        return Result("fail", f"`df` on the host failed (rc {r.returncode}): {_first(r.stderr or r.stdout)}", KIT_FIX)
    doc = json.loads(r.stdout)
    for key, label in (("claude_dir", "host Claude directory"), ("repo", "host repo directory")):
        free[label] = float(doc[key]["free_bytes"])
    text = ", ".join(f"{k} {_bytes_gb(v)} free" for k, v in free.items())
    low = [k for k, v in free.items() if v < fail]
    if low:
        return Result("fail", f"{text}; below the failure limit ({fail / 1e9:g} GB): {', '.join(low)}",
                      "free disk space; the limits are the settings host_disk_fail_gb / host_disk_warn_gb")
    low = [k for k, v in free.items() if v < warn]
    if low:
        return Result("warn", f"{text}; below the warning limit ({warn / 1e9:g} GB): {', '.join(low)}",
                      "free disk space soon")
    return Result("ok", text)


def check_clock(ctx: Ctx) -> Result:
    """The host's clock against this container's, around the call (warn > 5 s, fail > 60 s)."""
    t0 = time.time()
    r = ctx.call(["clock"])
    t1 = time.time()
    if r.returncode != 0:
        return Result("fail", f"`clock` on the host failed (rc {r.returncode}): {_first(r.stderr or r.stdout)}", KIT_FIX)
    drift = json.loads(r.stdout)["epoch_ms"] / 1000 - (t0 + t1) / 2
    text = f"the host's clock is {drift:+.1f} s from the container's"
    if abs(drift) > CLOCK_FAIL_S:
        return Result("fail", text, "fix time sync (chrony / systemd-timesyncd) on the host and of the container's host")
    if abs(drift) > CLOCK_WARN_S:
        return Result("warn", text, "check time sync on the host")
    return Result("ok", text)


# ------------------------------------------------------------------ working root and config dir (phase 5d X7)

KIT_REINSTALL = ("re-run the host kit installer on the host (docker/install_host_bridge.sh, D-121) with the --root and --data of "
                 "the install's host.json; on a new install `afclaude setup` prints the line")
LEGACY_FIX = "the move to a root chosen at setup (phase 5e) replaces it"


def _separate_in_use(ctx: Ctx) -> bool:
    """Do AFClaude's sessions run in their own config dir? A root is chosen, the mode is separate and the root is not the
    legacy one (an install that predates the setup runs in the owner's default dir)."""
    return (ctx.setting("working_root") is not None and ctx.setting("claude_config_mode") == workroot.MODE_SEPARATE
            and ctx.setting("working_root_origin") != workroot.ORIGIN_LEGACY)


def _setup_unfinished(ctx: Ctx) -> bool:
    return not setupstate.finished(actions.setup_state(ctx.conn))


def _missing_commands(ctx: Ctx, *commands: str) -> list[str]:
    have = set((ctx.kit or {}).get("commands") or [])
    return [c for c in commands if c not in have]


def _needs_reinstall(missing: list[str], what: str) -> Result:
    return Result("warn", f"{what}: needs the host bridge reinstall (the installed kit lacks {' and '.join(missing)})",
                  KIT_REINSTALL)


class _BudgetKit(claudehome.BridgeConfigKit):
    """claudehome's bridge kit, with every call it starts killed at the check's deadline (D-234: a hung call is a failed
    check, not a stuck run); `expired` says that happened."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.timers: list[threading.Timer] = []
        self.expired = False

    def _call(self, remote: list[str]) -> "subprocess.Popen[bytes]":
        left = self.ctx.remaining()
        proc = super()._call(remote)
        timer = threading.Timer(left, self._stop, (proc,))
        timer.daemon = True
        timer.start()
        self.timers.append(timer)
        return proc

    def _stop(self, proc: "subprocess.Popen[bytes]") -> None:
        self.expired = True
        proc.kill()


@contextmanager
def _budget_kit(ctx: Ctx) -> Iterator[_BudgetKit]:
    kit = _BudgetKit(ctx)
    try:
        yield kit
    except (export.ExportError, claudehome.ClaudeHomeError):
        if kit.expired:
            raise subprocess.TimeoutExpired("host check", ctx.budget) from None
        raise
    finally:
        for t in kit.timers:
            t.cancel()


def _kit_error(e: Exception, what: str) -> Result:
    """The kit refused or failed: a command the kit lacks is a warn, anything else a fail naming it (D-235)."""
    if isinstance(e, export.KitUnavailable):
        return Result("warn", f"{what}: {_first(str(e), 240)}", KIT_REINSTALL)
    return Result("fail", f"{what}: {_first(str(e), 400)}", f"see the message; `{claudehome.REAPPLY}` puts AFClaude's config "
                  "dir back, the host kit installer fixes host.json")


def _worst(parts: list[tuple[str, str]]) -> str:
    return "fail" if any(lv == "fail" for lv, _ in parts) else "warn" if any(lv == "warn" for lv, _ in parts) else "ok"


def _config_login(ctx: Ctx) -> Result:
    """AFClaude's own config dir is logged in (separate mode): `claude auth status` of that dir through the kit. While the
    setup is unfinished the login is simply not there yet: a warn, never the blocking fail."""
    unfinished = _setup_unfinished(ctx)
    bad = "warn" if unfinished else "fail"
    missing = _missing_commands(ctx, "claude-config")
    if missing:
        return _needs_reinstall(missing, "AFClaude's own Claude folder's login")
    try:
        with _budget_kit(ctx) as kit:
            place = claudehome.place(ctx.conn, kit)
            rc, text = kit.auth_status(place.config_id)
        if kit.expired:      # auth_status returns the killed call's rc -9 instead of raising: the budget ran out (D-234)
            raise subprocess.TimeoutExpired("host check", ctx.budget)
    except (export.ExportError, claudehome.ClaudeHomeError) as e:
        res = _kit_error(e, "AFClaude's own Claude folder's login can't be read")
        return Result("warn", res.detail, res.fix) if unfinished else res
    if rc == 124:
        return Result(bad, "`claude auth status` of AFClaude's own Claude folder stopped by the kit after its time limit",
                      "run it by hand on the host")
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    login = claudehome.login_line(place.config_dir)
    if not (isinstance(doc, dict) and "loggedIn" in doc):
        if rc == 1 and re.search(r"not logged in", text, re.I):
            doc = {"loggedIn": False}
        else:
            return Result(bad, f"`claude auth status` of AFClaude's own Claude folder gave no status (rc {rc}): {_first(text)}",
                          f"run `{login}` on the host")
    if not doc.get("loggedIn"):
        return Result(bad, f"AFClaude's own Claude folder ({place.config_dir}) is not logged in",
                      f"on the host: `{login}`" + (", then `afclaude setup`" if unfinished else ""),
                      login=None if unfinished else claude_auth.OWN)
    if doc.get("configDirectory") != place.config_dir:
        return Result(bad, f"`claude auth status` answered for {doc.get('configDirectory')!r}, not for {place.config_dir}",
                      "check the kit's host.json config_dirs entry")
    method = str(doc.get("authMethod") or "?")
    plan = f", {doc['subscriptionType']}" if doc.get("subscriptionType") else ""
    if method != "claude.ai":
        return Result("warn", f"AFClaude's own Claude folder is logged in with {method!r}{plan}, not a claude.ai subscription login",
                      f"on the host: `{login}`")
    return Result("ok", f"AFClaude's own Claude folder is logged in with claude.ai{plan}")


def check_owner_login(ctx: Ctx) -> Result:
    """The owner's default dir is logged in while owner_session_continuation is on (separate mode: the owner's approved
    stalled sessions are resumed there, D-320). A warn, never a fail: AFClaude's own sessions do not use it. In shared mode
    (and on an install that predates the setup) the logged_in check is this login."""
    if not _separate_in_use(ctx):
        return Result("ok", "AFClaude's sessions use the owner's default Claude folder: the logged_in check covers its login")
    if not ctx.setting("owner_session_continuation"):
        return Result("ok", "owner_session_continuation is off: the owner's default Claude folder's login is not needed")
    a = ctx.auth
    if a is None:
        return Result("skip", "the claude check did not answer")
    if not a.get("loggedIn"):
        return Result("warn", "the owner's default Claude folder is not logged in: the owner's approved stalled sessions "
                      "can't be resumed (owner_session_continuation is on)",
                      "log in on the host (`claude auth login`), or turn owner_session_continuation off")
    return Result("ok", "the owner's default Claude folder is logged in")


def check_machine(ctx: Ctx) -> Result:
    """This host has a machine user with a token (D-195; the setup's `later` answer leaves it open): a warn until it does."""
    if identity.machine_registered(ctx.conn):
        return Result("ok", "this host has a machine user")
    return Result("warn", "this host has no machine user yet: its own sessions act as the owner's `cli` until it is registered "
                  "(D-195)", "in a plain shell on the host, in AFClaude's checkout: `python3 tasks.py machine register-host`")


def check_working_root(ctx: Ctx) -> Result:
    """The working root (X1) as the host sees it. Settings: a root without its origin, the legacy root with a separate dir
    (actions.launch_plan's own refusals) are a fail; an unfinished setup is a warn. host.json lists the root (a fail
    otherwise: the kit refuses a cwd outside its roots); a root the setup chose is not an ancestor of the data folder or another
    root, nor the repo or inside it (the repo may lie in the root, D-396). The legacy origin warns until the move (5e). With the kit's `claude-export`: the root exists on the host
    (a fail otherwise) and has its CLAUDE.md (a warn). Not read: whether it is writable (the kit has no read-only answer for
    it; the config apply writes into it) and the trust mark (reading it would copy the account block into the container every
    hour; ka_resume.sh itself stops the launch when the mark cannot be written, kit 13, D-235)."""
    root, origin = ctx.setting("working_root"), ctx.setting("working_root_origin")
    if root is None:
        return Result("warn", "no working root is chosen yet: no session starts before the setup chose one (D-187)",
                      "run `afclaude setup` in the container")
    parts: list[tuple[str, str]] = []
    try:
        actions.launch_plan(ctx.conn, None, None)
    except workroot.SetupUnfinished as e:
        parts.append(("warn", _first(str(e), 200)))
    except workroot.WorkingRootError as e:
        parts.append(("fail", f"the settings do not add up: {_first(str(e), 300)}"))
    conf: dict[str, Any] = getattr(host, "host_config")(timeout=min(30.0, ctx.remaining()))
    roots = [r for r in (conf.get("roots") or []) if isinstance(r, str)]
    if root not in roots:
        parts.append(("fail", f"the host kit's host.json does not list the working root {root} among its roots {roots}"))
    elif origin != workroot.ORIGIN_LEGACY:
        try:
            workroot.check_ancestors(root, conf)
        except ValueError as e:
            parts.append(("fail", f"the working root {root} {_first(str(e), 300)}"))
    if origin == workroot.ORIGIN_LEGACY:
        parts.append(("warn", "this install still runs in the legacy working root (the shared workspace root and the owner's "
                      "default Claude folder)"))
    missing = _missing_commands(ctx, "claude-export")
    if root in roots and missing:
        parts.append(("warn", "whether the root exists on the host is not read: needs the host bridge reinstall (the "
                      f"installed kit lacks {' and '.join(missing)})"))
    elif root in roots:
        try:
            with _budget_kit(ctx) as kit:
                listing = kit.listing(export.Scope("root", str(roots.index(root))), ("CLAUDE.md",))
        except (export.ExportError, claudehome.ClaudeHomeError) as e:
            lv = _kit_error(e, "the working root can't be listed on the host")
            parts.append((lv.status, lv.detail))
        else:
            if not any(f.path == "CLAUDE.md" for f in listing.files()):
                parts.append(("warn", f"the working root {listing.base} has no CLAUDE.md"))
    status = _worst(parts)
    if status == "ok":
        return Result("ok", f"working root {root} ({origin}): the settings add up, host.json lists it, it exists on the host")
    fix = []
    if any("legacy" in t for _, t in parts):
        fix.append(LEGACY_FIX)
    if any("reinstall" in t for _, t in parts):
        fix.append(KIT_REINSTALL)
    if any("host.json" in t or "must not" in t for lv, t in parts if lv == "fail"):
        fix.append("fix host.json with the installer on the host (D-338) or choose another root")
    if any("setup" in t for _, t in parts):
        fix.append("run `afclaude setup`")
    return Result(status, "; ".join(t for _, t in parts), "; ".join(fix))


def check_claude_config(ctx: Ctx) -> Result:
    """AFClaude's own config dir (separate mode): every file the setup applied is there with its checksum (missing = fail,
    edited by hand = warn), each guard hook's copy against the owner's current original (D-296: a changed or gone original is
    a warn, the owner re-copies), the templates as applied, cleanupPeriodDays set (claudehome.check, read through the kit), and
    host.json still lists the dir. Shared mode and the legacy root have no such dir (ok); an unfinished setup is a warn."""
    if ctx.setting("working_root") is None:
        return Result("warn", "no working root is chosen yet: AFClaude's own Claude folder is made by the setup",
                      "run `afclaude setup` in the container")
    if not _separate_in_use(ctx):
        return Result("ok", "AFClaude's sessions use the owner's default Claude folder (shared mode or the legacy root): "
                      "there is no folder of its own to check")
    if actions.claude_config_record(ctx.conn) is None and _setup_unfinished(ctx):
        return Result("warn", "the setup is not finished: AFClaude's own Claude folder is not provisioned yet",
                      "run `afclaude setup` in the container")
    missing = _missing_commands(ctx, *claudehome.KIT_COMMANDS)
    if missing:
        return _needs_reinstall(missing, "AFClaude's own Claude folder can't be read")
    try:
        with _budget_kit(ctx) as kit:
            claudehome.place(ctx.conn, kit)
            findings = claudehome.check(ctx.conn, kit)
    except (export.ExportError, claudehome.ClaudeHomeError) as e:
        return _kit_error(e, "AFClaude's own Claude folder can't be checked")
    status = _worst([(f.level, f.text) for f in findings])
    bad = [f for f in findings if f.level != "ok"]
    if not bad:
        return Result("ok", f"AFClaude's own Claude folder matches what the setup applied ({len(findings)} items, the guard "
                      "hooks match the owner's originals)")
    return Result(status, "; ".join(f.text for f in bad)[:600],
                  f"`{claudehome.REAPPLY}` between runs puts the files back and copies the owner's current hooks again")


def check_e2e(ctx: Ctx) -> Result:
    """On demand: a Haiku session in the tmux session afc-check-e2e: start it (ka_resume.sh --new), wait for its
    reply to a prompt with a computed answer, kill it. The session is killed in every case (a kill gets its own
    short budget) and a session that is still there afterwards is a fail. Refused while the setup is unfinished, except
    as the post-restore validation's item 7 (ctx.for_validation)."""
    try:        # a launch like any other: in the working root, with AFClaude's config dir (phase 5d X1)
        place = actions.launch_plan(ctx.conn, None, None,       # cwd: the working root itself
                                    for_validation=ctx.for_validation)
    except workroot.WorkingRootError as e:
        fix = ("run `afclaude setup` in the container to finish the setup" if isinstance(e, workroot.SetupUnfinished)
               else "choose the working root: `afclaude setup` in the container (an install that predates the setup: "
                    "the install.legacy_root step)")
        return Result("fail", f"no session can start: {e}", fix)
    return haiku_turn(ctx, str(uuid.uuid4()), place.cwd, place.config_arg, new=True)


def check_prompt(a: int, b: int) -> str:
    """haiku_turn's prompt: a reply with a computed answer (the typed prompt alone does not hold it)."""
    return (f"{owner_words.HOST_CHECK_PREFIX} Reply with exactly the text AFC- followed directly by the sum of "
            f"{a} and {b}, and nothing else.")


def haiku_turn(ctx: Ctx, session_id: str, cwd: str, config_arg: Optional[str], *, new: bool, no_tools: bool = False) -> Result:
    """One Haiku turn in the tmux session afc-check-e2e (check_e2e's body; X6's `--resume-turn` calls it with `new=False` for a
    restored task-manager's session id): start it in `cwd` with the config dir `config_arg` (ka_resume.sh; `new` = a fresh
    session, else `--resume`; `no_tools`: `ka_resume.sh --no-tools`, no tool and no MCP server for the turn, so a resumed
    session's own project settings cannot let it act), wait for its reply to a prompt with a computed answer, kill it. Killed in every case (a kill
    gets its own short budget); a session still there afterwards is a fail."""
    import random
    name = E2E_TMUX
    a, b = random.randint(100, 499), random.randint(100, 499)
    want = re.compile(rf"AFC-{a + b}\b")
    msg = check_prompt(a, b)

    def has() -> bool:
        r = ctx.call(["tmux", "has-session", "-t", "=" + name])
        if r.returncode not in (0, 1):
            raise RuntimeError(f"tmux has-session failed (rc {r.returncode}): {_first(r.stderr or r.stdout)}")
        return r.returncode == 0

    def kill() -> None:
        ctx.call(["tmux", "kill-session", "-t", "=" + name])

    if has():
        kill()      # a leftover of an interrupted check (the name is reserved: names.RESERVED)
    repo: Callable[[], str] = getattr(host, "repo_dir")
    res: Optional[Result] = None
    where = ["--cwd", cwd] + (["--config-dir", config_arg] if config_arg else [])
    try:
        started = ctx.call([os.path.join(repo(), "ka_resume.sh"), "--session", session_id, "--tmux", name,
                            "--message", msg, *(["--new"] if new else []), "--model", "haiku", "--effort", "low",
                            "--no-remote-control", *(["--no-tools"] if no_tools else []), *where])
        if started.returncode != 0:
            res = Result("fail", f"ka_resume.sh did not start the session (rc {started.returncode}): "
                         f"{_first(started.stderr or started.stdout)}", "run the same by hand on the host")
        limit = time.monotonic() + E2E_WAIT
        while res is None:
            cap = ctx.call(["tmux", "capture-pane", "-e", "-p", "-t", f"={name}:"])
            if cap.returncode == 0 and want.search(cap.stdout or ""):
                res = Result("ok", "a Haiku session started in tmux, replied and was killed")
            elif cap.returncode == 0 and TOO_BIG.search(cap.stdout or ""):      # a resumed context Haiku cannot take is a failure, not a wait
                res = Result("fail", f"the session's context is too big for Haiku: {_first(cap.stdout or '', 200)}",
                             "the --resume turn needs a context the model can take: check the transcript's size")
            elif cap.returncode != 0 and not has():
                res = Result("fail", "the e2e session ended before it replied", "start `claude` on the host by hand in "
                             "the working root: it may ask for trust or a login")
            elif time.monotonic() >= limit:
                res = Result("fail", f"no reply within {E2E_WAIT:g} s: {_first(cap.stdout or '', 200)}",
                             "start `claude` on the host by hand in the working root: it may ask for trust or a login")
            else:
                time.sleep(min(E2E_POLL, max(0.0, limit - time.monotonic())))
    finally:
        ctx.deadline = time.monotonic() + 30
        kill()
    if has():
        return Result("fail", f"the tmux session {name} is still there after the kill", "kill it on the host: "
                      f"`tmux kill-session -t ={name}`")
    return res


def own_login_works() -> tuple[Optional[bool], str]:
    """D-685: whether AFClaude's own Claude folder is signed in, by one real Haiku turn there without tools (haiku_turn):
    `claude auth status` only says that a login is stored. -> (True: it is (a turn a usage limit turned away was signed in
    too), or no session uses that folder any more; False: refused for the login; None: the turn failed for something else
    and proves nothing; what happened). Never raises: a host fault is the hourly checks' to report."""
    import keepalive     # late: it imports this module
    sid, begun = str(uuid.uuid4()), datetime.now(timezone.utc)
    try:
        conn = store.connect()
        try:
            place = actions.launch_plan(conn, None, None)
            if not place.config_arg:
                return True, "no session uses a Claude folder of AFClaude's own any more"
            ctx = Ctx(conn=conn, budget=PROBE_BUDGET, deadline=time.monotonic() + PROBE_BUDGET)
            res = haiku_turn(ctx, sid, place.cwd, place.config_arg, new=True, no_tools=True)
        finally:
            conn.close()
        if res.status == "ok":
            return True, res.detail
        path = getattr(keepalive, "transcript_path")(sid)            # keepalive.py is untyped
        refused: Optional[str] = getattr(keepalive, "login_refusal")(path, begun)
        if refused:
            return False, refused
        limit = getattr(keepalive, "stall_info")(getattr(keepalive, "last_turn_message")(path)) if path else None
        if limit:
            return True, f"signed in, but turned away by a usage limit: {_first(str(limit['text']), 200)}"
    except Exception as e:  # noqa: BLE001 - see above
        return None, f"the probe could not run ({type(e).__name__}: {_first(str(e), 200)})"
    return None, res.detail


CHECKS: tuple[Check, ...] = (
    Check("bridge", True, 40, check_bridge),
    Check("kit", True, 70, check_kit),
    Check("tmux", True, 45, check_tmux),
    Check("claude", True, 70, check_claude),
    Check("logged_in", True, 40, check_logged_in),
    Check("mcp", True, 60, check_mcp),
    Check("claude_version", False, 70, check_claude_version),
    Check("doctor", False, 5, check_doctor),
    Check("usage", False, 40, check_usage),
    Check("disk", False, 40, check_disk),
    Check("clock", False, 20, check_clock),
    Check("owner_login", False, 5, check_owner_login),
    Check("machine", False, 5, check_machine),
    Check("memory", False, 30, check_memory),
    Check("working_root", False, 60, check_working_root),
    Check("claude_config", False, 120, check_claude_config),
    Check("e2e", False, 300, check_e2e, scheduled=False),
)
BY_NAME = {c.name: c for c in CHECKS}
# the worst case of one run, every check at its budget (the runner's outer timeout must exceed it: runner_jobs
# TICK_CONSTANTS, test_runner) and of the pre-start subset (runner_jobs.window_start_inner)
RUN_WORST_CASE = float(sum(c.budget for c in CHECKS if c.scheduled))
PRE_START_WORST_CASE = float(sum(c.budget for c in CHECKS if c.blocking))


# ------------------------------------------------------------------ running them

def execute(check: Check, ctx: Ctx) -> Outcome:
    """One check within its budget; a timeout or an exception is a fail naming it."""
    start = time.monotonic()
    ctx.budget = check.budget
    ctx.deadline = start + check.budget
    try:
        res = check.fn(ctx)
    except subprocess.TimeoutExpired as e:
        res = Result("fail", f"no answer within {check.budget:g} s ({_first(str(e), 160)})",
                     "a hung host call is an error (D-234): look at the host and the bridge")
    except HOST_KIT_ERROR as e:
        res = Result("fail", _first(str(e), 500), KIT_FIX_NEWER if isinstance(e, HOST_KIT_TOO_NEW) else KIT_FIX)
    except Exception as e:   # noqa: BLE001 - a crashing check is a failing check, not a silent one (D-235)
        res = Result("fail", f"the check itself raised {type(e).__name__}: {_first(str(e), 400)}",
                     "a bug in hostcheck.py or an unexpected host answer: fix the check")
    ms = int((time.monotonic() - start) * 1000)
    kit_version = res.kit_version or (str(ctx.kit["kit_version"]) if ctx.kit else None)
    seen = ctx.seen if check.name == "kit" else None
    return Outcome(check.name, check.blocking, res.status, res.detail, res.fix, ms, kit_version, res.login, seen)


def run_checks(conn: Any, names: Optional[list[str]] = None, *, blocking_only: bool = False,
               for_validation: bool = False) -> list[Outcome]:
    """The checks in order (all scheduled ones; `names`: those, in the table's order, e2e only when named;
    blocking_only: the pre-start subset). A failed bridge or kit (also: no kit installed) skips the rest. Named checks
    pass the same gates: the bridge check runs before any of them, the kit check before any but the bridge (so
    `host check tmux` with a failed kit check is a skip, not a fail). `for_validation`: set by
    validate_restore's item 7 only (actions.launch_plan)."""
    chosen = [c for c in CHECKS if (c.name in names if names else c.scheduled) and (c.blocking or not blocking_only)]
    if chosen:
        gates = ["bridge"] + (["kit"] if any(c.name != "bridge" for c in chosen) else [])
        chosen += [BY_NAME[g] for g in gates if BY_NAME[g] not in chosen]
    ctx = Ctx(conn=conn, for_validation=for_validation)
    out: list[Outcome] = []
    for c in CHECKS:
        if c not in chosen:
            continue
        if ctx.gate is not None and not (c.name == "memory" and _no_server_part()):
            out.append(Outcome(c.name, c.blocking, "skip", f"not run: {ctx.gate}", "", 0, None))
            continue
        o = execute(c, ctx)
        out.append(o)
        if c.name in ("bridge", "kit") and o.status == "fail":
            ctx.gate = f"the {c.name} check failed"
    return out


def _no_server_part() -> bool:
    """Kubernetes: there is no server part, and the memory check says so also when the bridge checks failed (D-696)."""
    import host_renew
    return host_renew.platform() == "kubernetes"


def summary(results: list[Outcome], what: str = "all") -> str:
    counts = {s: [o.name for o in results if o.status == s] for s in STATUSES}
    parts = [f"{len(v)} {s}" + (f" ({', '.join(v)})" if v and s != "ok" else "") for s, v in counts.items() if v]
    return f"host checks ({what}): " + (", ".join(parts) or "none run")


def _log(conn: Any, results: list[Outcome], what: str, actor: str, via: str) -> str:
    """The run's one app_log line (level by the worst status); returns the line."""
    worst = "error" if any(o.status == "fail" for o in results) else "warn" if any(o.status == "warn" for o in results) else "info"
    now = datetime.now(BERLIN)
    line = f"[{now:%Y-%m-%d %H:%M:%S %Z}] {summary(results, what)}"
    actions.app_log_append(conn, COMPONENT, [(store.now_iso(), worst, line)], actor=actor, via=via)
    return line


def record(conn: Any, results: list[Outcome], *, actor: str = ACTOR, via: str = "runner",
           what: str = "all") -> dict[str, Optional[str]]:
    """Store the results (actions.hostcheck_put) and write the run's app_log line. -> {name: when its current
    episode was alerted (None: not yet)}."""
    alerted = actions.hostcheck_put(conn, [
        {"name": o.name, "status": o.status, "detail": o.detail, "fix": o.fix, "duration_ms": o.duration_ms,
         "kit_version": o.kit_version, "blocking": o.blocking} for o in results], actor=actor, via=via)
    _log(conn, results, what, actor, via)
    _note_kit(conn, results)
    return alerted


def _note_kit(conn: Any, results: list[Outcome]) -> None:
    """What the bridge and kit checks found, kept for the Server page (host_renew.note)."""
    import host_renew
    by = {o.name: o for o in results}
    bridge, kit = by.get("bridge"), by.get("kit")
    if bridge is not None and bridge.status == "fail":
        host_renew.note(conn, None, bridge.detail)
    elif kit is not None and kit.status != "skip":
        host_renew.note(conn, kit.seen, kit.detail if kit.status == "fail" else None)


def report_failures(conn: Any, results: list[Outcome], alerted: dict[str, Optional[str]],
                    fail: Optional[Callable[..., Any]] = None) -> list[str]:
    """Alert for each fail (module doc): a blocking one is failstop.fail (alert + pause; failstop alerts once
    per pause), another one an alert without a pause once per episode: while its row's episode is not marked
    alerted (record's answer), then marked (actions.hostcheck_alerted), whoever recorded the fail first (a manual
    `host check` records without alerting). An expired login is stored and told as that (module doc). -> the names
    reported."""
    fail = fail or failstop.fail
    reported: list[str] = []
    marked: list[str] = []
    for o in results:
        if o.status != "fail":
            continue
        detail = o.detail + (f"\nFix: {o.fix}" if o.fix else "")
        if o.login is not None:
            claude_auth.record_expired("host check", o.detail, place=o.login)
            fail(COMPONENT, claude_auth.SUBJECT, detail)
        elif o.blocking:
            fail(COMPONENT, f"host check {o.name} failed", detail)
        elif alerted.get(o.name) is None:
            fail(COMPONENT, f"host check {o.name} failed", detail, pause=False)
            marked.append(o.name)
        else:
            continue
        reported.append(o.name)
    if marked:
        actions.hostcheck_alerted(conn, marked, actor=ACTOR, via="runner")
    return reported


def run_job(conn: Any) -> str:
    """The hourly runner job: every scheduled check, recorded, failures reported. -> the run's one-line note."""
    results = run_checks(conn)
    alerted = record(conn, results)
    report_failures(conn, results, alerted)
    return summary(results)


UNRECORDED = "the results could not be recorded"   # in run_pre_start's reason: the database failed too


def run_pre_start(conn: Any) -> Optional[str]:
    """Right before a session-window start (keepalive.window_start_pass): the blocking checks, recorded. A fail of
    one is reported (failstop: alert + pause) and the start must not go on: -> its reason; claude_auth.WAITS when
    nothing but the login failed and it has expired (D-685: no pause, the caller waits). None = go on. No host kit
    installed is a fail of the kit check.

    A database error recording the results (store.DBError / sqlite3.Error; the DB error path has retried, reported
    and alerted it) is raised when every check passed: only the DB failed, the caller postpones like a DB pause
    (D-202). With a blocking fail it does not hide the fail (K6 review L5): the fail is reported all the same
    (failstop alerts; its pause write fails too and its alert says so) and the reason is returned, so this start
    is held (D-235: a failed host is an error to fix, not a database blip to retry every few minutes). Nothing
    is paused then: once the database heals, other runners may act on the failing host until the hourly
    host_check job records the fail and pauses (at most an hour later)."""
    results = run_checks(conn, blocking_only=True)
    bad = [o for o in results if o.status == "fail"]
    unrecorded = ""
    try:
        alerted = record(conn, results, what="before a window start")
    except (store.DBError, sqlite3.Error) as e:
        if not bad:
            raise
        alerted = {}       # blocking fails only (blocking_only): report_failures writes nothing else
        unrecorded = f" [{UNRECORDED}: {type(e).__name__}: {_first(str(e), 120)}]"
    if not bad:
        return None
    report_failures(conn, results, alerted)
    if not unrecorded and all(o.login is not None for o in bad) and claude_auth.is_expired():
        return claude_auth.WAITS
    return ("; ".join(f"{o.name}: {o.detail}" for o in bad)[:600 - len(unrecorded)] + unrecorded)


# keepalive.host_checks_before_start calls it by this name: testenv replaces it, so no window start in a test
# runs the checks over a real bridge; the tests of the checks call run_pre_start
pre_start = run_pre_start


# ------------------------------------------------------------------ CLI

# compose.services.yml names these services in AFCLAUDE_SERVICE: they see no bridge key (D-339), so a check run
# there would only record a failure of the container, not of the host
NO_BRIDGE_SERVICES = claudehome.NO_BRIDGE_SERVICES

def render(rows: list[dict[str, Any]]) -> str:
    out = []
    for r in rows:
        out.append(f"{r['status'].upper():<5} {r['name']:<15} {r['detail']}")
        if r["status"] in ("fail", "warn") and r["fix"]:
            out.append(f"      fix: {r['fix']}")
    return "\n".join(out)


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["status"] and len(args) == 1:
        conn = store.connect()
        try:
            rows = store.host_check_rows(conn)
        finally:
            conn.close()
        order = {c.name: i for i, c in enumerate(CHECKS)}
        rows.sort(key=lambda r: order.get(r["name"], 99))
        print(render(rows) or "no host check has run yet")
        return 0
    if args == ["renew"]:
        import tasks
        run: Callable[[list[str]], Any] = getattr(tasks, "main")
        return int(run(["host", "renew"]) or 0)
    if args[:1] != ["check"]:
        print("usage: hostcheck.py check [name ...] [--blocking] | status | renew   "
              f"(names: {', '.join(c.name for c in CHECKS)})", file=sys.stderr)
        return 2
    service = os.environ.get("AFCLAUDE_SERVICE")
    if service in NO_BRIDGE_SERVICES:
        print(f"host check: the {service} container has no host bridge: run it in the runner container, on the host "
              "`docker exec afclaude-runner afclaude host check` (nothing was checked or recorded)", file=sys.stderr)
        return 2
    blocking = "--blocking" in args
    names = [a for a in args[1:] if a != "--blocking"]
    unknown = [n for n in names if n not in BY_NAME]
    if unknown:
        print(f"hostcheck: unknown check {', '.join(unknown)} (names: {', '.join(c.name for c in CHECKS)})", file=sys.stderr)
        return 2
    conn = store.connect()
    try:
        results = run_checks(conn, names or None, blocking_only=blocking)
        # a manual run records what it saw (so a fixed check is green on the page at once) but pauses nothing:
        # the person running it is looking at the answer
        record(conn, results, actor=CLI_ACTOR, via="cli", what=" ".join(names) or "all")
    finally:
        conn.close()
    print(render([{"status": o.status, "name": o.name, "detail": o.detail, "fix": o.fix} for o in results]))
    return 1 if any(o.status == "fail" for o in results) else 0


if __name__ == "__main__":
    sys.exit(main())
