# Memory protection across AFClaude (plan, D-659)

Status: stages 1 to 5 are built and reviewed (the findings fixed: RF-161 to RF-174 in `docs/review_fixes.toml`); 3 to 5 wait for the deploy and the kit install ("The owner's one command" below). Decisions used: D-120, D-163, D-164, D-234, D-235, D-338, D-449, D-455,
D-482, D-656, D-659.

## The goal, and the test for it (D-667)

The owner: AFClaude should "not cause oom, no matter what a subagent decides to run". The protection is done only when each of
these, started by a subagent, leaves the host answering (tried in a throwaway virtual machine or container host with small
limits, never on a host in use):

1. One process that allocates as fast as it can (several GB in a second, faster than a poll every 0.5 s).
2. Many small processes that together take too much, and a fork bomb.
3. A process that leaves its tree: `setsid`, `nohup`, double fork, a cleared environment (`env -i`), a new tmux server,
   `systemd-run --user`, `at` or cron. The guard's marker in the environment is not enough for these.
4. Containers and image builds a subagent starts through docker: they run under dockerd, outside every session. AFClaude's
   docker wrapper or hook has to give them a limit, or the guard has to find and end them.
5. Memory that belongs to no process: files in `/dev/shm` or another tmpfs.
6. All of this while the guard itself is stopped or starved.

The watcher (layer A) can handle 2, most of 3 and 4 if it is extended for them. 1, 5 and 6 need a limit the kernel enforces
(layer B); the owner leaves the means open. Stage 2 covers 2 to 4 as far as a watcher can; stage 5 is measured
against all six.

## The case to catch

One test process, a child of a Claude worker, grew by about 10 GB in 30 s (about 330 MB/s). The host (24 GB RAM, 8 GB swap,
4 cores, EL8, kernel 5.15, systemd 239) thrashed and hung until a reboot. The kernel's OOM killer acts only when RAM and swap
are both used up, by which time the machine no longer answers. A guard must act while there is still free memory.

## Measured on the reference host (without root)

| Finding | Meaning |
| --- | --- |
| cgroup v1; `/sys/fs/cgroup/memory/...` is root-owned | an unprivileged user can't create or limit a memory cgroup |
| `systemd-run --user --scope -p MemoryMax=100M` succeeds, but the process stays in the unlimited session cgroup | it silently does nothing: never use it |
| `CONFIG_PSI_DEFAULT_DISABLED=y`, no `/proc/pressure` | no pressure-based tool works without a boot option |
| `oom_score_adj` raised to 500 is inherited by children, grandchildren and after `setsid`; it can be lowered back to 0 | a victim hint, not a boundary |
| sshd's master is -1000, dockerd -500; Claude, tmux and tool children are all 0 | today a runaway and Claude look alike to the kernel |
| An idle Claude Code process: about 280 MB resident, 39 GB virtual, 6.6 GB `VmData` | `ulimit -v` on Claude is impossible; `ulimit -d` on Claude below 7 GB too |
| `ulimit -d` 200 MB: Python gets `MemoryError`, node crashes at start; 1 GB: node and wasm start | a usable per-process backstop for tool commands at several GB |
| Containers: web 256 MB, mcp 512 MB, quickview 64 MB (each may also swap as much again); runner and test runner none | `pids_limit` set for runner, mcp, web only |
| Peaks since boot: runner 1.5 GB (cache included), mcp 283 MB, web 66 MB | basis for the container numbers |
| `tools/memcap.py` | works, but only when a worker remembers to use it |

Not measured: a container OOM kill (the guard hook counts `docker run --rm` as a command to ask about), joining a delegated
cgroup, Claude's own cap (needs the root step), Claude under `ulimit -d` in a real session.

## Where AFClaude starts processes

| Start point | Limit today | Proposed |
| --- | --- | --- |
| `afclaude-runner` (compose.services, compose, compose.single, dev files) | pids 512, no memory | 2 GB, no swap |
| `afclaude-mcp`: MCP HTTP server, plus one `docker exec` per session tool call and hook (`docker/host-kit/afclaude_host.py`) | 512 MB | 1 GB, no swap |
| `afclaude-web` / quickview | 256 MB / 64 MB | same, no swap; quickview gets `pids_limit` |
| Test install (testenv) and rehearsal containers | as compose; runner none | the same limits, `oom_score_adj` 500 |
| Runner's children (`runner.py` spawner, `runner_jobs.py` at-jobs, Litestream) | runner container | job children `oom_score_adj` 500, so the runner survives |
| Claude sessions (`ka_resume.sh` in tmux, through the bridge) | none | guard, later the cgroup |
| Bash, Monitor, subagent and background commands of a session | none (memcap by hand) | guard, `ulimit -d`, `oom_score_adj` 900, later Claude's own cap |
| Local MCP servers and hooks of a session | none | guard; later the session cgroup |
| Headless `claude` calls over the bridge (keep-alive, sampler, rc_send, inbox) | time limits only | `oom_score_adj` 500 in the kit, later the cgroup |
| Host builds by workers (`npm`, type check, `tools/build_preview.py`) | none | as tool commands |
| `docker compose build` in `tools/deploy.py` (runs inside dockerd) | none | refuse to build below 4 GB available |
| Project chats in the isolated environment (planned, D-449, D-455) | n/a | one container per project: 4 GB, no swap, pids 512, `oom_score_adj` 500 |
| Compute builds, runner-only hosts (planned, D-482, D-656) | n/a | the same container rule; the guard ships with the runner |

## Existing tools

| Tool | Catches the case in time? | Needs | Wrong victim possible | Upkeep, other installs | Verdict |
| --- | --- | --- | --- | --- | --- |
| Claude Code `CLAUDE_CODE_TOOL_MEMORY_LIMIT` (2.1.233+) | yes: caps all tool commands of one session | a memory cgroup Claude can create under; here: the root step | no, its own tool commands only | none; works wherever Claude runs; silently off if the cgroup can't be made | use, and verify |
| Claude Code `CLAUDE_CODE_WARN_MEMORY_FREE_GIB` (2.1.304+) | warns the model only | nothing (launch environment) | none | none | use |
| earlyoom | yes (polls up to 10/s) | EPEL; as the user no root | yes: any process of the user, as root any on the host; filters only by name | package per host, not in a container | no |
| nohang | similar | no EL8 package found (not verified) | as earlyoom | python daemon | no |
| systemd-oomd | would | systemd 247+, cgroup v2, PSI | by unit | none | not available |
| systemd slice `MemoryLimit=` | only after swapping: v1 units get no swap limit | root | a user slice also caps the owner's own shells | unit file | no; a plain cgroup unit sets both limits |
| Switch to cgroup v2 | enables `MemoryMax`, not oomd on systemd 239 | root, boot option, reboot | every service on the host is affected | risky, per host | not now |
| `oom_score_adj` | no (kernel acts late), but picks the right victim | nothing to raise | lowers the risk for others | none | use |
| Less swap / lower swappiness | shortens the thrash | root | changes all services | one setting | optional |
| `ulimit -v` | unusable for Claude (39 GB virtual) | nothing | would break node, bun | | no |
| `ulimit -d` on tool shells | one process: at once, with a clean error | nothing | only that shell's tree | none | use as backstop |
| docker `mem_limit`, `memswap_limit`, `oom_score_adj`, `pids_limit` | yes, for containers | nothing | only that container | compose; Coolify and plain docker (D-163) | use |
| `tools/memcap.py` | yes | a worker must use it | no | ours | keep; the guard reuses its logic |

No existing tool limits one application's process trees on cgroup v1 without root. That gap, and only that, gets our own code.

## Recommendation

### Layer A: without root, now

1. **Containers.** Limits from the table above, `memswap_limit` = `mem_limit`, all as env variables with these defaults.
2. **Tool shells.** A SessionStart hook in AFClaude's own settings (`claude_home/settings.json`) writes to `CLAUDE_ENV_FILE`
   (run before every Bash command): `oom_score_adj` 900, `ulimit -S -d` = max(8 GB, RAM/3), a marker variable
   `AFCLAUDE_GUARDED=1`. No kit re-install.
3. **Memory guard** (`memory_guard.py`, one per host, unprivileged, host `python3`, standard library only). Every 0.5 s it sums
   resident + swapped memory of the processes below each AFClaude session. It ends the biggest tool subtree (SIGKILL) when
   - one session's tool processes exceed the session cap, or
   - all AFClaude sessions together exceed the total cap, or
   - the host's `MemAvailable` falls below the floor (then the biggest AFClaude tool subtree, whatever its size), or
   - one tree has more than 500 processes.

   It may only signal processes that carry AFClaude's marker or AFClaude's config folder in their environment. It never ends
   `claude`, tmux, sshd or anything outside those trees. If the floor is breached and there is no such victim, it alerts only.
   The SessionStart hook starts it if it isn't running (a file lock keeps one).

For the case above: the guard ends the process at the session cap after about 18 s, or earlier at the floor; 3 GB of floor give
about 9 s at that growth rate, against a 0.5 s poll. Limit of layer A: the guard is a user process and could stall on a host
that is already thrashing. It has to act early, which is why the floor exists.

### Layer B: enforced by the kernel, without an extra container (changed 26.12., D-666, D-667, D-668)

The owner: the limit "should be like part of afclaude on any deployment", "Idk if the system level limit meeds to be there", and
"Idk if an extra container is a good wat". So: no step by hand and no extra service, only what every deployment has anyway.

1. **A hard limit every command inherits** (no root, stage 4). The shell of each tool command sets a hard `RLIMIT_DATA` (and
   `RLIMIT_CORE` 0) before the command starts. The kernel refuses memory above it at once, however fast the process grows; all
   descendants inherit it, also after `setsid` or `env -i`, and none can raise it. It counts per process, so the guard (layer A)
   adds up the rest. Not covered: shared memory, tmpfs files, and what dockerd or another daemon starts. The value has to be
   well below the session cap and still let node, the type check and the builds run: measure them first (the 8 GB in the table
   is too high for this purpose).
2. **Docker**: containers and builds a session starts get a limit through AFClaude's hook on docker commands, or the guard ends
   them.
3. **Only if the six cases show a gap that matters**: a memory cgroup, set up by the host kit's install, which every deployment
   runs anyway, not by a separate command. The cgroup needed is described under "First version".

### First version of layer B: one root step by the owner (replaced; kept for what the cgroup must look like)

A memory cgroup made at boot, with a total limit for all sessions that they cannot raise, and a child folder they may use.
The owner installs one unit; it refers to no file a session can write (D-338).

```
[Unit]
Description=AFClaude memory cgroup
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'd=/sys/fs/cgroup/memory/afclaude; mkdir -p $$d; \
  echo 12G > $$d/memory.limit_in_bytes; echo 12G > $$d/memory.memsw.limit_in_bytes; echo 0 > $$d/memory.swappiness; \
  mkdir -p $$d/sessions; chown USER $$d/sessions $$d/sessions/cgroup.procs $$d/sessions/tasks'
[Install]
WantedBy=multi-user.target
```

The setup prints it with `USER` and the sizes filled in. **The owner's step:** save it and run
`sudo cp afclaude-memory.service /etc/systemd/system/ && sudo systemctl enable --now afclaude-memory`, then re-run the kit
install command the dashboard already shows (new `ka_resume.sh`).

Then `ka_resume.sh` puts the session into `afclaude/sessions` before it starts Claude and sets
`CLAUDE_CODE_TOOL_MEMORY_LIMIT` (the session cap) and `CLAUDE_CODE_WARN_MEMORY_FREE_GIB`. The kernel now enforces the caps at
once, without swapping, even if our guard is dead. Claude's own cap kills tool commands, not the session.

To verify first (stage 5 begins with this): Claude Code creates its tool cgroup below its own on v1; an unprivileged
`cgroup.procs` write works; `systemctl daemon-reload` doesn't move the sessions back out (known on v1, so the guard checks
membership every pass). `systemctl set-property user-N.slice MemoryLimit=` is shorter but caps the owner's shells too and sets no
swap limit, so it would thrash first.

### Layer C: optional

- `vm.swappiness=10` (root; affects every service).
- A shared total for containers and sessions: `cgroup_parent: /afclaude` in compose (default empty, so Coolify and other
  installs are unaffected).
- A memory view on the dashboard (use per session and container, recent guard events).

## Numbers

R = the host's RAM. Each is a setting (DB, with these formulas as defaults); container limits are compose env variables.

| Setting | Formula | 24 GB | 8 GB |
| --- | --- | --- | --- |
| Reserve for the rest of the host | R/4 | 6 GB | 2 GB |
| All sessions together (guard and cgroup) | R/2 | 12 GB | 4 GB |
| Tool commands of one session | R/4, at least 2 GB | 6 GB | 2 GB |
| Floor of `MemAvailable` | R/8 | 3 GB | 1 GB |
| `ulimit -d` of one tool process | max(8 GB, R/3) | 8 GB | 8 GB (the guard acts first) |
| runner / mcp / web / quickview | fixed | 2 GB / 1 GB / 256 MB / 64 MB | same |
| Isolated chat or build container | R/6 | 4 GB | 1.3 GB |

The limits are caps, not reservations: together they may exceed R, and the floor is what protects the host then.

## When a limit is hit

- Only the runaway tool subtree dies (or one container process; `restart: unless-stopped` covers a dead main process).
  The task-manager's `claude` process is never the guard's target; in-process subagents live on with it.
- The worker sees a failed command (exit 137 or `MemoryError`) and, through a PostToolUse hook, one line: what the guard
  ended, how big it was, which limit, and "don't just run it again; find the growth".
- The owner gets a plain notice: "AFClaude ended a runaway command (`<program>`, 6 GB) in project X. Work goes on." The runner
  builds it from the guard's event file in the data folder; container OOM kills (cgroup `oom_kill` counts, `docker inspect`
  `OOMKilled`) get the same kind of notice.
- A kill is the guard working, so automation is not paused. The same session hitting a limit 3 times in an hour does alert.
- **Fail-fast for the guard (D-234, D-235).** The guard writes a heartbeat to the data folder every 5 s. The runner checks it
  while any session is alive: older than 60 s means an alert and `automation_paused` with the reason. The same when the guard
  cannot end a victim in 60 s (after 10 s it already takes the next one), or (layer B) a session is outside the cgroup or Claude
  reports no tool cgroup. A new run does not start without a live guard. The dashboard's host check shows guard and cgroup.

## Stages (one worker each)

| # | What | Files | Tests | Model | Live gate / keep-alive code |
| --- | --- | --- | --- | --- | --- |
| 1 | Container limits, `oom_score_adj` for runner job children, build pre-check | `docker/compose*.yml`, `runner.py`, `runner_jobs.py`, `tools/deploy.py`, `testenv.py`, README | compose values parsed; adj of a spawned child; deploy refuses when low | Sonnet | runner: yes |
| 2 | Memory guard, reusing memcap's process code | `memory_guard.py`, `tools/memcap.py`, `mypy.ini` | fake `/proc`, signal helper patched; victim choice; never outside the marker; one 300 MB real run in a private PID namespace | Opus | no (nothing starts it yet) |
| 3 (built, below) | Heartbeat check, alert and pause, owner notice, settings | `runner.py`, `actions.py`, `store.py` (additive), `status_snapshot.py`, `hostcheck.py` | stale heartbeat pauses; events become one notice each | Opus | yes |
| 4 (built, parts a and b below) | Session side: env file, PostToolUse line, guard start | `claude_home/settings.json`, `claudehome.py`, a small hook script | settings merge; hook output; a throwaway session shows adj 900 and `ulimit` | Sonnet | affects every new session |
| 5 (built, below; no cgroup) | The six cases measured against stages 1 to 4; only for a gap that matters: the cgroup through the host kit's install | `ka_resume.sh`, `docker/host-kit/host_exec.py`, `host.py`, `setup_steps.py` | generated unit and run script; verification above on the host after the owner step | Opus | yes (launch) |

Order 1, 2, 3, 4, 5. Turn the pause in stage 3 on only after stage 4 has started the guard. Stage 1 alone protects the host
from the containers; stages 2 to 4 cover the case that happened; stage 5 makes it hold even without the guard.

## Stage 4, part a (built, not installed): the tool-shell limit and the line to the worker

`docker/host-kit/session_limit.sh` and two local hooks in the kit's `afclaude` (kit 16). This replaces the "`ulimit -S -d` =
max(8 GB, R/3)" of layer A and the table below: the limit is hard, 3/4 of the session cap (24 GB host: 4.4 GB). Smallest
`RLIMIT_DATA` each tool still passes with / its peak data size unlimited (4 cores, MB): node start 327 / 304, git on this
repo (status, log -p, grep, pack-objects) 119 / 104, the largest Python suite (test_cutover_5e) 39 / 47, mypy --strict
over mypy.ini 359 / 345; on the rebuilt dashboard (6b) the type check 2563 / 2363, `npm test` 582 / 1428, the preview
build 359 / 348. The limit follows `session_mb` of `memory_guard_limits.json` (D-663); a change holds for sessions that
start afterwards. An install with little memory can raise `session_mb` for big builds (8 GB: the formula gives 1.5 GB,
below the type check of the rebuilt dashboard). `RLIMIT_DATA` counts per process. `claude` itself run from a tool command sizes its reservations to the
limit (6.5 GB unlimited, still runs under 512 MB for its help subcommands; a headless model call under it: not tried).
Not covered by this limit (the guard does, stage 5): hooks, MCP servers, shared memory and tmpfs, what a daemon starts; not at all: a tool that needs more than the limit
on a small host (the type check of the rebuilt dashboard needs more than the 8 GB host's 1.5 GB). Two kinds of programs notice the limit
earlier: threads (Python stops at about 550 threads of 8 MB stack), and Java, which takes the maximum of its heap from the
machine's memory, here 5.9 GB and so above the 4.4 GB: a big Java program fails instead of collecting its garbage, unless it gets `-Xmx`. Part b (the launch side)
starts the guard.

## Stage 4, part b (built, not installed): the guard and the launch

`memory_guard.py`, `memcap.py` and `docker/host-kit/guard_start.py` ship in kit 16 and run only from there (D-338).

**Start.** `ka_resume.sh` with `--config-dir` first runs `guard_start.py ensure`. If the guard of this kit version runs with the
folders host.json names now and its heartbeat is at most 15 s old, that is all (0.1 s). Otherwise, one launch at a time:

1. `memory_guard.py --check`: could the new one run? If not, the old one stays and the launch ends with the reason.
2. The old guard and its keeper end (SIGTERM, after 10 s SIGKILL): one of another kit version or with other folders, one that
   hangs, one that lost its keeper. Only processes that run out of this install's kit folders are touched.
3. The keeper starts: a process of its own session, child of init, with a clean environment and `oom_score_adj` 0. It starts the
   guard; the launch goes on at the first heartbeat of a process that really is a guard for these folders. The file alone
   counts for nothing: a container can write it.

All of it ends within 60 s (the callers wait 120 s). In the trial the change from one kit version to the next left 0.2 s without a
guard; the event file shows `stopped` and `started`.

**Keeper.** Guard ended with exit 1, by a signal, or by somebody's SIGTERM: again after 1, 2, 5, 15, 30 s; the sixth failure in a
row ends the keeper until the next launch (ten minutes of running start the count again). Exit 2 (arguments, limits file) ends
it at once. "Already running" ends it too; that other guard counts if it watches the same folders. Its own log and the
guard's output: `<share>/afclaude/memory_guard.log`, 256 KB and the same in `.1`.

**No guard.** No session is started (the phone message is the exception, stage 3): exit 1, the reason first on stderr, which the runner treats like every failed launch today
(`launcher-failed`: alert and pause for a keep-alive start; an alert for a dispatcher continue; the inbox message is marked failed). A
message into a session that already runs still goes out, with the reason on stderr (and so in the runner's log): held back, a save or
stop message would leave the session as unprotected and unsupervised as well. The same check brings the guard to sessions that
were started before the install.

**Folders.** One guard, all of host.json's `config_dirs` that exist, one data folder: `data`, the first. A move lists the old folder
there and the new one in `data_dirs`; until the narrowing (`--drop-data`) heartbeat, events and limits are in the old one, also
for the tool-shell limit of part a. Then the next launch replaces the guard. The guard opens nothing in the data folder through a link.

**Who has the marks** (config folder and `CLAUDE_GUARD_DISABLE=1`; `test_guard_start.Paths`):

| Launch path | Marks |
| --- | --- |
| `keepalive.fire`: starts, continues, inbox answers, reviews, compaction, new task-managers | both |
| `phone_push.send` (the phone message) | both |
| `hostcheck.haiku_turn`: the end-to-end check and `validate --resume-turn` | both |
| any of these in the default Claude folder (an old install, the owner's own stalled session) | only the second: naming `~/.claude` would make Claude read another `.claude.json`; not covered, said on stderr; the owner's own sessions get no limits (D-663) |
| headless `claude -p` over the bridge: window pings, `/usage`, inbox triage, usage judgement, model probe, `rc-send`; `claude agents`, `stop`, `auth status`, `doctor` | none: they use the login and usage cache of the default folder, and have no tool that starts a process |
| `ka_resume.sh` out of a checkout (tests, the bridge from before the kit) | as given, but no guard is started; said on stderr |

**The way back**, all on the host: a limits file that can't be used is deleted (`memory_guard_limits.json` in the data folder), the
next launch works again; a guard that can't run at all: the install of a kit whose guard fails its check stops with the
old kit in place, and otherwise the `cp ... && ln -sfn ...` line the install printed goes back to the kit before, then
`guard_start.py stop` of the new kit, which it printed too, ends its guard (one left running does no harm).

**The owner's one command** for parts a and b, on the host, in AFClaude's checkout, after the deploy of this code (the deployed code
accepts kit 15; the older code does not accept kit 16):

    docker/install_host_bridge.sh

It takes everything else from the install that is there. Then `docker exec afclaude-runner afclaude setup --reapply` puts the two hooks of part a into AFClaude's
Claude folder. A host that keeps its old kit launches as before; the host check warns that the kit is old.

**Tried** with a kit, data, config folder and tmux server of its own, the real Claude Code 2.1.358 and a scripted local API in place of
the model: Bash, background Bash and a subagent's Bash at `oom_score_adj` 900 with 4.4 GB `RLIMIT_DATA`; a headless
`claude -p` under that limit answers; a command above `session_mb` 300 ended at 353 MB and the worker got its line; the guard outlived
the session and its tmux server.

**After the install, to look at once:**

1. The host check says kit 16; the next launch leaves "memory guard started" in the runner's log.
2. `memory_guard.json` in the data folder is a few seconds old and lists the running sessions, also those from before.
3. In a new session, `grep 'data size' /proc/self/limits; cat /proc/self/oom_score_adj` in Bash, a subagent and Monitor (not tried).
4. The bridge call returns at once (the keeper holds no pipe of the ssh connection) and the guard is still there an hour after it,
   also when the launching ssh session has ended.
5. After a reboot, the first launch starts it again.

## Stage 3 (built, not deployed): the runner's look at the guard

`memory_watch.py`, the runner's `memory_watch` job, every minute, also while paused. It only acts with kit 16 or newer: with an older
kit nothing pauses, and the host check says "the memory protection waits for the kit install".

| What it finds | What follows |
| --- | --- |
| Heartbeat older than 60 s, none, `stopped` or a dry run, while a session with AFClaude's own Claude folder runs | the kit gets one try to bring the guard back (`guard-ensure`: a new bridge command without arguments, `guard_start.py ensure` for all folders of host.json). It works: a line in the job's log. It does not: alert and pause. While paused it tries again every 10 minutes, after the pause is lifted at once |
| Brought back twice within an hour | alert and pause |
| Events `not_ended`, `error`; `limits_error` in the heartbeat; an event line or a file that can't be read; a saved limit that does not fit this host | alert and pause |
| A bridge that does not answer when the guard has to be brought back | alert and pause, if the last host check saw kit 16; else a line in the log |
| `ended` | one notice for the owner, no pause. The same program in the same project: one in 24 hours, the next one says how often it happened meanwhile; more than 5 different ones in 24 hours: one last notice that says so |
| The same session at a limit 3 times within an hour; `no_victim` | alert, no pause; the same one again after 6 hours |
| `outside` (a command in a tmux server a session started, above the session cap, that may be the owner's) | alert, no pause; again after 6 hours |

**Notice.** "AFClaude ended a command that used too much memory": 'AFClaude ended the program "python3" in the project X: it had grown to
6.2 GB. The commands of one Claude session may use 6 GB together, so that the server keeps answering. The work goes on.' Never the
command line: the guard no longer writes it into its event file either.

**Settings** (registry, section host; "auto" is the formula above; the job writes what is set into `memory_guard_limits.json`, whole or
not at all, so a file written by hand is replaced within a minute): `memory_session_mb` 1024 to all of the host's memory,
`memory_total_mb` the same, `memory_floor_mb` 256 to a quarter of it, `memory_procs` 100 to 10000. Anything else is refused when it is set.
The guard takes a change over at once, the limit of one command holds for sessions that start afterwards.

**Kills in containers.** The runner reads its own container's `oom_kill` count (cgroup v1 and v2): one notice in 24 hours. It can't see the
mcp, web and quickview containers or a session's own containers that the kernel ended (`docker inspect` needs the docker socket, which AFClaude's containers
don't get), nor its own death (the next start reports the unclean exit, D-257). With another install's data folder first in host.json it
sees neither events nor heartbeat, only whether the guard runs.

**The phone message** starts with `--push-only` from kit 16 on: the push tool and nothing else, no MCP server; a hook of `ka_resume.sh` does the
waiting that a Bash `sleep` did. So it can start no process, and goes out without a guard as well, with the reason on stderr. Tried
with Claude Code 2.1.358 and a scripted local API, headless: only the push tool is offered, the hook holds the call back. Not tried: a real
phone. **To look at after the install:** the first phone message arrives.

## Stage 5: the six cases against what is built (built, not installed)

Read of the evidence: **run** = a real process, small, in a PID namespace of its own (`test_memory_cases.py`, `RealRun` in
`test_memory_guard.py`; session cap 200 MB, one process 100 MB); **fake** = the real code against a made-up `/proc`, program or
daemon (`test_memory_guard.py: Proofs`, `test_tool_shim.py`); **reasoned** = not tried. One process can touch 7 to 8.5 GB a
second here, four together about 30 (measured with 100 MB each).

| Case | Held by | How fast | Evidence |
| --- | --- | --- | --- |
| 1 one process, its own memory | kernel: hard `RLIMIT_DATA` (24 GB host: 4.4 GB) | at once, also with no guard | run |
| 1 one process, shared pages (`mmap` shared, not "data") | guard | next look: 0.1 s when memory falls fast, else 0.5 s | run |
| 2 many processes | guard: session cap, total cap, floor; each one has the hard limit | the same | run |
| 2 fork bomb | guard: more than 500 processes, the whole command | 0.5 s | run (cap 40) |
| 3 `setsid`, `nohup`, double fork | guard: marks in the environment | as 2 | run |
| 3 the same with `env -i`, at once | guard: the hard limits as a mark | as 2 | run |
| 3 a tmux server of its own, also under `env -i` | guard: the server is a session's and nobody ever attached | as 2 | run |
| 3 the same once somebody attached, or from an ssh login | hard limit per process; the guard only reports it, the runner alerts | - | fake |
| 3 plain `tmux new` | `TMUX_TMPDIR`: a server of the sessions' own, so the row above | as 2 | run (the server), fake (the variable) |
| 3 `systemd-run --user` | kit's `systemd-run` adds the hard limits; guard knows them | as 2 | fake |
| 3 `at` | guard: `at` keeps the marks; no hard limit | as 2 | fake |
| 3 `at` with `env -i`, cron, a systemd unit file | **not held**: no trace of the session. At the floor other commands end, then an alert | - | reasoned |
| 4 `docker run`, `create`, `compose`, also in scripts | kernel: the container's memory limit (kit's `docker`), and the guard for the sum | at once; the sum as 2 | fake |
| 4 `docker update` | the limit in its request, for what it asks for; the rest of the container stays as it is | at once | fake |
| 4 `docker-compose` as a program of its own | the same program as `docker compose`, the same way through the kit | at once | run (the real program, a made-up daemon) |
| 4 `podman` | it has no daemon: its containers inherit the hard limits, by which the guard knows them | as 2 | reasoned (not on this host) |
| 4 image build, steps (BuildKit) | guard: ends the build command, its steps end with it | as 2 | fake; that they end with it: reasoned |
| 4 image build, the old builder | the limit in its request | at once | fake |
| 4 docker by its full path, `env -i docker`, a library on docker's socket | **not held**: the container has no limit and no note. At the floor as cron | - | reasoned |
| 4 `sudo docker` | **not held**: `sudo` sets its own PATH, so the kit's `docker` is not found; a kit's `sudo` would have to read every command of root's. As the row above | - | reasoned |
| 4 `docker start` of a container made elsewhere | **not held**: it starts with the limits it was made with. It may be the owner's own service, and a limit put on it would stay after the session | - | reasoned |
| 4 containers after their session has ended | each keeps its own limit; they count to nobody | - | fake |
| any: `sudo COMMAND` | hard limit per process; the guard may not signal root's processes: alert and pause | as 2 | reasoned |
| 5 a file in `/dev/shm`, a memfd, still open for writing | guard: counts to its writer | as 2 | run (memfd) |
| 5 written and closed | at the floor the guard ends the command that has just written it | two looks | fake |
| 5 a tmpfs mounted in a namespace of its own | at the floor as "written and closed" | two looks | reasoned |
| 5 System V shared memory | while attached it counts to who has it; left behind it stays, as files do | as 2 | reasoned |
| 5 files left lying there | the size of the mounts: `/dev/shm` half, `/run/user/UID` a tenth of the memory | - | reasoned |
| any: memory of `claude` itself | **not held**: the guard never ends it; it counts for the floor only | - | reasoned |
| 6 guard ended | keeper: starts it again after 1 s | 1 s | run |
| 6 guard stopped or hanging | keeper: ended after 15 to 20 s, then started again | about 20 s | run (shorter times) |
| 6 keeper gone too | runner's `memory_watch`; no new session starts without a guard | 60 to 120 s | run, fake |
| 6 guard starved | it needs no new memory for a look (4 ms here) and is not the kernel's victim | - | run |

While no guard runs, case 1 and every container keep their limits. The sum of many processes, shared memory and the number of
processes are held by nothing for that time.

**The proofs** (never the owner's: every one has its counter-test).

- *Hard limits.* `afclaude hook session-limit` hands over a number of KB that is 659 modulo 1024, with core dumps at 0. A process
  can't raise either, passes both on, and loses them neither by `env -i` nor by leaving the tree. A command that lowers its own
  data limit loses the mark (and has the lower limit). What has only this mark names no session: it counts to the only one that runs, else
  to the one whose commands use most, so that no session gets its cap twice. The mark says "an AFClaude", not which: with two installs on one
  host the guard of one can end such a command of the other's. They prove nothing below a tmux server, an sshd or another claude.
- *tmux.* The server's own environment (or its limits) says that a tool command started it; tmux itself says that nobody ever
  attached to that tmux session; the pane does not come from an ssh login. tmux is asked again right before the end.
- *Containers.* The kit's `docker` writes the id docker gave into `<share>/afclaude/containers/`, before the container can run. A label
  would not do: `docker commit` hands it on to images. Only while the session that made it runs; afterwards the container may be a
  service the owner wants, and keeps just its limit. In another PID namespace (`unshare --mount-proc`) the session can't be named: the
  container has its limit and counts to nobody. One the guard ended stays off, whatever its restart policy (docker takes the kill for a
  stop by hand; `always` holds again once docker itself is started anew): the owner's notice names the container and says so.
- *Builds.* Every program on the host that is building with docker belongs to a session. With one other, nothing is counted.

**What counts.** A process's own pages, shared memory and swap, not the pages of files: the kernel takes those back. Before something is ended
for a cap, pages that several processes share are counted once (`Pss`; for a container its cgroup's own count); at the floor the guard
doesn't stop to ask. When it finds nothing to end there, the alert names the biggest program outside the sessions.

**Docker, how.** The kit's `docker`, `docker-compose` and `systemd-run` are `docker/host-kit/tool_shim.py`; `session_limit.sh` puts the kit in front of PATH. The
real docker talks to a private socket of that one call, and only the requests "create a container" and "update" are changed: memory at most the
limit of a tool command, no swap on top, 2048 processes, `oom_score_adj` 500. So the options of `run` and compose files need no
reading, and compose sees no difference (its own hash of a service stays, so nothing is made anew). What asks for more
gets the limit and a warning from docker. What can't be judged is refused with a reason: an unknown option before the docker
command, a daemon on a local TCP port, a swarm service, a request that is not understood. Tried with the real docker client and
daemon for reading commands only (0.08 s). `tools/deploy.py` takes the real docker, and AFClaude's own containers are
left alone by name if they bring a limit. AFClaude's containers still have no docker socket: the guard, on the host, uses it to end
a noted container and for nothing else. Lost: `docker buildx use` of a builder saved for one address does not hold for a call
from a session (`--builder NAME` does).

**tmux for sessions.** A tool command's plain `tmux` no longer reaches the default server, where the owner's and AFClaude's sessions
are: `tmux -S /tmp/tmux-$(id -u)/default ls` does. The owner reaches a session's with
`TMUX_TMPDIR=~/.local/share/afclaude/tmux tmux attach`.

**Is a gap left that needs the kernel's cgroup?** No. What it would add over the above: the sum of all commands and shared memory
hold at once and without the guard. For that to matter, the guard has to hang and four or more processes near their 4.4 GB have to
run in the same 20 s; the machine's swap is still in between. It would not hold what is open above: cron, `at`, systemd units and
containers run outside a session's cgroup too. What it takes: root once per host, since on cgroup v1 the memory folder belongs to root (the kit's
install runs as the user), for the unit under "First version" of layer B, and `ka_resume.sh` putting each session into it. On a host
with cgroup v2 systemd usually hands the memory controller to the user, and it would work without root (not tried).
Recommendation: don't build it; look again if the runner ever reports "the memory guard is not running" or "keeps stopping".

**After the install, to look at as well** (never tried with the real thing): `docker run --rm alpine cat /sys/fs/cgroup/memory/memory.limit_in_bytes` in
a session's Bash gives the limit; a `docker compose up` and a `docker build` work; `systemd-run --user --wait grep 'data size' /proc/self/limits`
shows it; `docker` and `afclaude tasks` in a session answer as before.

## Open questions for the owner

1. Answered (D-666): no step by hand and no extra container (D-668); see layer B.
2. Settled by the task-manager as recommended (D-663): should the guard also end runaway commands of Claude sessions you start yourself? Recommendation: no, only sessions
   AFClaude started; yours get no limits from AFClaude.
3. Settled by the task-manager as recommended (D-663): are these sizes right: a quarter of the memory always left for everything else, all sessions together at most half, one
   session's commands at most a quarter? Recommendation: yes, changeable in settings.
