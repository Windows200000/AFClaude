#!/usr/bin/env bash
# Rollback rehearsal on a COPY of the live data, in one command (the guide's 11 steps, checked by the script).
#
#   bash tools/rollback_rehearsal.sh [--scratch DIR] [--keep] [--print-only] [--help]
#
# Run it yourself at a plain terminal: the rollback tooling refuses agent sessions on purpose (role check), and this
# script does not go around that. The live data folder is only READ (mounted read-only into the one-off container
# that makes the bundle); every write goes to the scratch folder. The live containers are not touched: their start
# times are compared before and after. --print-only echoes the docker commands without running anything.
# A scratch folder left by an earlier run (a failed one is kept for its log) is removed at the start of the next run,
# but only when it is recognisably this script's own (see own_scratch); any other existing folder is refused.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNNER=afclaude-runner
MARKER=.rollback-rehearsal-scratch      # written into the scratch folder: "this script made me"
SCRATCH_DEFAULT="$(dirname "$HERE")-rehearsal"      # next to the repo folder, e.g. <repo>-rehearsal
S="$SCRATCH_DEFAULT"
KEEP=0
PRINT_ONLY=0

usage() {
    cat <<EOF
Rollback rehearsal on a copy of the live data (about 5 to 10 minutes, needs about 3x the data folder free).
  --scratch DIR   scratch folder (default $SCRATCH_DEFAULT; a leftover of an earlier run of this script is
                  removed first, anything else at that path is refused)
  --keep          keep the scratch folder after a pass too
  --print-only    print the docker commands, run nothing
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --scratch) [ $# -ge 2 ] || { echo "--scratch needs a folder" >&2; exit 2; }; S="$2"; shift 2 ;;
        --keep) KEEP=1; shift ;;
        --print-only) PRINT_ONLY=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done
case "$S" in /*) ;; *) S="$PWD/$S" ;; esac

STEP=0
LOG=""
PLACE_IMG='$IMAGE'
PLACE_LIVE='$LIVE_DATA'

# --- logging -----------------------------------------------------------------------------------------------------
say() { printf '%s\n' "$*"; if [ -n "$LOG" ] && [ -f "$LOG" ]; then printf '%s\n' "$*" >>"$LOG"; fi; }
note() { if [ -n "$LOG" ] && [ -f "$LOG" ]; then printf '%s\n' "$*" >>"$LOG"; fi; }
ok() { say "Step $STEP: OK  $*"; }
fail() {
    say "Step $STEP: FAILED: $*"
    say ""
    say "Rehearsal failed at step $STEP"
    if [ -n "$LOG" ] && [ -f "$LOG" ]; then
        say "The scratch folder is kept: $S"
        say "Send me the log file $LOG"
    fi
    exit 1
}
begin() { STEP=$1; note ""; note "=== step $1: $2 ($(date -u +%FT%TZ))"; }

# --- helpers -----------------------------------------------------------------------------------------------------
# jget FILE a.b.c -> the JSON value (null/true/false/number/"text") at that path, "missing" when absent
jget() {
    python3 -I - "$1" "$2" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception as e:
    print("unreadable:", e); sys.exit(0)
for k in sys.argv[2].split("."):
    if isinstance(d, dict) and k in d:
        d = d[k]
    else:
        print("missing"); sys.exit(0)
print(json.dumps(d))
PY
}
unq() { local v="${1#\"}"; printf '%s' "${v%\"}"; }
epoch_of() { date -u -d "$1" +%s; }
iso_of() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

# every one-off container: the runner's limits, no swap, ended first when the host runs short (D-659)
LIMITS=(--memory 2g --memory-swap 2g --pids-limit 512 --oom-score-adj 500)
# dock NAME DOCKER-ARGS... IMAGE SCRIPT-ARGS...: a one-off container of the runner's image; stdout to $S/log/NAME.json,
# stderr to $S/log/NAME.err, both copied to the log; returns the exit code
dock() {
    local name="$1"; shift
    local -a cmd=(docker run --rm "${LIMITS[@]}" --user "$(id -u):$(id -g)" --entrypoint python3 "$@")
    note "--- $name: ${cmd[*]}"
    local rc=0
    "${cmd[@]}" >"$S/log/$name.json" 2>"$S/log/$name.err" || rc=$?
    note "exit code: $rc"
    note "stdout:"; cat "$S/log/$name.json" >>"$LOG"
    note "stderr:"; cat "$S/log/$name.err" >>"$LOG"
    return $rc
}
need_ok() { # NAME RC what
    if [ "$2" -ne 0 ]; then
        local why; why="$(tail -n 3 "$S/log/$1.err" | tr '\n' ' ')"
        fail "$3 exited with code $2: ${why:-no message}"
    fi
}
need_eq() { # FILE path expected what
    local got; got="$(jget "$1" "$2")"
    [ "$got" = "$3" ] || fail "$4: field $2 is $got, expected $3"
}

# own_scratch DIR: success when DIR is a scratch folder an earlier run of this script left: a real directory (no
# symlink) holding only log/, out/, copy/ and the marker, whose log/rehearsal.log starts with this script's first line.
# (The marker is written since the fix of the first version; folders of that version are known by the log line alone.)
own_scratch() {
    local d="$1" e
    [ -d "$d" ] && [ ! -L "$d" ] || return 1
    [ -f "$d/log/rehearsal.log" ] && [ ! -L "$d/log/rehearsal.log" ] || return 1
    [ "$(head -c 18 "$d/log/rehearsal.log")" = "rollback rehearsal" ] || return 1
    for e in "$d"/* "$d"/.[!.]*; do
        [ -e "$e" ] || [ -L "$e" ] || continue
        case "${e##*/}" in log|out|copy|"$MARKER") ;; *) return 1 ;; esac
        [ ! -L "$e" ] || return 1
    done
    return 0
}

# --- print-only: show the commands, run nothing ---------------------------------------------------------------------
if [ "$PRINT_ONLY" -eq 1 ]; then
    cat <<EOF
# print-only: nothing is run. IMAGE = the image of the running $RUNNER; LIVE_DATA = its data folder (mounted read-only).
S=$S
docker inspect -f '{{.Config.Image}}' $RUNNER            # IMAGE
docker inspect -f '{{range .Mounts}}...{{end}}' $RUNNER   # LIVE_DATA (source of /app/data)
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $PLACE_LIVE:/app/data:ro $PLACE_IMG -c 'import rollback; print(rollback.window_start_near())'
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $PLACE_LIVE:/app/data:ro -v $S:/scratch $PLACE_IMG backup.py create --out /scratch/out --with-wal-archive --db /app/data/afclaude.db
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py verify /scratch/out/<bundle>
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py restore /scratch/out/<bundle> --into /scratch/copy
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py rollback --db /scratch/copy/afclaude.db --at <moment> --dry-run
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py rollback --db /scratch/copy/afclaude.db --at <moment>
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py maintenance status --db /scratch/copy/afclaude.db
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py rollback --db /scratch/copy/afclaude.db --at <earlier moment>
docker run --rm ${LIMITS[*]} --entrypoint python3 -v $S:/scratch $PLACE_IMG backup.py maintenance status --db /scratch/copy/afclaude.db
EOF
    exit 0
fi

# === step 1: preflight ============================================================================================
STEP=1
command -v docker >/dev/null || { say "Step 1: FAILED: docker not found"; exit 1; }
command -v python3 >/dev/null || { say "Step 1: FAILED: python3 not found"; exit 1; }
if [ -e "$S" ] || [ -L "$S" ]; then
    own_scratch "$S" || { say "Step 1: FAILED: $S already exists and is not a scratch folder of an earlier rehearsal run (it is left alone). Remove it yourself or pass --scratch DIR."; exit 1; }
fi
IMAGE="$(docker inspect -f '{{.Config.Image}}' "$RUNNER" 2>/dev/null)" \
    || { say "Step 1: FAILED: container $RUNNER not found: is the install up?"; exit 1; }
LIVE_DATA="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}' "$RUNNER")"
[ -n "$LIVE_DATA" ] && [ -d "$LIVE_DATA" ] \
    || { say "Step 1: FAILED: cannot find the runner's data folder (the mount of /app/data)"; exit 1; }
case "$S/" in "$LIVE_DATA"/*) say "Step 1: FAILED: the scratch folder must not lie inside the live data folder"; exit 1 ;; esac
case "$LIVE_DATA/" in "$S"/*) say "Step 1: FAILED: the scratch folder must not contain the live data folder"; exit 1 ;; esac
if [ -e "$S" ]; then
    say "Step 1: removing the leftover scratch folder of an earlier rehearsal run: $S"
    rm -rf -- "$S"
fi

parent="$(dirname "$S")"
[ -d "$parent" ] && [ -w "$parent" ] || { say "Step 1: FAILED: cannot write to $parent"; exit 1; }
need_kb=$(( $(du -sk "$LIVE_DATA" | cut -f1) * 3 ))
have_kb="$(df -Pk "$parent" | awk 'NR==2 {print $4}')"
if [ "$have_kb" -lt "$need_kb" ]; then
    say "Step 1: FAILED: not enough free space in $parent: $((have_kb / 1024)) MB free, about $((need_kb / 1024)) MB needed (3x the data folder)"
    exit 1
fi

# the real guard: a session-window start within 30 minutes (the live schedule settings, read through a read-only mount)
near_err="$(mktemp)"
near="$(docker run --rm "${LIMITS[@]}" --user "$(id -u):$(id -g)" --entrypoint python3 -v "$LIVE_DATA":/app/data:ro "$IMAGE" -c \
    'import rollback; n = rollback.window_start_near(); print(n.strftime("%Y-%m-%dT%H:%M:%SZ") if n else "")' 2>"$near_err")" \
    || { say "Step 1: FAILED: could not read the session-window schedule: $(tail -n 2 "$near_err" | tr '\n' ' ')"; rm -f "$near_err"; exit 1; }
rm -f "$near_err"
if [ -n "$near" ]; then
    again="$(date -d "@$(( $(epoch_of "$near") + 31 * 60 ))" '+%H:%M (%Z)')"
    say "Step 1: not now: a session-window start is at $near (within 30 minutes of now). Try again after $again."
    exit 1
fi

mkdir -p "$S/log" "$S/out" "$S/copy"
: >"$S/$MARKER"
LOG="$S/log/rehearsal.log"
: >"$LOG"
note "rollback rehearsal $(date -u +%FT%TZ); scratch $S; image $IMAGE; live data (read-only) $LIVE_DATA"
started_before="$(docker ps --filter name=afclaude --format '{{.Names}} {{.ID}}' | sort | while read -r n id; do
    echo "$n $(docker inspect -f '{{.State.StartedAt}}' "$id")"; done)"
note "containers before:"; note "$started_before"
[ -n "$started_before" ] || fail "no afclaude containers are running"
ok "image $IMAGE, scratch $S, $((have_kb / 1024)) MB free, no session-window start close"

DOCK_RO=(-v "$LIVE_DATA":/app/data:ro -v "$S":/scratch "$IMAGE")
DOCK=(-v "$S":/scratch "$IMAGE")

# === step 2: bundle of the live DB with its WAL archive ===================================================================
begin 2 "create the bundle (reads the live data)"
rc=0; dock create "${DOCK_RO[@]}" backup.py create --out /scratch/out --with-wal-archive --db /app/data/afclaude.db || rc=$?
need_ok create $rc "backup create"
bundle_path="$(unq "$(jget "$S/log/create.json" path)")"
case "$bundle_path" in /scratch/out/*.tar.gz) ;; *) fail "create gave no bundle path ($bundle_path)" ;; esac
bundle="/scratch/out/$(basename "$bundle_path")"
[ -f "$S/out/$(basename "$bundle_path")" ] || fail "the bundle file is not in the scratch folder"
w_old="$(unq "$(jget "$S/log/create.json" manifest.wal_archive.oldest_restorable)")"
w_new="$(unq "$(jget "$S/log/create.json" manifest.wal_archive.newest)")"
w_files="$(jget "$S/log/create.json" manifest.wal_archive.files)"
case "$w_files" in missing|null|0|unreadable*) fail "the bundle has no WAL archive part (files: $w_files)" ;; esac
{ epoch_of "$w_old" && epoch_of "$w_new"; } >/dev/null 2>&1 || fail "the archive window is unreadable ($w_old .. $w_new)"
ok "bundle $(basename "$bundle_path") with $w_files archive files, window $w_old .. $w_new"

# === step 3: verify ============================================================================================
begin 3 "verify the bundle"
rc=0; dock verify "${DOCK[@]}" backup.py verify "$bundle" || rc=$?
need_ok verify $rc "backup verify"
ok "the bundle checks out"

# === step 4: restore as the copy =================================================================================
begin 4 "restore into the copy"
rc=0; dock restore "${DOCK[@]}" backup.py restore "$bundle" --into /scratch/copy || rc=$?
need_ok restore $rc "backup restore"
need_eq "$S/log/restore.json" paused true "the restored copy"
epoch0="$(jget "$S/log/restore.json" install_epoch)"
case "$epoch0" in ''|*[!0-9]*) fail "restore gave no install_epoch ($epoch0)" ;; esac
arch="$(unq "$(jget "$S/log/restore.json" archive)")"
case "$arch" in /scratch/copy/wal-archive.restored-*) ;; *) fail "the archive was not kept as wal-archive.restored-<time> (archive: $arch)" ;; esac
[ -d "$S/copy/$(basename "$arch")" ] || fail "the kept archive directory $(basename "$arch") is not in the copy"
[ -f "$S/copy/afclaude.db" ] || fail "no afclaude.db in the copy"
[ -f "$S/copy/master.key" ] || fail "no master.key in the copy"
ok "copy restored (epoch $epoch0, paused, archive kept as $(basename "$arch"))"

# === step 5: dry run at a moment picked from the archive window =====================================================
begin 5 "pick a moment and dry-run the rollback"
lo="$(epoch_of "$w_old")"; hi="$(epoch_of "$w_new")"
[ $(( hi - 10 * 60 )) -gt "$lo" ] || fail "the archive window $w_old .. $w_new is shorter than 10 minutes: no moment to roll back to"
mid=$(( lo + (hi - 10 * 60 - lo) / 2 ))        # the middle of [oldest, newest - 10 min]
AT1="$(iso_of "$mid")"
sum_before="$(sha256sum "$S/copy/afclaude.db" | cut -d' ' -f1)"
rc=0; dock dry "${DOCK[@]}" backup.py rollback --db /scratch/copy/afclaude.db --at "$AT1" --dry-run || rc=$?
need_ok dry $rc "rollback --dry-run"
need_eq "$S/log/dry.json" dry_run true "the dry run"
need_eq "$S/log/dry.json" window_start_near null "the dry run"
case "$(jget "$S/log/dry.json" archive)" in missing|null) fail "the dry run found no archive" ;; esac
for f in pending_again row_counts_live_vs_restored; do
    [ "$(jget "$S/log/dry.json" "$f")" != "missing" ] || fail "the dry run report has no $f"
done
[ "$(sha256sum "$S/copy/afclaude.db" | cut -d' ' -f1)" = "$sum_before" ] || fail "the dry run changed the copy's database"
if ls "$S/copy"/afclaude.db.before-* >/dev/null 2>&1; then fail "the dry run left a before-copy"; fi
ok "dry run at $AT1 reports archive, pending_again, row counts; the copy is unchanged"

# === step 6: the real rollback on the copy ========================================================================
begin 6 "real rollback on the copy"
rc=0; dock rb1 "${DOCK[@]}" backup.py rollback --db /scratch/copy/afclaude.db --at "$AT1" || rc=$?
need_ok rb1 $rc "rollback"
need_eq "$S/log/rb1.json" install_epoch $((epoch0 + 1)) "the rollback"
need_eq "$S/log/rb1.json" paused true "the rollback"
before1="$(unq "$(jget "$S/log/rb1.json" before)")"
case "$before1" in /scratch/copy/afclaude.db.before-*) ;; *) fail "no before-copy named afclaude.db.before-<utc> ($before1)" ;; esac
[ -f "$S/copy/$(basename "$before1")" ] || fail "the before-copy $(basename "$before1") is not in the copy"
ok "rolled back to $AT1: epoch $((epoch0 + 1)), paused, before-copy $(basename "$before1")"

# === step 7: end state ============================================================================================
begin 7 "maintenance status"
rc=0; dock mst1 "${DOCK[@]}" backup.py maintenance status --db /scratch/copy/afclaude.db || rc=$?
need_ok mst1 $rc "maintenance status"
need_eq "$S/log/mst1.json" fence null "no fence should stand"
ok "no maintenance fence left standing"

# === step 8: a second rollback to an earlier moment =============================================================
begin 8 "second rollback to an earlier moment"
mid2=$(( lo + (mid - lo) / 2 ))
[ "$mid2" -ge "$lo" ] && [ "$mid2" -lt "$mid" ] || fail "no earlier moment between $w_old and $AT1"
AT2="$(iso_of "$mid2")"
rc=0; dock rb2 "${DOCK[@]}" backup.py rollback --db /scratch/copy/afclaude.db --at "$AT2" || rc=$?
need_ok rb2 $rc "second rollback"
need_eq "$S/log/rb2.json" install_epoch $((epoch0 + 2)) "the second rollback"
need_eq "$S/log/rb2.json" paused true "the second rollback"
before2="$(unq "$(jget "$S/log/rb2.json" before)")"
if [ "$before2" = "$before1" ] || [ ! -f "$S/copy/$(basename "$before2")" ]; then
    fail "no new before-copy for the second rollback ($before2)"
fi
rc=0; dock mst2 "${DOCK[@]}" backup.py maintenance status --db /scratch/copy/afclaude.db || rc=$?
need_ok mst2 $rc "maintenance status"
need_eq "$S/log/mst2.json" fence null "no fence should stand after the second rollback"
ok "rolled back again to $AT2: epoch $((epoch0 + 2)), paused, new before-copy, no fence"

# === step 9: the live install is untouched =============================================================================
begin 9 "the live containers are untouched"
started_after="$(docker ps --filter name=afclaude --format '{{.Names}} {{.ID}}' | sort | while read -r n id; do
    echo "$n $(docker inspect -f '{{.State.StartedAt}}' "$id")"; done)"
note "containers after:"; note "$started_after"
[ "$started_before" = "$started_after" ] || fail "the live containers' start times changed (see the log)"
ok "same containers, same start times as before"

say ""
say "Rehearsal passed"
if [ "$KEEP" -eq 1 ]; then
    say "Scratch folder kept (--keep): $S"
else
    rm -rf "$S"
    say "Scratch folder removed."
fi
