#!/usr/bin/env python3
"""THE AFClaude deploy command (D-257; the 21.10. incident).

`docker compose -f docker/compose.yml up -d --build` replaces the container outright: the
old one is torn down while it may still have an SSH-bridge call in flight (host.run_on_host;
usage_sampler.py's /usage refresh, keepalive.py's checks, ...). The bridge has no pty and no
server-side ClientAliveInterval (docker/install_host_bridge.sh), so killing the container
does not reliably end the matching host_exec.py/claude process on the host: on 21.10. a
rebuild cut a sampler /usage read, and every bridge /usage read afterwards (keepalive, the
next sampler run) kept returning the old cache for ~16 min -- fail_stop paused automation
(D-234/D-235) until an unrelated manual `claude -p /usage` on the host happened to get
through. `runner.py drain` only holds new session runs (ka_resume.sh); it does not touch the
cron-triggered sampler / usage-review / keepalive reads (RUNNER_OWNS is still empty, phase3a
S1). This script is the other half: drain, then wait for the container's own processes to go
quiet, so a rebuild never starts while one of these is in flight.

    python3 tools/deploy.py [--max-wait-drain MIN] [--max-wait-clear MIN] [--max-wait-healthy MIN] [--force] [--back]

Phase 5b K4, two layouts (D-339), chosen by AFCLAUDE_LAYOUT (environment, else docker/.env):
  single (the default until the K7 cut-over): the one container `afclaude`, docker/compose.yml, exactly the deploy
    below (drain, quiet wait, start guard, rebuild); no data-directory or health checks of its own.
  services: three services (afclaude-runner, afclaude-mcp, afclaude-web) from one image, docker/compose.services.yml;
    K7 flips docker/.env to it. Everything below is about the runner (the only one with host calls in flight);
    the other two are stateless and are recreated with it. Refused first: AFCLAUDE_DATA (environment, else
    docker/.env) not set or not a directory with the database (the drain must talk to the DB the containers
    mount); the old single container `afclaude` still running (one runner per data directory: stop it first,
    the cut-over's job, K7). Optional compose overrides come from AFCLAUDE_COMPOSE_OVERRIDES (environment, else
    docker/.env): file names in docker/, comma-separated (compose.host-mounts.yml, compose.subnet.yml). After the
    recreate the script waits for all three health checks (a bounded wait; an unhealthy or exited service fails
    the deploy with its last health output, alerted). afclaude-mcp is in the compose profile `mcp` (K5 part 2a): it
    is neither started nor waited for unless COMPOSE_PROFILES (environment, else docker/.env) names `mcp`.

Exit 1 too (also with --force) when the host has less than 4 GB of memory available (check_build_memory, D-659):
before the drain, and again right before the build.
Steps: 0) refuse within START_GUARD (30 min) before or after a scheduled session-window start
(schedule.py): from phase 3a S5 on, a restart during a start is an alert + pause (D-257), and a
start missed by the restart gap is one too; the refusal prints the next safe time.
1) `runner.py drain()` (existing; a cut-over's first start of a container-written database has no runner container yet: nothing to drain). 2) poll `docker top` for a sampler / usage-review /
unittest / claude process (any bridge call, including a plain usage read) still running in
the runner container, bounded wait. 3) `docker compose -f docker/compose.yml up -d --build` (services: compose.services.yml and its overrides; without the mcp profile an old afclaude-mcp container is then stopped and removed, `drop_stale_mcp`) with
AFCLAUDE_CODE_VERSION=$(git rev-parse --short HEAD) (as README and the AFClaude project's deploy_rule
say to run it; the image has no .git, so without this the build commit is unknown).
Exit 1 (no rebuild, nothing drained, even with --force) when the layout's compose file uses the host kit's bridge
key and the installed kit (its own kit-version answer, run on this host as sshd runs it) has another version or
other kit files than the code being deployed (check_host_kit; the owner re-runs the install first), and when AFCLAUDE_SCHEDULER (the environment,
else docker/.env, else compose's default off) is neither runner nor off: phase 3a S9 removed `on` and
`legacy`, and the new entrypoint would only alert and idle. Exit 1 (no rebuild) inside the start guard (checked before the drain and again before the
rebuild) or if draining or clearing timed out; an aborted deploy lifts its drain again. 4) wait for the three
health checks (exit 1 if one is unhealthy or the wait ran out; the new runner's boot lifts the drain).
--force rebuilds anyway, printing what was still running.
5) clean up (D-354), only after a successful rebuild (the single layout: the compose up; services: all health
checks passed): `docker image prune -f` (dangling images only, no -a: an image any container uses or that carries a tag is
never touched) and `docker builder prune -f --filter until=48h` (build cache not used for two days; recent cache
stays so the next rebuild is fast). No volumes, no containers, no data: the docker host also serves other projects.
A prune that fails is an alert and printed, but the deploy that already succeeded keeps its exit status.

The host part (the host kit) is renewed by this command (D-692, docs/host_part_update_plan.md sections 2 and 5), through
docker/install_host_bridge.sh; without a newer kit in the code nothing of this happens:
- installed kit older but still accepted by the new code (host.OLD_KITS): after the health checks (single layout: after the
  compose up) `--renew VERSION FINGERPRINT` with the files of the commit, then `afclaude host check kit` in the runner. A
  failure is exit 1 and an alert that says what runs now and the line that repairs it; nothing is tried again.
- installed kit older than OLD_KITS: drain, stop the runner, renew, then build. The build or the health checks fail: the
  link goes back (`--undo`) and the old runner starts again from its image.
- `--back`, run from an older checkout: the same order with the installer's `--back`.
A kit that needs a new host.json or bridge key is refused by the installer, and the full install line is printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import runner  # noqa: E402  (drain)
import host  # noqa: E402  (the kit files and HOST_KIT_VERSION of the code being deployed)
import schedule  # noqa: E402
import store  # noqa: E402
import afclaude_config  # noqa: E402
import identity  # noqa: E402

NAME = "afclaude"                              # the container name prefix (AFCLAUDE_NAME, services layout), and the single container
SERVICES = ("runner", "mcp", "web")           # container names: <prefix>-<service>
MCP_PROFILE = "mcp"                           # compose profile of the afclaude-mcp service (compose.services.yml)
CONTAINER = NAME                              # the single layout's container (its name is fixed in compose.yml)
LAYOUTS = ("single", "services")
DEFAULT_LAYOUT = "single"                     # until K7 flips it (D-339)
COMPOSE_FILE = os.path.join(HERE, "docker", "compose.yml")                  # the single layout
COMPOSE_SERVICES = os.path.join(HERE, "docker", "compose.services.yml")     # the three services
ENV_FILE = os.path.join(HERE, "docker", ".env")      # compose's own: the scheduler mode the rebuild gets
SCHEDULER_MODES = ("runner", "off")
CLEAR_POLL = 5.0                              # seconds between docker-top polls
DEFAULT_CLEAR_WAIT = timedelta(minutes=10)
START_GUARD = timedelta(minutes=30)           # no rebuild this close to a session-window start
DEFAULT_HEALTHY_WAIT = timedelta(minutes=6)   # runner start_period 120 s + a check every 60 s, with slack
HEALTH_POLL = 5.0
MEMINFO = "/proc/meminfo"
BUILD_MIN_AVAILABLE_KB = 4 * 1024 * 1024      # no image build with less memory free on the host (D-659)
PRUNE_LIMIT = 300                             # seconds for one prune command
BUILD_CACHE_KEEP = "48h"                      # build cache last used longer ago than this is removed (D-354)
# The cleanup after a successful rebuild (D-354): never -a / --all, never volumes, containers or networks.
PRUNE_COMMANDS = (("docker", "image", "prune", "-f"),
                  ("docker", "builder", "prune", "-f", "--filter", f"until={BUILD_CACHE_KEEP}"))
DB_NAME = "afclaude.db"

# Any of these in one of the container's own process lines means a bridge call (or a plain
# usage read: it still goes out as `claude -p ... /usage`) that a rebuild must not cut off
# (D-257, the 21.10. incident). Word-boundary \bclaude\b: "afclaude"/"AFCLAUDE_*" never match
# (no boundary before "claude" inside that word).
# (phase 5c B3: the daily backup's child too: a rebuild would kill it half-way and leave its work files behind)
WATCH_RE = re.compile(r"usage_sampler\.py|usage_review\.py|runner_jobs\.py backup\b|\bunittest\b|\bclaude\b")


def container_processes(container: str = CONTAINER,
                        run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run
                        ) -> List[str]:
    """The container's own process lines (one per running process), via `docker top` (reads
    /proc directly -- works even though the image is read_only and has no ps of its own).
    [] if the container is not running or `docker top` fails (nothing to wait for)."""
    try:
        r = run(["docker", "top", container, "-eo", "pid,args"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    lines = r.stdout.splitlines()
    return lines[1:] if lines else []   # docker top always prints a "PID COMMAND" header


def busy(lines: List[str]) -> List[str]:
    """The lines (of container_processes()) that must finish before a rebuild (WATCH_RE)."""
    return [l for l in lines if WATCH_RE.search(l)]


def wait_clear(max_wait: timedelta, *, poll: float = CLEAR_POLL,
              lister: Callable[[], List[str]] = container_processes,
              sleep: Callable[[float], object] = time.sleep,
              clock: Callable[[], float] = time.monotonic,
              out: Callable[[str], object] = print) -> bool:
    """Wait until the container has no sampler / usage-review / unittest / claude process
    running (busy()). -> True cleared (safe to rebuild now), False timed out (the caller
    must not deploy)."""
    deadline = clock() + max_wait.total_seconds()
    while True:
        still = busy(lister())
        if not still:
            out("container clear: no sampler/usage-review/unittest/claude process running")
            return True
        if clock() >= deadline:
            out(f"NOT clear after {max_wait.total_seconds() / 60:.0f} min, still running: "
               + "; ".join(still) + "; do not deploy now")
            return False
        sleep(poll)


def start_guard(now: datetime, cfg: schedule.Config,
                guard: timedelta = START_GUARD) -> Tuple[Optional[datetime], datetime]:
    """-> (the session-window start within `guard` before or after `now`, or None; the next
    safe time: `now` itself when none is that close, else the first time at least `guard`
    after every start that close, chained if the next start is near too). A start exactly
    `guard` away is safe. Both UTC."""
    t = now.astimezone(timezone.utc)
    near: Optional[datetime] = None
    while True:
        close = [s for s, _ in schedule.session_slots(t - guard, t + guard, cfg)]
        if not close:
            return near, t
        near = near or close[0]
        t = close[-1] + guard


def check_build_memory(path: str = MEMINFO) -> bool:
    """False (refused, printed) when the host has less than 4 GB of memory available: the image build runs inside dockerd,
    where no limit of ours reaches it (D-659). An unreadable value refuses too (D-235)."""
    try:
        with open(path, encoding="ascii") as fh:
            found = re.search(r"(?m)^MemAvailable:\s+(\d+) kB$", fh.read())
        if found is None:
            raise ValueError("no MemAvailable line")
    except (OSError, ValueError) as e:
        print(f"deploy refused: the host's free memory could not be read from {path} ({e}).")
        return False
    free = int(found.group(1))
    if free >= BUILD_MIN_AVAILABLE_KB:
        return True
    print(f"deploy refused: the host has only {free / 1024 / 1024:.1f} GB of memory available and a build needs "
          f"{BUILD_MIN_AVAILABLE_KB / 1024 / 1024:.0f} GB: end what is using it (or wait), then run the deploy again.")
    return False


def check_start_guard(force: bool, now: Optional[datetime] = None,
                      cfg: Optional[schedule.Config] = None,
                      out: Callable[[str], object] = print) -> bool:
    """True = rebuild now is fine (no session-window start within START_GUARD, or --force,
    which only prints the warning); False = refused, the next safe time printed."""
    c = cfg if cfg is not None else schedule.load()
    near, safe = start_guard(now or datetime.now(timezone.utc), c)
    if near is None:
        return True
    msg = (f"a session-window start is at {near.astimezone(c.zone):%Y-%m-%d %H:%M %Z}: no rebuild "
           f"within {START_GUARD.total_seconds() / 60:.0f} min of it (a restart during a start alerts "
           f"+ pauses, D-257); next safe time {safe.astimezone(c.zone):%Y-%m-%d %H:%M %Z}")
    if force:
        out(f"--force: {msg}; deploying anyway")
        return True
    out(f"deploy refused: {msg}; rerun with --force to rebuild anyway")
    return False


def container_writes(conn: Any) -> bool:
    """The database says only the container writes it (meta.writers=container, K5 part 2b): the host's own
    store connection refuses writes then, so the drain goes through the container."""
    return store.writers_mark(conn) == store.WRITERS_CONTAINER


def runner_container(lay: str) -> str:
    """The container whose `afclaude runner ...` the deploy talks to (it holds the database's writes)."""
    return CONTAINER if lay == "single" else f"{name_prefix()}-runner"


EXEC_MARGIN = timedelta(minutes=2)      # docker exec's own start-up and the runner's state writes, on top of a wait
UNDRAIN_EXEC_LIMIT = timedelta(minutes=2)


def container_runner(container: str, *args: str, limit: Optional[timedelta] = None,
                     run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None) -> int:
    """`docker exec <container> afclaude runner <args>`, its output passed through. -> its exit code. limit: a hung
    exec must not hang the deploy past the start guard (D-234): after it the docker client is killed, an alert is
    raised and 124 is returned (what a timeout is, by convention) so the caller aborts. run: the one place the docker
    call goes through (default subprocess.run; tools/cutover_5b.py and the tests pass their own)."""
    try:
        return int((run or subprocess.run)(["docker", "exec", container, "afclaude", "runner", *args],
                                           timeout=None if limit is None else limit.total_seconds()).returncode)
    except subprocess.TimeoutExpired:
        alert("deploy: a container runner command timed out",
              f"`afclaude runner {' '.join(args)}` in {container} did not finish within "
              f"{limit.total_seconds() / 60 if limit else 0:.0f} min: the deploy is aborted. Check the container "
              "(docker ps, docker logs); a drain may still be held (afclaude runner undrain) until it expires")
        return 124


def container_exists(name: str, run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None) -> bool:
    """Is there a container called `name`, running or not? False only when docker lists none; RuntimeError when docker
    fails or times out (never read as "no such container", D-235)."""
    argv = ["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"]
    try:
        r = (run or subprocess.run)(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{' '.join(argv)}: {e}")
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:300]}")
    return name in r.stdout.split()


def drain(conn: Any, container: str, max_wait_minutes: Optional[float],
          run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None, cutover: bool = False) -> bool:
    """Hold new session runs and wait until none runs (runner.drain). -> drained. Through the container once the
    database is marked writers=container (the host cannot write it), else as before on the host's connection."""
    if container_writes(conn):
        extra = [] if max_wait_minutes is None else ["--max-wait", str(max_wait_minutes)]
        extra += ["--cutover"] if cutover else []
        wait = timedelta(minutes=max_wait_minutes) if max_wait_minutes is not None else runner.drain_span(conn)
        return container_runner(container, "drain", *extra, limit=wait + EXEC_MARGIN, run=run) == 0
    return runner.drain(conn, timedelta(minutes=max_wait_minutes) if max_wait_minutes is not None else None,
                        claim=identity.CUTOVER if cutover else None) == 0


def undrain(conn: Any, container: str,
            run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None, cutover: bool = False) -> bool:
    """Lift the drain. -> False when the container's `afclaude runner undrain` failed (alerted here), else True."""
    if container_writes(conn):
        rc = container_runner(container, "undrain", *(["--cutover"] if cutover else []), limit=UNDRAIN_EXEC_LIMIT, run=run)
        if rc != 0:     # a drain that stays holds the next session runs until it expires (D-257): loud, not silent
            alert("deploy: the drain could not be lifted", f"`afclaude runner undrain` in {container} exited {rc}: "
                  "run it by hand (docker exec ... afclaude runner undrain), else new session runs wait until the "
                  "drain expires")
        return rc == 0
    runner.undrain(conn, identity.CUTOVER if cutover else None)
    return True


def lift_drain(conn: Any, container: str = CONTAINER, cutover: bool = False) -> int:
    """An aborted deploy lifts its drain at once (undrain): else it would hold the next
    session runs until the drain expires (the longest session-run timeout + 5 min), long enough
    to turn a start into a missed one (D-257). -> 1 (the deploy's exit code)."""
    undrain(conn, container, cutover=cutover)
    print("drain lifted (no rebuild)")
    return 1


def env_value(name: str, env_file: Optional[str] = None, environ: Optional[dict] = None) -> str:
    """A variable as compose resolves it: the shell environment, else the last line of docker/.env, else ""."""
    environ = os.environ if environ is None else environ
    if environ.get(name):
        return str(environ[name])
    value = ""
    try:
        with open(env_file or ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                key, sep, v = line.strip().partition("=")
                if sep and key.strip() == name:
                    value = v.strip().strip("'\"")
    except FileNotFoundError:
        pass
    return value


def scheduler_mode(env_file: Optional[str] = None, environ: Optional[dict] = None) -> str:
    """AFCLAUDE_SCHEDULER as compose resolves it: the shell environment, else the last line of
    docker/.env, else compose.yml's default `off`."""
    return env_value("AFCLAUDE_SCHEDULER", env_file, environ) or "off"


def check_scheduler_mode() -> bool:
    """False (printed why) unless the mode the rebuild gets is runner or off."""
    mode = scheduler_mode()
    if mode in SCHEDULER_MODES:
        return True
    print(f"deploy refused: AFCLAUDE_SCHEDULER={mode} (docker/.env or the environment) must be runner or off "
          "(phase 3a S9 removed `on` and `legacy`; the new container would alert and idle). Fix docker/.env "
          "first; nothing was drained.")
    return False


HOST_VAR = "AFCLAUDE_HOST_NAME"


def check_machine_host(env_file: Optional[str] = None, environ: Optional[dict] = None) -> bool:
    """False (printed why) unless AFCLAUDE_HOST_NAME is set for compose (environment, else docker/.env): the host's name
    the containers use for the roles check and the clone check, since inside them socket.gethostname() is the container id
    (identity.host_name, D-330). Missing: this host's own name is appended to docker/.env (this runs on the host, never in
    a container; an empty name or a container is refused, D-235) and printed."""
    path = env_file or ENV_FILE
    if env_value(HOST_VAR, path, environ):
        return True
    name = socket.gethostname().strip()
    if host.in_container() or not name:
        print(f"deploy refused: {HOST_VAR} is not set (docker/.env or the environment) and this host's name can't be "
              "read here (deploy runs on the host, not in a container). Add the line by hand. Nothing was drained.")
        return False
    try:
        with open(path, "rb") as fh:
            lead = "" if fh.read()[-1:] in (b"", b"\n") else "\n"
    except FileNotFoundError:
        lead = ""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)      # an existing file keeps its mode
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"{lead}{HOST_VAR}={name}\n")
    print(f"deploy: added {HOST_VAR}={name} to {os.path.relpath(path, HERE)}")
    return True


def layout() -> str:
    """AFCLAUDE_LAYOUT (environment, else docker/.env): single (default) or services. ValueError for anything else."""
    v = env_value("AFCLAUDE_LAYOUT") or DEFAULT_LAYOUT
    if v not in LAYOUTS:
        raise ValueError(f"AFCLAUDE_LAYOUT must be one of {', '.join(LAYOUTS)}, not {v!r}")
    return v


def alert(subject: str, body: str) -> None:
    """A failed deploy step is an alert, not only stdout (D-235)."""
    import notify
    notify.notify(subject, body)


def name_prefix() -> str:
    return env_value("AFCLAUDE_NAME") or NAME


def mcp_enabled(env_file: Optional[str] = None, environ: Optional[dict] = None) -> bool:
    """Whether compose starts afclaude-mcp: COMPOSE_PROFILES as compose resolves it (the shell environment, else
    docker/.env) names the `mcp` profile (or `*`, all of them)."""
    names = [n.strip() for n in env_value("COMPOSE_PROFILES", env_file, environ).split(",")]
    return MCP_PROFILE in names or "*" in names


def container_names(prefix: Optional[str] = None, with_mcp: Optional[bool] = None) -> List[str]:
    """The services' containers: afclaude-mcp only when its profile is enabled (with_mcp, default: as configured)."""
    p = prefix or name_prefix()
    with_mcp = mcp_enabled() if with_mcp is None else with_mcp
    return [f"{p}-{svc}" for svc in SERVICES if svc != "mcp" or with_mcp]


COMPOSE_PROJECT = "afclaude"                  # `name:` of every compose file here (COMPOSE_PROJECT_NAME overrides it, as for compose)
REMOVE_LIMIT = 150                            # seconds for one `docker stop`/`rm` of a container (the runner's stop grace is 90)


def compose_project() -> str:
    return env_value("COMPOSE_PROJECT_NAME") or COMPOSE_PROJECT


def remove_container(name: str, run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None,
                     project: Optional[str] = None) -> bool:
    """Stop and remove the one container called `name` of this compose project (its name exactly and its compose
    project label: never another container, never a pattern). -> False when there is none. RuntimeError when docker
    fails or times out (the caller alerts, D-235)."""
    run = run or subprocess.run
    proj = project or compose_project()

    def docker(*argv: str, timeout: int) -> "subprocess.CompletedProcess[str]":
        try:
            r = run(["docker", *argv], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"docker {' '.join(argv)}: {e}")
        if r.returncode != 0:
            raise RuntimeError(f"docker {' '.join(argv)} failed (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:300]}")
        return r
    found = docker("ps", "-a", "--filter", f"name=^{name}$", "--filter", f"label=com.docker.compose.project={proj}",
                   "--format", "{{.Names}}", timeout=30)
    if name not in found.stdout.split():
        return False
    docker("stop", name, timeout=REMOVE_LIMIT)
    docker("rm", name, timeout=60)
    return True


def drop_stale_mcp(lay: str, run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None) -> bool:
    """The services layout without the `mcp` profile: compose ignores a service whose profile is off, so an
    afclaude-mcp container left by an earlier deploy (review:k5-part2a LOW 5) would keep running the old image and
    listening. Stop and remove it (only that name of this project). -> True when one was removed."""
    if lay != "services" or mcp_enabled():
        return False
    return remove_container(f"{name_prefix()}-mcp", run=run)


def check_data() -> Optional[str]:
    """The data directory the containers will mount (AFCLAUDE_DATA, no default: D-180/D-187) must be set and hold
    the database; the drain goes through that database, so store.DB_PATH is pointed at it. -> the database's path,
    or None (printed why: nothing was drained)."""
    data = env_value("AFCLAUDE_DATA")
    if not data:
        print("deploy refused: AFCLAUDE_DATA is not set (the environment or docker/.env): it is the data directory "
              "the services mount, there is no default. Nothing was drained.")
        return None
    db = os.path.join(os.path.abspath(os.path.join(os.path.dirname(COMPOSE_SERVICES), data)), DB_NAME)
    if not os.path.isfile(db):
        print(f"deploy refused: no database at {db} (AFCLAUDE_DATA={data}): a wrong or empty data directory would "
              "come up as a fresh install. Nothing was drained.")
        return None
    store.DB_PATH = db
    return db


def check_quickview_env(quickview_env: Optional[str] = None, data: Optional[str] = None) -> bool:
    """Phase 5e G7: the quickview compose mounts ${AFCLAUDE_DATA} from quickview/.env, a second copy of the value in docker/.env.
    No quickview/.env: no quickview here, fine. One without the line, or with another folder, would serve a stale or no
    folder (or stop compose) at its next `docker compose up`: refused before anything is drained (D-180: no default)."""
    path = quickview_env or os.path.join(HERE, "quickview", ".env")
    if not os.path.isfile(path):
        return True
    mine = env_value("AFCLAUDE_DATA", path, {})
    want = data if data is not None else env_value("AFCLAUDE_DATA")
    if not mine or os.path.normpath(mine) != os.path.normpath(want):
        print(f"deploy refused: quickview/.env has AFCLAUDE_DATA={mine or '(not set)'} but docker/.env says {want or '(not set)'}: "
              "the quickview compose mounts that folder, so both files must name the data directory (setup and the cut-over "
              "write both). Nothing was drained.")
        return False
    return True


def old_container_running(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run,
                          prefix: Optional[str] = None) -> bool:
    """True when the single container of the old layout is running. Its name is fixed in compose.yml
    (`afclaude`), whatever AFCLAUDE_NAME the services get."""
    p = prefix or NAME
    r = run(["docker", "ps", "--filter", f"name=^{p}$", "--format", "{{.Names}}"], capture_output=True, text=True,
            timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"docker ps failed: {r.stderr.strip() or r.stdout.strip()}")
    return p in r.stdout.split()


def check_old_container() -> bool:
    if not old_container_running():
        return True
    print(f"deploy refused: the single container `{NAME}` of the old layout is still running: two runners "
          "must never share a data directory. The cut-over (tools/cutover_5b.py, K7) stops it first and brings the "
          "three services up. Nothing was drained.")
    return False


# A compose file whose container uses the host kit's bridge key (the install's copy in <data>/bridge/): its host
# calls go to the installed kit. A non-comment line only (mapping or `- NAME=value` form); the pre-kit
# compose.yml (the rollback) sets the key to a secrets path. kit_mode refuses (fail closed) whatever it cannot
# read instead of guessing what compose would make of it: a value built with ${...} / $VAR, a key without a value
# (passed through from the deploying shell) and an env_file: source that may set it.
KIT_KEY_RE = re.compile(r"""(?m)^[ \t]*(?:-[ \t]*)?["']?AFCLAUDE_BRIDGE_KEY["']?(?P<rest>[ \t]*(?:[:=#][^\n]*)?)$""")
ENV_FILE_RE = re.compile(r"(?m)^[ \t]*env_file[ \t]*:")
KIT_KEY_DIR = "/app/data/bridge/"
KIT_TIMEOUT = 30                              # seconds for the installed kit's kit-version answer
INSTALL_HINT = ("re-run the host kit install on the host with the options of the first install "
                "(docker/install_host_bridge.sh --root <working root> [--from <subnet>], README \"Host kit\")")


class KitModeUnknown(RuntimeError):
    """The compose file sets the bridge key in a way not read here (interpolation, passthrough, env_file): whether
    it is the kit's cannot be told."""


def kit_mode(lay: str) -> bool:
    """True when the layout's compose file gives the container the host kit's bridge key. KitModeUnknown when a
    key line has a value with `$` (interpolation) or none at all (passthrough), or when an env_file: may set the
    key: the deploy refuses rather than skip the kit guard (D-235)."""
    path = COMPOSE_FILE if lay == "single" else COMPOSE_SERVICES
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    found = False
    for m in KIT_KEY_RE.finditer(text):
        rest = m.group("rest").strip()
        value = "" if rest.startswith("#") else re.sub(r"(^|[ \t]+)#.*$", "", rest[1:]).strip().strip("\"'")
        if value in ("", "null", "~"):
            raise KitModeUnknown(f"{path} has AFCLAUDE_BRIDGE_KEY without a value (passed through from the shell "
                                 "that runs compose): write the key path out literally, so the kit guard can tell")
        if "$" in value:
            raise KitModeUnknown(f"{path} sets AFCLAUDE_BRIDGE_KEY to {value!r} (an interpolation): write the "
                                 "path out literally, so the kit guard can tell")
        found = found or value.startswith(KIT_KEY_DIR)
    if not found and ENV_FILE_RE.search(text):
        raise KitModeUnknown(f"{path} has an env_file: source that may set AFCLAUDE_BRIDGE_KEY: set the key in the "
                             "compose file's environment literally, so the kit guard can tell")
    return found


def installed_kit_exec() -> str:
    """<share>/afclaude/host-kit/current/host_exec.py, the share directory as docker/install_host_bridge.sh picks it."""
    share = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(share, "afclaude", "host-kit", "current", "host_exec.py")


def installed_kit_answer(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run) -> dict:
    """The installed kit's own `kit-version` answer, asked on this host exactly as sshd runs the forced command
    (SSH_ORIGINAL_COMMAND set, which also makes the kit ignore its test overrides). RuntimeError when the kit is
    missing, refuses, times out or does not answer the JSON (D-234/D-235: the caller refuses the deploy)."""
    path = installed_kit_exec()
    if not os.path.isfile(path):
        raise RuntimeError(f"no host kit installed at {path}")
    env = dict(os.environ, SSH_ORIGINAL_COMMAND="kit-version")
    try:
        r = run([path], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=KIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{path} kit-version: {e}")
    if r.returncode != 0:
        raise RuntimeError(f"{path} kit-version failed (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:300]!r}")
    try:
        info = json.loads(r.stdout)
    except ValueError as e:
        raise RuntimeError(f"{path} kit-version answered no JSON ({e}): {r.stdout[:200]!r}")
    if not isinstance(info, dict) or not isinstance(info.get("kit_version"), str):
        raise RuntimeError(f"{path} kit-version answered no kit_version: {r.stdout[:200]!r}")
    return info


class KitChange(NamedTuple):
    """What this deploy does to the installed host kit."""
    args: Tuple[str, ...]       # the installer's mode
    old: str                    # the installed version
    new: str                    # the version of the code being deployed
    first: bool                 # with the runner stopped, before the build: the containers to come can't run with the installed kit


INSTALLER = os.path.join(HERE, "docker", "install_host_bridge.sh")
KIT_CHANGE_LIMIT = 600                        # seconds for one --renew / --back / --undo (its own steps have 90 s each)
HOST_CHECK_LIMIT = 180                        # seconds for `afclaude host check kit` in the runner
OLD_RUNNER_LIMIT = 600                        # seconds to bring the old containers up again
NEEDS_FULL_INSTALL = "needs a new host.json"  # kit_renew's refusals that --renew / --back can never get past


def committed_kit() -> Tuple[str, Dict[str, str], str]:
    """-> (version, {file: sha256}, fingerprint) of the kit in the checked-out commit: what the installer's --renew takes.
    RuntimeError when it can't be read."""
    folder = os.path.join(HERE, "docker")
    if folder not in sys.path:
        sys.path.append(folder)
    import kit_renew
    try:
        kit = kit_renew.Kit(HERE)
    except kit_renew.Refused as e:
        raise RuntimeError(str(e))
    return (str(kit.version), {n: hashlib.sha256(b).hexdigest() for n, b in kit.files.items()},
            kit_renew.fingerprint(kit.files))


def committed_as_built() -> str:
    """The commit's kit fingerprint, when the commit's kit is the one this working folder builds the containers from.
    RuntimeError else: the renewed kit would not be the containers' kit."""
    version, files, mark = committed_kit()
    if version != host.HOST_KIT_VERSION or files != host.kit_source_hashes():
        raise RuntimeError("the kit files of the checkout differ from the commit's: commit them first")
    return mark


def check_way_back(lay: str, plan: List[KitChange], answer: Callable[[], dict] = installed_kit_answer) -> bool:
    """`--back` (plan section 5): True, with the change in `plan`, when this checkout's kit is older than the installed one."""
    try:
        if not kit_mode(lay):
            print("deploy refused: --back is for a layout that uses the host kit; this one does not. Nothing was drained.")
            return False
        installed = str(answer().get("kit_version"))
        committed_as_built()
    except (KitModeUnknown, RuntimeError) as e:
        print(f"deploy refused: {e}. Nothing was drained.")
        return False
    if not host.kit_is_newer(installed):
        print(f"deploy refused: --back goes to an older host kit, and the installed kit {installed} is not newer than this "
              f"checkout's {host.HOST_KIT_VERSION}. Check out the older version first, or deploy without --back. "
              "Nothing was drained.")
        return False
    plan.append(KitChange(("--back",), installed, host.HOST_KIT_VERSION, True))
    print(f"going back: the host kit goes from {installed} to {host.HOST_KIT_VERSION} before the build, with the runner stopped")
    return True


def check_host_kit(lay: str, answer: Callable[[], dict] = installed_kit_answer, *, old_ok: bool = False,
                   oldest: int = 0, plan: Optional[List[KitChange]] = None) -> bool:
    """False (printed why) when the layout uses the host kit and the code being deployed has other kit files
    (docker/host-kit/host_exec.py, ka_resume.sh) or another HOST_KIT_VERSION than the installed kit: the new
    container's host check would fail at once and pause every start (K6, review:k6-fixes) until the owner
    re-runs the install. old_ok (a normal deploy, and the move of phase 5e): an older kit the code still runs with
    (host.OLD_KITS), from kit `oldest` on, passes with a line that says so. Not in kit mode (the pre-kit compose.yml): True, nothing asked.
    plan (a deploy that renews the host part, D-692): an installed kit of a lower version passes too, with the renewal added
    to `plan`; a version of OLD_KITS with other files than listed there is refused as ever."""
    try:
        if not kit_mode(lay):
            return True
    except KitModeUnknown as e:
        print(f"deploy refused: {e}. Nothing was drained.")
        return False
    try:
        info = answer()
    except RuntimeError as e:
        print(f"deploy refused: the {lay} layout uses the host kit, but {e}: {INSTALL_HINT}. Nothing was drained.")
        return False
    mine = {"kit_version": host.HOST_KIT_VERSION, "files": host.kit_source_hashes()}
    theirs = {"kit_version": info.get("kit_version"), "files": info.get("files")}
    if mine == theirs:
        return True
    installed = str(theirs["kit_version"])
    if plan is not None and installed.isdigit() and int(installed) < int(host.HOST_KIT_VERSION) \
            and (host.is_old_kit(theirs) or installed not in host.OLD_KITS):
        try:
            mark = committed_as_built()
        except RuntimeError as e:
            print(f"deploy refused: the host kit {installed} is to be renewed, but {e}. Nothing was drained.")
            return False
        change = KitChange(("--renew", host.HOST_KIT_VERSION, mark), installed, host.HOST_KIT_VERSION, not host.is_old_kit(theirs))
        plan.append(change)
        when = ("first, with the runner stopped: this code does not run with the installed one" if change.first
                else "after the new containers are up")
        print(f"the host kit is renewed from {change.old} to {change.new} {when}")
        return True
    if old_ok and host.is_old_kit(theirs, oldest):
        print(f"note: the installed host kit {theirs['kit_version']} is older than this code's {host.HOST_KIT_VERSION}; the code "
              f"still runs with it, without what needs the new one. To get that: {INSTALL_HINT}.")
        return True
    if host.kit_is_newer(theirs["kit_version"]):
        fix = ("the installed kit is NEWER than this code: deploy the matching code (tools/deploy.py from the checkout "
               "with that kit version); the install from this checkout would downgrade it. To go back to this older "
               "version on purpose: python3 tools/deploy.py --back")
    else:
        fix = f"First {INSTALL_HINT}, then deploy"
    print(f"deploy refused: the installed host kit is not the one this code needs (installed {theirs!r}, this code "
          f"{mine!r}): the new container's host check would pause every start. {fix}. Nothing was drained.")
    return False


def run_installer(*args: str) -> Optional[str]:
    """docker/install_host_bridge.sh in one of its kit-only modes, its output passed on. -> None, or why it failed."""
    try:
        r = subprocess.run(["bash", INSTALLER, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=KIT_CHANGE_LIMIT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{INSTALLER} {args[0]}: {e}"
    text = ((r.stdout or "") + (r.stderr or "")).strip()
    if text:
        print(text)
    if r.returncode == 0:
        return None
    return (text.splitlines() or [f"exit code {r.returncode}"])[-1][:600]


def docker_step(argv: List[str], env: Optional[Dict[str, str]] = None, timeout: int = REMOVE_LIMIT) -> Optional[str]:
    """One docker command around a kit change. -> None, or why it failed."""
    try:
        r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{' '.join(argv)}: {e}"
    if r.returncode == 0:
        return None
    return f"{' '.join(argv)} failed (rc {r.returncode}): {(r.stderr or r.stdout or '').strip()[-300:]}"


def container_image(container: str) -> Tuple[str, str]:
    """-> (image id, image name) of the container. RuntimeError when docker can't tell."""
    argv = ["docker", "inspect", "--format", "{{.Image}} {{.Config.Image}}", container]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{' '.join(argv)}: {e}")
    found = (r.stdout or "").split()
    if r.returncode != 0 or len(found) != 2:
        raise RuntimeError(f"{' '.join(argv)} failed (rc {r.returncode}): {(r.stderr or r.stdout or '').strip()[:300]}")
    return found[0], found[1]


def runner_service(lay: str) -> str:
    """The compose service of the container that talks to the host."""
    return NAME if lay == "single" else f"{NAME}-runner"


def installed_version() -> str:
    try:
        return str(installed_kit_answer()["kit_version"])
    except RuntimeError as e:
        return f"unknown ({e})"


def repair_line(change: KitChange, reason: str) -> str:
    if NEEDS_FULL_INSTALL in reason:
        return INSTALL_HINT
    return f"{INSTALLER} {' '.join(change.args)}"


def failed(subject: str, body: str) -> None:
    print(f"{subject}: {body}")
    alert(subject, body[:1500])


def start_old_runner(lay: str, image: Tuple[str, str]) -> Optional[str]:
    """The runner as it was before this deploy: its container when the build never replaced it, else the containers again
    from the old image. -> None, or why not."""
    name = runner_container(lay)
    try:
        if container_image(name)[0] == image[0]:
            return docker_step(["docker", "start", name])
    except RuntimeError as e:
        print(f"{e}: making the old containers again")      # no container any more; `up` below has its own error
    why = docker_step(["docker", "tag", image[0], image[1]])
    if why:
        return why
    env = dict(os.environ)
    if lay != "single":                         # compose.services.yml: image afclaude:${AFCLAUDE_CODE_VERSION}
        env["AFCLAUDE_CODE_VERSION"] = image[1].rpartition(":")[2]
    return docker_step(compose_command("up", "-d", "--no-build", lay=lay), env, OLD_RUNNER_LIMIT)


def change_kit_first(lay: str, change: KitChange) -> Optional[Tuple[str, str]]:
    """Stop the runner and change the kit, before the build. -> the old runner's image (for the way back), or None: it did
    not happen, the old runner was started again and the alert is raised."""
    name = runner_container(lay)
    try:
        image = container_image(name)
    except RuntimeError as e:
        failed("deploy: the running runner could not be looked at",
               f"{e}. Nothing was changed: the old containers and host kit {change.old} stay.")
        return None
    why = docker_step(compose_command("stop", runner_service(lay), lay=lay))
    if why is None:
        why = run_installer(*change.args)
        if why is None:
            return image
    again = start_old_runner(lay, image)
    now = installed_version()
    state = (f"the old containers with host kit {now}" if again is None else
             f"NO runner (it could not be started again: {again}; run `docker start {name}`), host kit {now}")
    works = ("AFClaude works as before this deploy." if again is None and now == change.old
             else "AFClaude does NOT work like that.")
    failed("deploy: the host kit could not be changed",
           f"{why}. Nothing was built. Running now: {state}. {works} Repair: {repair_line(change, why)} , then deploy again.")
    return None


def way_back(lay: str, change: KitChange, image: Tuple[str, str], what: str) -> None:
    """The build or the health checks failed after the kit was changed: the link goes back, the old runner starts again."""
    stopped = docker_step(compose_command("stop", runner_service(lay), lay=lay))
    undone = run_installer("--undo")
    again = start_old_runner(lay, image)
    now = installed_version()
    problems = [p for p in (stopped, undone, again) if p]
    if not problems:
        body = (f"{what}. Running now: the old containers with host kit {now}, as before this deploy. Repair: fix what "
                "failed and deploy again.")
    else:
        kits = os.path.dirname(os.path.dirname(installed_kit_exec()))
        repair = f"ln -sfn {change.old} {kits}/current" if undone else f"docker start {runner_container(lay)}"
        body = (f"{what}, and going back failed too: {'; '.join(problems)}. Running now: "
                f"{'the old containers' if again is None else 'NO runner'} with host kit {now}. AFClaude may NOT work like "
                f"that. Repair: {repair}")
    failed("deploy: failed after the host kit was changed", body)


def kit_check(lay: str) -> bool:
    """`afclaude host check kit` in the runner: its answer is recorded, so the pages show the new kit at once."""
    argv = ["docker", "exec", runner_container(lay), "afclaude", "host", "check", "kit"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=HOST_CHECK_LIMIT)
        out, rc = ((r.stdout or "") + (r.stderr or "")).strip(), r.returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        out, rc = str(e), 1
    if out:
        print(out)
    if rc == 0:
        return True
    failed("deploy: the host check after the kit change failed",
           f"{out[-600:]}. Running now: the new containers with host kit {installed_version()}; a blocking check that stays "
           f"failed pauses automation. Check again: {' '.join(argv)}")
    return False


def renewed_already(change: KitChange) -> bool:
    """Is the installed kit the one `--renew` was to install, version and every file? The new containers may have asked for
    it first (`kit-renew`), and then the installer refuses it as not newer."""
    try:
        info = installed_kit_answer()
        theirs = info.get("files")
        return info["kit_version"] == change.new and isinstance(theirs, dict) and host.kit_fingerprint(theirs) == change.args[2]
    except RuntimeError as e:
        print(e)                                # the caller's alert says the version can't be read
        return False


def renew_after(lay: str, change: KitChange) -> bool:
    """The renewal once the new containers run (they accept the kit before theirs). -> False: failed and said."""
    why = run_installer(*change.args)
    if why is None or renewed_already(change):
        return kit_check(lay)
    now = installed_version()
    if now == change.old:
        state = (f"the new containers with the old host kit {now}. AFClaude works like that; only what needs kit "
                 f"{change.new} is off. Repair: {repair_line(change, why)}")
    else:
        state = (f"the new containers, host kit {now}. Check that AFClaude works: docker exec {runner_container(lay)} "
                 "afclaude host check")
    failed("deploy: the host kit could not be renewed", f"{why}. Running now: {state}")
    return False


def compose_command(*tail: str, lay: str = DEFAULT_LAYOUT) -> List[str]:
    """`docker compose -f docker/compose.yml <tail>` (single); services: `-f docker/compose.services.yml [-f
    docker/<override>] ...`, the overrides named by AFCLAUDE_COMPOSE_OVERRIDES (comma-separated file names in
    docker/, no paths)."""
    if lay == "single":
        return ["docker", "compose", "-f", COMPOSE_FILE] + list(tail)
    cmd = ["docker", "compose", "-f", COMPOSE_SERVICES]
    for name in (n.strip() for n in env_value("AFCLAUDE_COMPOSE_OVERRIDES").split(",")):
        if not name:
            continue
        if os.path.basename(name) != name or not name.endswith((".yml", ".yaml")):
            raise ValueError(f"AFCLAUDE_COMPOSE_OVERRIDES: {name!r} must be a compose file name in docker/")
        cmd += ["-f", os.path.join(os.path.dirname(COMPOSE_SERVICES), name)]
    return cmd + list(tail)


def health_state(container: str, run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run
                 ) -> Tuple[str, str]:
    """-> (state, last health output). state: the health status (starting | healthy | unhealthy), `none` when the
    container has no health check, the container's own state (restarting, exited, ...) when it is not running,
    `missing` when there is no such container."""
    r = run(["docker", "inspect", container], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return "missing", (r.stderr or r.stdout).strip()
    st = json.loads(r.stdout)[0]["State"]
    if st.get("Status") != "running":
        return str(st.get("Status")), ""
    health = st.get("Health")
    if not health:
        return "none", ""
    log = health.get("Log") or []
    return str(health.get("Status")), (log[-1].get("Output", "").strip() if log else "")


def wait_healthy(containers: List[str], max_wait: timedelta, *, poll: float = HEALTH_POLL,
                 state: Callable[[str], Tuple[str, str]] = health_state,
                 sleep: Callable[[float], object] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 out: Callable[[str], object] = print) -> bool:
    """Wait until every container is healthy. -> True; False (printed why) as soon as one is unhealthy, not running
    or has no health check (nothing to wait for: a bug in the compose file), or when the wait ran out."""
    deadline = clock() + max_wait.total_seconds()
    while True:
        states = {c: state(c) for c in containers}
        bad = {c: s for c, s in states.items() if s[0] not in ("healthy", "starting")}
        if bad:
            out("NOT healthy: " + "; ".join(f"{c} is {s[0]}" + (f" ({s[1][:300]})" if s[1] else "") for c, s in bad.items()))
            return False
        if all(s[0] == "healthy" for s in states.values()):
            out("healthy: " + ", ".join(containers))
            return True
        if clock() >= deadline:
            waiting = [c for c, s in states.items() if s[0] != "healthy"]
            out(f"NOT healthy after {max_wait.total_seconds() / 60:.0f} min, still starting: {', '.join(waiting)}")
            return False
        sleep(poll)


def prune_leftovers(run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None,
                    out: Optional[Callable[[str], None]] = None) -> List[str]:
    """D-354: remove the unused docker leftovers of the rebuild just done (PRUNE_COMMANDS: dangling images, old build
    cache). Runs every command even if an earlier one failed. -> the failures, one line each (empty when all went
    well); the caller alerts (D-235): a failed cleanup never changes the deploy's own result."""
    run = run or subprocess.run
    out = out or print
    failures: List[str] = []
    for argv in PRUNE_COMMANDS:
        shown = " ".join(argv)
        try:
            r = run(list(argv), capture_output=True, text=True, timeout=PRUNE_LIMIT)
        except (OSError, subprocess.TimeoutExpired) as e:
            failures.append(f"{shown}: {e}")
            continue
        if r.returncode != 0:
            failures.append(f"{shown} failed (rc {r.returncode}): {(r.stderr or r.stdout or '').strip()[:300]}")
            continue
        last = (r.stdout or "").strip().splitlines()[-1:] or ["done"]
        out(f"cleanup: {shown}: {last[0]}")
    return failures


def cleanup_after_deploy(run: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None) -> None:
    """The deploy succeeded: prune, and report a failure loudly (alert + stdout) without failing the deploy."""
    failures = prune_leftovers(run)
    if failures:
        print("cleanup FAILED (the deploy itself succeeded): " + "; ".join(failures))
        alert("deploy: the docker cleanup after the rebuild failed",
              "the deploy succeeded and stays; only the cleanup of unused leftovers failed: " + "; ".join(failures)[:1200])


def _stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _day(value: str) -> str:
    return _stamp(value).astimezone(afclaude_config.BERLIN).strftime("%d.%m. %H:%M")


def freshness_reminders(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run) -> List[str]:
    """What the temporary dashboard may show stale after a deploy, one line each: the goal list (doc `goals`) when
    branches were merged to main since it last changed, and the in_progress/finishing stages whose state (and with it
    the waits-for text) is older than the last merge. The rules alone did not keep them current. Empty for a new install
    (no project); a failed DB read or git log raises."""
    merges = [line.split("\t", 1) for line in run(
        ["git", "-C", HERE, "log", "--merges", "--first-parent", "--format=%cI%x09%s", "main"],
        capture_output=True, text=True, check=True).stdout.splitlines()]
    if not merges:
        return []
    conn = store.connect()
    try:
        p = store.get_project(conn, host.repo_dir())
        if p is None:
            return []
        doc = store.get_doc(conn, p["id"], "goals")
        stages = [(t, max((e["ts"] for e in store.task_events(conn, t["id"]) if e["event"] in ("started", "finishing")),
                          default=t["created_at"]))
                  for t in store.list_tasks(conn, status=["in_progress", "finishing"], project=p["id"])]
    finally:
        conn.close()
    lines = []
    names = [re.sub(r"^Merge branch '([^']+)'.*", r"\1", subject) for at, subject in merges
             if doc is not None and _stamp(at) > _stamp(doc["updated_at"])]
    if doc is not None and names:
        lines.append(f"UPDATE THE GOALS: merged to main since the goal list last changed ({_day(doc['updated_at'])}): "
                     f"{', '.join(names)}. Write the new state with `python3 tasks.py doc set goals -`.")
    last = max(_stamp(at) for at, _ in merges)
    old = [f"#{t['id']} {t['title']} ({t['status']} since {_day(since)})" for t, since in stages if _stamp(since) < last]
    if old:
        lines.append(f"CHECK THE STAGES: unchanged since before the last merge: {'; '.join(old)}. Still true? Else "
                     "`python3 tasks.py done|finishing|start`.")
    return lines


def print_freshness_reminders() -> None:
    """The last lines of a deploy that rebuilt. Reminders only: a failure is alerted, the deploy's result stays."""
    try:
        lines = freshness_reminders()
    except Exception as e:  # noqa: BLE001 - reported below
        lines = [f"goals/stages reminder FAILED (the deploy is not affected): {type(e).__name__}: {e}"]
        alert("deploy: the goals/stages reminder failed", lines[0][:1200])
    for line in lines:
        print(line)


def code_version(run: Callable[..., "subprocess.CompletedProcess[str]"] = subprocess.run) -> str:
    return run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
              check=True).stdout.strip()


def plain_path(path: str) -> str:
    """PATH without the host kit's folder, whose `docker` (docker/host-kit/tool_shim.py) limits and notes down the containers a
    session starts: the deploy's are AFClaude's own, with the limits of their compose files, and the memory guard must not end them."""
    return os.pathsep.join(d for d in path.split(os.pathsep) if not os.path.isfile(os.path.join(d, "session_limit.sh")))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="THE AFClaude deploy command (D-257): drain the runner, wait for "
                                              "its container to go quiet, rebuild (the single container, or "
                                              "the three services and wait for their health checks).")
    ap.add_argument("--max-wait-drain", type=float, default=None,
                    help="minutes for runner.py drain (default: its own, the longest session-run "
                         "timeout + 5)")
    ap.add_argument("--max-wait-clear", type=float, default=DEFAULT_CLEAR_WAIT.total_seconds() / 60,
                    help="minutes to wait for the runner container to go quiet (default 10)")
    ap.add_argument("--max-wait-healthy", type=float, default=DEFAULT_HEALTHY_WAIT.total_seconds() / 60,
                    help="services layout: minutes to wait for the three health checks after the recreate (default 6)")
    ap.add_argument("--force", action="store_true",
                    help="rebuild even within 30 min of a session-window start or if draining or "
                         "clearing timed out (prints what was still running)")
    ap.add_argument("--cutover", action="store_true",
                    help="only for tools/cutover_5e.py: write the drain as runner:cutover, so it isn't use of the new install")
    ap.add_argument("--back", action="store_true",
                    help="from an older checkout: take the host kit back to its version and start the older containers")
    args = ap.parse_args(argv)
    os.environ["PATH"] = plain_path(os.environ.get("PATH", os.defpath))

    try:
        lay = layout()
    except ValueError as e:
        print(f"deploy refused: {e}. Nothing was drained.")
        return 1
    if not check_scheduler_mode():             # before anything: --force does not skip it
        return 1
    if not check_machine_host():
        return 1
    if lay == "services" and (check_data() is None or not check_quickview_env() or not check_old_container()):
        return 1
    plan: List[KitChange] = []                 # stays empty: this deploy leaves the host part alone
    # --force does not skip these either: the start would pause, not race. A cut-over leaves the kit to its own steps.
    if args.back:
        if not check_way_back(lay, plan):
            return 1
    elif not check_host_kit(lay, old_ok=True, **({} if args.cutover else {"plan": plan})):
        return 1
    if not check_build_memory():               # --force does not skip it: a build on a full host can hang the machine
        print("Nothing was drained.")
        return 1
    if not check_start_guard(args.force):
        return 1
    conn = store.connect()
    try:
        rc_container = runner_container(lay)
        # A cut-over's first start of a database the container writes: no runner container exists yet, so there is nothing
        # to drain and nothing to lift later (`docker exec` would only fail)
        try:
            first = args.cutover and container_writes(conn) and not container_exists(rc_container)
        except RuntimeError as e:
            alert("deploy: could not tell whether the runner container exists", f"{e}. Nothing was drained or rebuilt.")
            return 1
        if first:
            print(f"no container {rc_container} yet: nothing to drain")
        drained = first or drain(conn, rc_container, args.max_wait_drain, cutover=args.cutover)

        def lift() -> int:
            return 1 if first else lift_drain(conn, rc_container, args.cutover)

        cleared = wait_clear(timedelta(minutes=args.max_wait_clear), lister=lambda: container_processes(rc_container))
        if not (drained and cleared) and not args.force:
            print("deploy aborted: not drained/clear (see above); rerun with --force to rebuild anyway")
            return lift()
        # again: the drain and the clear wait can be long
        if not (check_build_memory() and check_start_guard(args.force)):
            return lift()
    finally:
        conn.close()

    version = code_version()

    def lift_after() -> None:
        if not first:                                               # no new runner boot will lift it
            conn = store.connect()
            try:
                lift_drain(conn, runner_container(lay), args.cutover)
            finally:
                conn.close()

    change = plan[0] if plan else None
    image: Optional[Tuple[str, str]] = None         # set: the kit is changed already, so a failure takes the way back
    if change is not None and change.first:
        image = change_kit_first(lay, change)
        if image is None:
            lift_after()
            return 1
    print(f"rebuilding (AFCLAUDE_CODE_VERSION={version}) ...")
    env = dict(os.environ, AFCLAUDE_CODE_VERSION=version)
    r = subprocess.run(compose_command("up", "-d", "--build", lay=lay), env=env)
    if r.returncode != 0:
        if change is not None and image is not None:
            way_back(lay, change, image, f"docker compose up failed (exit {r.returncode}, {lay} layout)")
        else:
            alert("deploy: docker compose up failed", f"exit {r.returncode} ({lay} layout): the old containers may still be "
                  "running; the drain was lifted. See the deploy's output.")
        lift_after()                                                # a failed build changes nothing
        return r.returncode

    def kit_step() -> bool:
        if change is None:
            return True
        return kit_check(lay) if image is not None else renew_after(lay, change)

    if lay == "single":
        kit_ok = kit_step()
        cleanup_after_deploy()
        print_freshness_reminders()
        return 0 if kit_ok else 1
    try:
        if drop_stale_mcp(lay):
            print(f"removed the stale {name_prefix()}-mcp container (the mcp profile is not enabled)")
    except RuntimeError as e:
        alert("deploy: the stale afclaude-mcp container could not be removed",
              f"{e}: it still runs the old image although COMPOSE_PROFILES no longer names mcp; remove it by hand "
              f"(docker stop {name_prefix()}-mcp; docker rm {name_prefix()}-mcp)")
        return 1
    healthy: List[str] = []
    ok = wait_healthy(container_names(), timedelta(minutes=args.max_wait_healthy), out=lambda m: (healthy.append(m), print(m)))
    kit_ok = True
    if not ok:
        alert("deploy: the services are not healthy", "; ".join(healthy)[:1200])
        if change is not None and image is not None:
            way_back(lay, change, image, "the new services are not healthy")
            lift_after()
        elif change is not None:
            print(f"the host kit stays {change.old}: it is renewed only once the new containers are healthy")
    else:
        kit_ok = kit_step()
        cleanup_after_deploy()
    print_freshness_reminders()
    return 0 if ok and kit_ok else 1


if __name__ == "__main__":
    sys.exit(main())
