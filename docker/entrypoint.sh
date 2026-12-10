#!/bin/sh
# Entrypoint of the AFClaude containers (PID 1 is tini); one image, two layouts (D-339, AFCLAUDE_LAYOUT):
#   single (the default until the K7 cut-over)  one container, the runner service only (docker/compose.yml); the runner
#                                supervises the inbox API and no master key is checked (nothing uses it yet)
#   services                     three services from one image (docker/compose.services.yml sets AFCLAUDE_LAYOUT=services):
#   afclaude-entrypoint [runner]   the runner service (compose's default command; no argument = runner)
#   afclaude-entrypoint mcp        the MCP service: `afclaude mcp serve` (HTTP on an internal port)
#   afclaude-entrypoint web        the web service: `afclaude web serve` (/health + the inbox API on a unix socket)
# Every service first refuses an unmounted data directory (service.py check-mount, before any migration or
# write) and, in the services layout, loads the master key (K3: service.py ensure-key here, and again inside the
# long-running process, which keeps the key); a refusal exits 78 with the message in `docker logs`. Only the runner
# service migrates the schema and imports the prompt defaults (once, before it starts); mcp and web wait for it
# (compose: depends_on healthy) and then check the schema themselves (/health).
# A move fence (phase 5c B6: this install moved to another server, read-only for good) makes every service idle
# right after the mount check (`store.py fence-status` exits 77): `sleep infinity`, unhealthy with the fence's words,
# no restart loop. A rollback's fence (76) keeps the exit-and-restart branch below.
# The rest of this header describes the runner service:
#   AFCLAUDE_SCHEDULER=runner  the resident runner (runner.py serve, phase 3a S8): this script
#                              `exec`s it, so it is tini's only child and `docker stop`'s SIGTERM
#                              reaches it directly (its clean exit within compose's 90-s stop grace);
#                              no cron. The runner owns every job (runner.JOBS; the inbox API is its
#                              supervised child). Its own loop watchdog exits the process when the
#                              loop is stuck, and `restart: unless-stopped` starts the container again
#   AFCLAUDE_SCHEDULER=off     (default) nothing is scheduled; the container only idles, so
#                              `docker exec` works (tests, the MCP server, manual runs)
# (phase 3a S9 removed the rollback mode `legacy`, supercronic and its crontabs, and the alias `on`)
set -eu
D="${AFCLAUDE_APP:-/app}"   # where the image keeps the code (the override is for the tests)
SVC="${1:-runner}"
case "$SVC" in
  runner|mcp|web) ;;
  *) echo "afclaude: unknown service ${SVC} (runner, mcp or web)" >&2; exit 2 ;;
esac
LAYOUT="${AFCLAUDE_LAYOUT:-single}"
case "$LAYOUT" in
  single|services) ;;
  *) echo "afclaude: AFCLAUDE_LAYOUT must be single or services, not ${LAYOUT}" >&2; exit 2 ;;
esac
if [ "$LAYOUT" = single ] && [ "$SVC" != runner ]; then
  echo "afclaude: the ${SVC} service needs AFCLAUDE_LAYOUT=services (docker/compose.services.yml)" >&2; exit 2
fi
# The data directory must be a mounted volume (AFCLAUDE_DATA, no default: D-180/D-187); nothing is written before.
python3 "$D/service.py" check-mount "$SVC" || exit $?
rc=0
python3 "$D/store.py" fence-status >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 77 ]; then
  echo "afclaude: $(python3 "$D/store.py" fence-status 2>&1 || true)" >&2
  echo "afclaude: the ${SVC} service does not start: idling, unhealthy (docker compose down on this server; see backup.py unfence only for an aborted move)" >&2
  exec sleep infinity
fi
case "$SVC" in
  mcp)
    python3 "$D/service.py" ensure-key mcp || exit $?
    exec python3 -u "$D/mcp_service.py" serve
    ;;
  web)
    python3 "$D/service.py" ensure-key web || exit $?
    exec python3 -u "$D/web.py" serve
    ;;
esac
# The mode first, before migrate: an unknown one (e.g. a stale `on` after phase 3a S9) must not exit,
# or `restart: unless-stopped` loops silently through migrate/import-prompts. It alerts the owner out of
# the DB (the fallback file + a push, as a failed migrate does) and idles, unhealthy (`runner.py health`).
MODE="${AFCLAUDE_SCHEDULER:-off}"
case "$MODE" in
  runner|off) ;;
  *)
    echo "afclaude: AFCLAUDE_SCHEDULER must be runner or off, not ${MODE}: not starting; idling, unhealthy" >&2
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import store; store.alert_once(store.fallback_path(), sys.argv[2], sys.argv[3], "entrypoint")' "$D" \
      "AFClaude: unknown AFCLAUDE_SCHEDULER=${MODE}" \
      "The container idles instead of starting the runner. Set AFCLAUDE_SCHEDULER=runner (or off) in docker/.env, then docker compose up -d. (phase 3a S9 removed the modes on and legacy.)" \
      >&2 || true
    exec sleep infinity
    ;;
esac
# Strict host key checking against the host's own public host key (mounted read-only by
# compose.host-mounts.yml until the bridge files move into the data directory, K6). Without it the
# bridge is not configured: every host call then fails loudly on use, and the runner's host checks say so.
KH="${AFCLAUDE_BRIDGE_KNOWN_HOSTS:-/tmp/afclaude_known_hosts}"
HOSTKEY="${AFCLAUDE_HOST_PUBKEY:-/run/host_ssh/ssh_host_ed25519_key.pub}"
if [ -f "$HOSTKEY" ]; then
  printf 'afclaude-host %s\n' "$(cut -d' ' -f1,2 "$HOSTKEY")" >"$KH"
else
  echo "afclaude: no host key at ${HOSTKEY}: the host bridge is not configured (host calls will fail)" >&2
fi
mkdir -p "${KEEPALIVE_STATE_DIR:?}"
# Phase 4b Q1: the explicit schema step. A non-additive change (store.MIGRATIONS; v5 rebuilds `decisions`)
# never runs on connect(): until this has run, code at the new version can't write the tables the migration
# changes (MigrationNeeded; everything else stays writable, so the host's deploy.py can drain and the old
# container keeps running meanwhile), and after it code at the old version can't write at all (SchemaTooNew),
# so it runs first and alone: the old container is gone by now and the runner has not started. It copies the DB to <db>.v<old>-<utc>.bak before changing anything
# (an unchanged DB that already has such a copy gets no second one) and is a no-op when the DB is current.
# Exit 3 = no database yet (a first install): the start goes on. Any other failure alerts the owner itself
# (store.py: the fallback alert file + a push, the DB being unwritable) and the container then IDLES instead of
# starting the runner: a runner on a read-only DB crashes at boot, the container exits, `restart: unless-stopped`
# loops, and every loop would run migrate again. Idle, it stays up and unhealthy: `runner.py health` reports the
# schema state, `docker exec` works for the fix, and the next container start retries the migration (D-235).
rc=0
python3 "$D/store.py" migrate >>"$D/data/migrate.log" 2>&1 || rc=$?
if [ "$rc" -eq 3 ]; then
  echo "afclaude: store migrate: no database yet (a first install), nothing to migrate" >&2
elif [ "$rc" -eq 76 ]; then
  # phase 5c B5: a rollback holds the maintenance fence (<db>.maintenance). Not a failure and no alert (a fence older
  # than 30 min was alerted once by migrate itself): exit, so `restart: unless-stopped` starts the container again
  # after its backoff, until the fence has ended. Nothing below (import-prompts, prompts migrate, ensure-key, the
  # runner) runs against a database that is being swapped.
  echo "afclaude: the database is in maintenance (a rollback, see data/migrate.log): exiting 76, the container restarts after the maintenance" >&2
  exit 76
elif [ "$rc" -eq 77 ]; then
  echo "afclaude: this install moved to another server (a move fence appeared during the start, see data/migrate.log): idling, unhealthy" >&2
  exec sleep infinity
elif [ "$rc" -ne 0 ]; then
  echo "afclaude: store migrate FAILED (exit $rc, see data/migrate.log; the owner was alerted): not starting the scheduler; idling, unhealthy, until the next container start" >&2
  exec sleep infinity
fi
# D-227: every deploy (`docker compose up -d --build`, i.e. every container start) imports
# prompts/*.md into prompt_defaults, so the DB always has what is currently deployed (prompts
# still ship as files, D-169; prompt_overrides holds the owner's edits). Now that data/ is
# mounted, the DB is reachable if it exists at all; a first install has none yet (store.py init
# is the explicit, separate first-install step), and any other DB problem is store.py's own
# DB error path (logged + alerted via the fallback file). Either way this must never fail the
# container start, so its exit status is never allowed to trip `set -e`.
python3 "$D/store.py" import-prompts >>"$D/data/import_prompts.log" 2>&1 \
  || echo "afclaude: prompt defaults import did not complete this start (see data/import_prompts.log)" >&2
# Phase 4a P3: the prompt variables of the project at this checkout (AFClaude itself) are seeded
# after the defaults import, only where a project never had a value (idempotent, audited as
# runner:deploy). Same rule as above: never fails the container start; until it has run, a
# session message or the SessionStart hook that needs those values errors visibly instead of
# going out without them (prompts.NotMigrated).
python3 "$D/prompts.py" migrate --deploy >>"$D/data/import_prompts.log" 2>&1 \
  || {
    echo "afclaude: prompt variables migrate did not complete this start (see data/import_prompts.log)" >&2
    # not fatal for the start, but never silent either (D-235; in `off` mode nothing else would say so)
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import store; store.alert_once(store.fallback_path(), sys.argv[2], sys.argv[3], "entrypoint")' "$D" \
      "AFClaude: the prompt variables migrate failed at start" \
      "prompts.py migrate --deploy did not complete (see data/import_prompts.log in the data directory). The container started anyway; a session message or hook that needs those values errors until it is fixed (a missing AFCLAUDE_HOST_REPO is the usual cause)." \
      >&2 || true
  }
# K3/K4 (services layout only, D-339): the master key (created once under a lock, or from AFCLAUDE_MASTER_KEY)
# must load and match the DB before the runner starts or the container idles; `serve` loads it again for its own process. A DB that
# does not exist yet (a first install) has no check to match: the start goes on, as for the migration above.
if [ "$rc" -ne 3 ] && [ "$LAYOUT" = services ]; then
  python3 "$D/service.py" ensure-key runner || exit $?
fi
case "$MODE" in
  runner)
    echo "afclaude: scheduler RUNNER ($(date -u +%FT%TZ))"
    # the runner is the container's main process (its stdout is docker logs; it writes
    # data/runner.log itself). No shell stays behind: a stuck loop is the runner's own watchdog
    # thread (exit 70), a crash its exit code; either ends the container and
    # `restart: unless-stopped` starts it again (the next boot alerts + pauses, D-257).
    exec python3 -u "$D/runner.py" serve
    ;;
  off)
    echo "afclaude: scheduler OFF ($(date -u +%FT%TZ)); idling"
    exec sleep infinity
    ;;
esac
