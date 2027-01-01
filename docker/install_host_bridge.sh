#!/usr/bin/env bash
# Run by the USER (not by Claude; D-121), from a shell on the host (an SSH login is fine): installs the AFClaude
# host kit and the SSH bridge to it, so the manager container can ask this host to run a small whitelist of
# commands (docker/host-kit/host_exec.py). This script is the ONLY writer of host.json (D-338): the bridge has
# no command that changes it.
#
#   docker/install_host_bridge.sh --root DIR [--root DIR ...] [--data DIR] [--from CIDR] [--claude FILE] [--bin DIR]
#                                   [--claude-config-mode shared|separate] [--claude-config-days N] [--claude-config-dir DIR]
#                                   [--add-root DIR]... [--add-data DIR]... [--add-config-dir ID=DIR]... [--drop-data DIR]...
#                                   [--add-repo DIR]... [--drop-repo DIR]...
#   docker/install_host_bridge.sh --renew VERSION FINGERPRINT    (alone; docker/kit_renew.py, D-692)
#   docker/install_host_bridge.sh --back                         (alone)
#   docker/install_host_bridge.sh --undo                         (alone; tools/deploy.py: back to where the last of the two started)
#     --renew   installs a newer kit without touching authorized_keys, the key, host.json or the afclaude link: the files come from
#               the commit checked out in host.json's `repo` (never from the working folder), VERSION and FINGERPRINT (one sha256
#               over all kit files) must be that commit's; new version folder, self-test, link `current`, memory guard replaced.
#               Put back on failure; how it stands is in <share>/afclaude/renew.state. A kit that needs a new host.json or key is refused
#     --back    points `current` to the older version the checkout now holds, after comparing that version folder with it
#     An install that is already there (its authorized_keys line, its `current` link or its host.json): a --from, --bin, --data or --claude that is
#               not given is taken from it (its own line, the `afclaude` link in ~/.local/bin or a PATH folder, host.json) and
#               printed; a given one wins. One that can't be read, or is there twice, stops the run before anything changes and names
#               the option to give: never the default instead (another from= could cut the bridge off, or open it wider)
#     --root    an allowed root (a launch's cwd must be inside one); at least one; only used when
#               host.json does not exist yet (to change it, delete the file and run the install again); with a host.json, a
#               --root or --claude it does not have stops the run (--add-root adds one)
#     --data    the data directory the container mounts read-write (default: <checkout>/data); a copy of the
#               bridge key goes into <data>/bridge/. The kit refuses the Claude binary, the repo and every root
#               inside it (the container can write there), and a launch's cwd inside it
#     --from    the `from=` of the authorized_keys line: the network the runner connects from
#               (default $AFCLAUDE_BRIDGE_FROM or 172.28.0.0/24, compose's AFCLAUDE_SUBNET)
#     --claude  the Claude binary (default ~/.local/bin/claude)
#     --bin     where the `afclaude` wrapper is linked (default ~/.local/bin; put it on PATH)
#     --claude-config-mode  writes `claude_config_mode` into host.json (a new file, or an existing one: its other keys stay).
#               `shared` opens the export of the default Claude dir (~/.claude and ~/.claude.json: this install's move,
#               phase 5d) and is what an install that still runs in the default dir runs with:
#               docker/install_host_bridge.sh --root DIR --claude-config-mode shared  (re-run with the same arguments).
#               Not given: an existing host.json is kept as it is, a new one gets `separate`.
#               While it is `shared` the container can read that whole folder, the login in it included. So it ends by itself (D-416):
#               every run with `shared` writes an end date into host.json (claude_config_shared_until) and prints it; after it, or with a
#               missing or broken date, the kit refuses its export (login, settings, memory notes, purge list). The conversations and the
#               list of running sessions there stay readable for the dashboard, in either mode
#     --claude-config-days  how long `shared` lasts from this run on, 1 to 60 days (default 14)
#     --claude-config-dir  AFClaude's own Claude config dir (phase 5d X2; <working root>/.claude-afclaude): written into host.json
#               as config_dirs `afclaude` (a new file, or an existing one: its other keys stay). It must be below one of the
#               roots, and is the one dir `claude-config apply` writes and `ka_resume.sh --config-dir` may name. The dir
#               itself need not exist yet (`afclaude setup` makes it). Not given: host.json is kept as it is
#     --add-root, --add-data, --add-config-dir ID=DIR, --drop-data  (phase 5e E3: a move to new folders on this host; each may be
#               repeated) change an existing host.json (or the one this run writes) in ONE step, every other key as it is, and a
#               bad entry stops the install with nothing changed. --add-root: one more allowed root (the folder is made when
#               missing). --add-data: one more container-writable data folder, listed in host.json's `data_dirs` beside `data`
#               (--data: the first one; made when missing); the bridge key is copied into its bridge/ too, and the kit refuses
#               every root, config dir, launch dir and doc dir inside any of them. --add-config-dir: one more Claude config dir
#               under an id (not `default`; directly inside a root); an id that names another dir is refused, not replaced.
#               --drop-data: the folder leaves host.json (`data` is replaced by the first of `data_dirs`; at least one stays);
#               the folder and its bridge/ key copy stay on disk. Entries already there are left as they are, so the same options
#               can be given again (--drop-data only once: a folder that is not listed is refused).
#               --add-repo (D-406): one more AFClaude checkout beside the one this script lives in, listed in host.json's `repos`:
#               the kit works on the checkout the container names (AFCLAUDE_HOST_REPO) and only if it is listed, so the new clone
#               of the cut-over is added here, before it exists (its parent folder must; nothing is made); --drop-repo is the
#               narrowing (the first of `repos` becomes `repo` when `repo` is dropped; the checkout itself stays). The move to new
#               folders, once: --add-root NEW_ROOT --add-data NEW_DATA --add-config-dir afc=NEW_ROOT/.claude-afclaude --add-repo NEW_CHECKOUT
#               (with --claude-config-mode shared; --from, --bin and --claude come from the install); the narrowing later:
#               --data NEW_DATA --drop-data OLD_DATA --drop-repo OLD_CHECKOUT (run from the new checkout)
#
# What it does, in this order (docs/phase5b_plan.md §3.2):
#   1. copies the kit (host_exec.py, ka_resume.sh, docker/host-kit/afclaude_host.py as `afclaude`, the host wrapper
#      of K5, and the memory protection: session_limit.sh, guard_start.py, memory_guard.py, memcap.py, and docker, docker-compose, systemd-run = tool_shim.py, and kit_renew.py for the bridge's kit-renew) to <share>/afclaude/host-kit/<version>/ (share =
#      $XDG_DATA_HOME or ~/.local/share); a version dir is never changed: a different file under an
#      installed version means HOST_KIT_VERSION was not bumped, and the install stops
#   2. writes <share>/afclaude/host.json (mode 0600) unless there is one that passes the kit's own check
#      and names this --data
#   3. self-test of the new kit directly (host_exec.py as sshd would run it: allowed and rejected command)
#   4. generates the bridge key in a host-only directory (<share>/afclaude/bridge-key/, 0700) unless it exists,
#      and DERIVES the public key from it (ssh-keygen -y) on every run; only the key type and base64 body of
#      that one line are used. A copy of the private key goes to <data>/bridge/host_bridge_ed25519 (0600,
#      temp file + rename through no-follow directory fds; a symlink there is refused): nothing under <data>
#      (container-writable) is ever read, chmod-ed or fed to ssh-keygen by path (review k2 N1)
#   5. puts ONE restricted line into ~/.ssh/authorized_keys (command=current/host_exec.py, from=, restrict); a
#      line with the same key is replaced, every other line stays (checked byte for byte before the file is replaced); then points <share>/afclaude/host-kit/current
#      at the version, and links <bin>/afclaude to current/afclaude (a plain file of that name there is
#      refused, as is a link to anything outside the kit directory). When ANY step fails, authorized_keys and a
#      kept host.json are put back from their timestamped backups, a host.json this run wrote is deleted, the links are as
#      before, and the script exits 1 (what could not be put back is named). Folders it made go too unless something is in them.
#      What stays after a failure: the bridge key and its copies in the data folders, the version directory once it is
#      complete, the backups. The end prints the way back to the kit that was current before
# A re-run with the same arguments leaves the entries of host.json and the lines of authorized_keys as they are; it does write new
# backups and the key copies again, and with --claude-config-mode shared a new end date
# The OLD bridge line (the pre-kit install, comment "afclaude-host-bridge") is never removed here: it stays
# until the new one works; the closing message says how to remove it.
# Every python3 here runs with -I: without it a json.py in the folder this is started from, or on PYTHONPATH, would run as the owner.
set -Eeuo pipefail
unset PYTHONPATH PYTHONHOME      # (for the kit's files, which run by their own first line as sshd runs them)

DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$DIR")"
# --renew, --back and --undo are their own program (kit_renew.py) and take no other option
for a in "$@"; do
  case "$a" in --renew|--back|--undo) exec python3 -I "$DIR/kit_renew.py" "$@";; esac
done
CCM=""; CCD=""; CCDAYS=""; CCDAYS_MAX=60; ROOTS=(); ADD_ROOTS=(); ADD_DATA=(); ADD_CFG=(); DROP_DATA=(); ADD_REPO=(); DROP_REPO=(); HJNEW=""; DATA=""; FROM="${AFCLAUDE_BRIDGE_FROM:-}"; CLAUDE_BIN=""; BINDIR=""
GIVEN=" ${AFCLAUDE_BRIDGE_FROM:+from }"          # which of from, bin, data and claude were given (the rest: resolve_old)
KEEP_BACKUPS=10
die() { echo "install_host_bridge: $*" >&2; exit 1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --root) [ $# -ge 2 ] || die "--root needs a directory"; ROOTS+=("$2"); shift 2;;
    --data) [ $# -ge 2 ] || die "--data needs a directory"; DATA="$2"; GIVEN+="data "; shift 2;;
    --from) [ $# -ge 2 ] || die "--from needs a network"; FROM="$2"; GIVEN+="from "; shift 2;;
    --claude) [ $# -ge 2 ] || die "--claude needs a file"; CLAUDE_BIN="$2"; GIVEN+="claude "; shift 2;;
    --bin) [ $# -ge 2 ] || die "--bin needs a directory"; BINDIR="$2"; GIVEN+="bin "; shift 2;;
    --claude-config-mode) [ $# -ge 2 ] || die "--claude-config-mode needs shared or separate"; CCM="$2"; shift 2;;
    --claude-config-days) [ $# -ge 2 ] || die "--claude-config-days needs a number of days"; CCDAYS="$2"; [ -n "$2" ] || CCDAYS=none; shift 2;;
    --claude-config-dir) [ $# -ge 2 ] || die "--claude-config-dir needs a directory"; CCD="$2"; shift 2;;
    --add-root) [ $# -ge 2 ] || die "--add-root needs a directory"; ADD_ROOTS+=("$2"); shift 2;;
    --add-data) [ $# -ge 2 ] || die "--add-data needs a directory"; ADD_DATA+=("$2"); shift 2;;
    --add-config-dir) [ $# -ge 2 ] || die "--add-config-dir needs ID=DIR"; ADD_CFG+=("$2"); shift 2;;
    --drop-data) [ $# -ge 2 ] || die "--drop-data needs a directory"; DROP_DATA+=("$2"); shift 2;;
    --add-repo) [ $# -ge 2 ] || die "--add-repo needs a directory"; ADD_REPO+=("$2"); shift 2;;
    --drop-repo) [ $# -ge 2 ] || die "--drop-repo needs a directory"; DROP_REPO+=("$2"); shift 2;;
    -h|--help) sed -n '2,/^set -Eeuo/p' "$0" | sed '$d'; exit 0;;
    *) die "unknown argument $1 (see --help)";;
  esac
done
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}"
[[ "$SHARE" == /* ]] || die "the share directory '$SHARE' is not absolute"
command -v python3 >/dev/null || die "python3 is needed"
BASE="$SHARE/afclaude"; KITS="$BASE/host-kit"; HOSTJSON="$BASE/host.json"; AK="$HOME/.ssh/authorized_keys"

resolve_old() {   # reads only. Prints "<option> TAB <value> TAB <where from>" per option of an existing install that was not given;
  # exit 1 with one line per value that is unreadable, missing or ambiguous. Nothing printed: no install yet, the defaults hold
  python3 -I - "$KITS" "$HOSTJSON" "$AK" "$HOME" "$GIVEN" "$CLAUDE_BIN" ${ROOTS[@]+"${ROOTS[@]}"} <<'PY'
import json, os, re, sys
kits, hostjson, ak, home, given, claude = sys.argv[1:7]
want = [o for o in ("from", "bin", "data", "claude") if o not in given.split()]
found, bad = [], []
def stop(option, why):
    bad.append(f"{why}: give --{option}")
try:
    with open(ak, encoding="utf-8", errors="surrogateescape") as fh:
        lines = fh.read().split("\n")
except FileNotFoundError:
    lines = []
except OSError as e:
    sys.exit(f"install_host_bridge: {ak} can't be read ({e.strerror}); nothing was changed")
command = f'command="{kits}/current/host_exec.py"'
own = [l for l in lines if command in l or l.rstrip().endswith(" afclaude-host-bridge-kit")]
installed = bool(own) or any(os.path.lexists(p) for p in (os.path.join(kits, "current"), hostjson))
if installed and "from" in want:
    m = re.fullmatch(re.escape(command) + r',from="([0-9A-Fa-f:.,/!-]+)",restrict ssh-ed25519 ([A-Za-z0-9+/]+=*) afclaude-host-bridge-kit',
                     own[0]) if own else None
    if not own:
        stop("from", f"{ak} has no line of the installed bridge")
    elif len(own) > 1 or (m and sum(m[2] in l for l in lines) > 1):
        stop("from", f"{ak} has more than one line of the bridge or its key")
    elif not m:
        stop("from", f"the bridge's line in {ak} is not the one this installer writes for {kits}")
    else:
        found.append(("from", m[1], ak))
if installed and "bin" in want:
    dirs = {}
    for d in [os.path.join(home, ".local", "bin"), *os.environ.get("PATH", "").split(":")]:
        link = os.path.join(d, "afclaude")
        if os.path.isabs(d) and os.path.islink(link) and os.readlink(link).startswith(kits + "/"):
            dirs.setdefault(os.path.realpath(d), d)
    if len(dirs) == 1:
        found.append(("bin", *dirs.values(), "the afclaude link there"))
    elif not dirs and os.path.isfile(f"{kits}/current/host_exec.py") and not os.path.lexists(f"{kits}/current/afclaude"):
        found.append(("bin", f"{home}/.local/bin", "the default: the installed kit is one from before the afclaude command"))
    else:
        stop("bin", "the afclaude link of the installed kit is in " + (" and ".join(sorted(dirs.values())) or "none of ~/.local/bin and the PATH folders"))
if os.path.lexists(hostjson):
    try:
        with open(hostjson) as fh:
            conf = json.load(fh)
        old = {"data": conf["data"], "claude": conf["claude"]}
        roots = [os.path.realpath(r) for r in conf["roots"]]
        if not all(isinstance(v, str) and v.startswith("/") for v in old.values()):
            raise ValueError("data or claude is no absolute path")
    except (OSError, ValueError, KeyError, TypeError) as e:
        for o in ("data", "claude"):
            if o in want:
                stop(o, f"{hostjson} can't be read ({type(e).__name__}: {e})")
    else:
        found += [(o, old[o], hostjson) for o in ("data", "claude") if o in want]
        if "claude" not in want and claude != old["claude"] and os.path.realpath(claude) != os.path.realpath(old["claude"]):
            bad.append(f"--claude {claude} is not the one in {hostjson} ({old['claude']}), which is kept: to change it, delete that file and "
                       "install again with --root for every root")
        for r in sys.argv[7:]:
            if os.path.realpath(r) not in roots:
                bad.append(f"--root {r} is not in {hostjson}, which is kept: add it with --add-root {r}")
elif installed:
    for o in ("data", "claude"):
        if o in want:
            stop(o, f"{hostjson} is not there")
for o, v, _ in found:
    if re.search(r"[\x00-\x1f]", v):
        stop(o, f"the installed value for --{o} has a control character")
if bad:
    sys.exit("\n".join(f"install_host_bridge: {b}" for b in bad) + "\ninstall_host_bridge: nothing was changed")
for f in found:
    print("\t".join(f))
PY
}
OLD_VALUES="$(resolve_old)" || exit 1
while IFS=$'\t' read -r o v where; do
  case "$o" in
    from) FROM="$v";;
    bin) BINDIR="$v";;
    data) DATA="$v";;
    claude) CLAUDE_BIN="$v";;
    *) continue;;
  esac
  echo "reused from the existing install: --$o $v ($where)"
done <<<"$OLD_VALUES"
[ -z "${AFCLAUDE_BRIDGE_FROM:-}" ] || [ "$FROM" != "$AFCLAUDE_BRIDGE_FROM" ] || echo "--from $FROM (AFCLAUDE_BRIDGE_FROM)"
# a first install: the defaults (an option given as "" stays empty and is refused below)
[[ "$GIVEN" == *" from "* || -n "$FROM" ]] || FROM=172.28.0.0/24
[[ "$GIVEN" == *" bin "* || -n "$BINDIR" ]] || BINDIR="$HOME/.local/bin"
[[ "$GIVEN" == *" data "* || -n "$DATA" ]] || DATA="$REPO/data"
[[ "$GIVEN" == *" claude "* || -n "$CLAUDE_BIN" ]] || CLAUDE_BIN="$HOME/.local/bin/claude"
[[ "$FROM" =~ ^[0-9A-Fa-f:.,/!-]+$ ]] || die "--from: only addresses and networks (no wildcards: '*' or '?' would let any host connect), got '$FROM'"
[ -z "$CCM" ] || [ "$CCM" = shared ] || [ "$CCM" = separate ] || die "--claude-config-mode must be shared or separate, got '$CCM'"
if [ -n "$CCDAYS" ]; then
  [ "$CCM" = shared ] || die "--claude-config-days goes with --claude-config-mode shared only"
  [[ "$CCDAYS" =~ ^[1-9][0-9]?$ ]] && [ "$CCDAYS" -le "$CCDAYS_MAX" ] || die "--claude-config-days must be 1 to $CCDAYS_MAX, got '$CCDAYS'"
fi
[ -z "$CCD" ] || [[ "$CCD" == /* ]] || die "--claude-config-dir must be an absolute path"
[[ "$DATA" == /* && "$CLAUDE_BIN" == /* && "$BINDIR" == /* ]] || die "--data, --claude and --bin must be absolute paths"
for d in ${ADD_ROOTS[@]+"${ADD_ROOTS[@]}"} ${ADD_DATA[@]+"${ADD_DATA[@]}"} ${DROP_DATA[@]+"${DROP_DATA[@]}"} ${ADD_REPO[@]+"${ADD_REPO[@]}"} ${DROP_REPO[@]+"${DROP_REPO[@]}"}; do
  [[ "$d" == /* ]] || die "--add-root, --add-data, --drop-data, --add-repo and --drop-repo must be absolute paths, got '$d'"
done
for d in ${ADD_CFG[@]+"${ADD_CFG[@]}"}; do
  [[ "$d" =~ ^[a-z0-9][a-z0-9-]{0,31}=/ ]] || die "--add-config-dir takes ID=DIR with an absolute DIR, got '$d'"
done
for d in ${DROP_DATA[@]+"${DROP_DATA[@]}"}; do
  [ "$(realpath -m -- "$d")" != "$(realpath -m -- "$DATA")" ] || die "--drop-data $d is the --data of this run: name the folder that stays with --data"
done
for d in ${DROP_REPO[@]+"${DROP_REPO[@]}"}; do
  [ "$(realpath -m -- "$d")" != "$(realpath -m -- "$REPO")" ] || die "--drop-repo $d is the checkout this script runs from: run the install from the checkout that stays"
done
EDITS=()   # the kit's --edit-config arguments for the options above
for d in ${ADD_ROOTS[@]+"${ADD_ROOTS[@]}"}; do EDITS+=(--add-root "$d"); done
for d in ${ADD_DATA[@]+"${ADD_DATA[@]}"}; do EDITS+=(--add-data "$d"); done
for d in ${ADD_CFG[@]+"${ADD_CFG[@]}"}; do EDITS+=(--add-config-dir "$d"); done
for d in ${DROP_DATA[@]+"${DROP_DATA[@]}"}; do EDITS+=(--drop-data "$d"); done
for d in ${ADD_REPO[@]+"${ADD_REPO[@]}"}; do EDITS+=(--add-repo "$d"); done
for d in ${DROP_REPO[@]+"${DROP_REPO[@]}"}; do EDITS+=(--drop-repo "$d"); done
command -v ssh-keygen >/dev/null || die "ssh-keygen is needed"

SRC_EXEC="$DIR/host-kit/host_exec.py"; SRC_KA="$REPO/ka_resume.sh"; SRC_AF="$DIR/host-kit/afclaude_host.py"; SRC_LIM="$DIR/host-kit/session_limit.sh"
SRC_START="$DIR/host-kit/guard_start.py"; SRC_GUARD="$REPO/memory_guard.py"; SRC_CAP="$REPO/tools/memcap.py"; SRC_SHIM="$DIR/host-kit/tool_shim.py"; SRC_RENEW="$DIR/kit_renew.py"
[ -f "$SRC_EXEC" ] && [ -f "$SRC_KA" ] && [ -f "$SRC_AF" ] && [ -f "$SRC_LIM" ] && [ -f "$SRC_START" ] && [ -f "$SRC_GUARD" ] && [ -f "$SRC_CAP" ] \
  && [ -f "$SRC_SHIM" ] && [ -f "$SRC_RENEW" ] || die "kit sources not found ($SRC_EXEC, $SRC_KA, $SRC_AF, $SRC_LIM, $SRC_START, $SRC_GUARD, $SRC_CAP, $SRC_SHIM, $SRC_RENEW)"
VERSION="$(python3 -I "$SRC_EXEC" --print-version)"
[[ "$VERSION" =~ ^[0-9A-Za-z._-]+$ ]] || die "bad kit version '$VERSION'"
VDIR="$KITS/$VERSION"
KEYDIR="$BASE/bridge-key"; KEY="$KEYDIR/host_bridge_ed25519"   # host-only: the container never sees this directory
DATA_KEY="$DATA/bridge/host_bridge_ed25519"                   # the copy the container uses
BIN_LINK="$BINDIR/afclaude"; PREV_BIN=""; BIN_SWITCHED=0   # the wrapper link in <bin>
STAGE=""; PUBTMP=""; NEWAK=""; PREV_LINK=""; AK_SAVED=""; HJ_SAVED=""; HJ_MADE=0; AK_MADE=0; MADE=(); NEWLOG="$BASE/host_exec.log"; [ ! -e "$NEWLOG" ] || NEWLOG=""; AK_TOUCHED=0; LINK_SWITCHED=0; DONE=0

mkd() {   # mkdir -p "$1"; a run that does not finish takes the folders made here away again, when nothing is in them (cleanup)
  local d="$1" new=()
  while [ ! -e "$d" ] && [ ! -L "$d" ]; do new+=("$d"); d="$(dirname -- "$d")"; done
  MADE=(${new[@]+"${new[@]}"} ${MADE[@]+"${MADE[@]}"})      # the deepest first
  mkdir -p -- "$1"
}

cleanup() {   # EXIT: temp files go; a run that did not finish undoes what it changed and says what it could not undo
  local rc=$? lost=() d
  set +e
  [ -z "$STAGE" ] || rm -rf "$STAGE"
  [ -z "$PUBTMP" ] || rm -f "$PUBTMP"
  [ -z "$NEWAK" ] || rm -f "$NEWAK"
  [ -z "$HJNEW" ] || rm -f "$HJNEW"
  [ "$DONE" != 1 ] || return 0
  rm -f "$KITS/.current.$$" "$BINDIR/.afclaude.$$"
  if [ "$AK_TOUCHED" = 1 ] || [ "$LINK_SWITCHED" = 1 ] || [ "$BIN_SWITCHED" = 1 ] || [ "$HJ_MADE" = 1 ]; then
    [ "$AK_TOUCHED" = 0 ] || cp -p "$AK_SAVED" "$AK" || lost+=("$AK (its copy: $AK_SAVED)")
    [ -z "$HJ_SAVED" ] || cp -p "$HJ_SAVED" "$HOSTJSON" || lost+=("$HOSTJSON (its copy: $HJ_SAVED)")      # the older kit refuses a file with keys it does not know
    [ "$HJ_MADE" = 0 ] || rm -f "$HOSTJSON" || lost+=("$HOSTJSON (new, to delete)")
    if [ "$LINK_SWITCHED" = 1 ]; then
      if [ -n "$PREV_LINK" ]; then ln -sfn "$PREV_LINK" "$KITS/.current.$$" && mv -T "$KITS/.current.$$" "$KITS/current"; else rm -f "$KITS/current"; fi \
        || lost+=("$KITS/current (was: ${PREV_LINK:-not there})")
    fi
    if [ "$BIN_SWITCHED" = 1 ]; then
      if [ -n "$PREV_BIN" ]; then ln -sfn "$PREV_BIN" "$BINDIR/.afclaude.$$" && mv -T "$BINDIR/.afclaude.$$" "$BIN_LINK"; else rm -f "$BIN_LINK"; fi \
        || lost+=("$BIN_LINK (was: ${PREV_BIN:-not there})")
    fi
    if [ "${#lost[@]}" = 0 ]; then
      echo "install_host_bridge: failed (exit $rc); authorized_keys, host.json, the current link and the afclaude link in $BINDIR are back as they were" >&2
    else
      echo "install_host_bridge: failed (exit $rc), and these could NOT be put back, do it by hand:" >&2
      printf '  %s\n' "${lost[@]}" >&2
    fi
  fi
  # an authorized_keys this run made goes when it is empty again, with its (empty) backup; ~/.ssh is in MADE
  [ "$AK_MADE" = 0 ] || [ -s "$AK" ] || rm -f "$AK" ${AK_SAVED:+"$AK_SAVED"}
  [ -z "$NEWLOG" ] || rm -f "$NEWLOG"                     # the kit's log, when only this run's self-tests are in it
  for d in ${MADE[@]+"${MADE[@]}"}; do [ ! -d "$d" ] || rmdir -- "$d" 2>/dev/null; done      # (one with something in it stays)
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

selftest() {   # $1: a kit directory; host_exec.py exactly as sshd runs it: SSH_ORIGINAL_COMMAND, no arguments
  local out rc
  out="$(SSH_ORIGINAL_COMMAND=kit-version "$1/host_exec.py")" || { echo "  allowed command (kit-version): FAILED" >&2; return 1; }
  python3 -I -c 'import json, sys; sys.exit(0 if json.loads(sys.argv[1])["kit_version"] == sys.argv[2] else 1)' "$out" "$VERSION" \
    || { echo "  kit-version does not report $VERSION: FAILED" >&2; return 1; }
  echo "  allowed command: OK"
  [ -x "$1/afclaude" ] && [ "$(head -c 2 "$1/afclaude")" = "#!" ] || { echo "  wrapper $1/afclaude missing, not executable or no script: FAILED" >&2; return 1; }
  echo "  wrapper: OK"
  rc=0; SSH_ORIGINAL_COMMAND="cat /etc/passwd" "$1/host_exec.py" >/dev/null 2>&1 || rc=$?
  [ "$rc" = 126 ] || { echo "  rejected command: FAILED (exit $rc, wanted 126)" >&2; return 1; }
  echo "  rejected command: OK"
  # without the guard this kit starts no session (D-235): found out here, the kit before it stays the current one
  python3 -I -B "$1/guard_start.py" check || { echo "  memory guard: FAILED" >&2; return 1; }
  echo "  memory guard: OK"
}

publish_key() {   # $1: a data folder. The private key into <data>/bridge/ for the container, with no path under <data> followed:
  # every step goes through a directory fd opened with O_NOFOLLOW (data itself, then bridge/), the new file is
  # created O_EXCL|O_NOFOLLOW under a temporary name and renamed over the target (a rename replaces a link, it
  # never follows one); a target that is a symlink or not a regular file is refused, not replaced
  python3 -I - "$1" "$KEY" <<'PY' || die "could not put the bridge key into $1/bridge (a symlink or a stray file there?)"
import os, secrets, stat, sys
data, src = sys.argv[1:3]
with open(src, "rb") as fh:
    blob = fh.read()
NOFOLLOW_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
dfd = os.open(data, NOFOLLOW_DIR)
try:
    try:
        os.mkdir("bridge", 0o700, dir_fd=dfd)
    except FileExistsError:
        pass
    bfd = os.open("bridge", NOFOLLOW_DIR, dir_fd=dfd)
    try:
        os.fchmod(bfd, 0o700)
        try:
            st = os.stat("host_bridge_ed25519", dir_fd=bfd, follow_symlinks=False)
        except FileNotFoundError:
            st = None
        if st is not None and not stat.S_ISREG(st.st_mode):
            sys.exit("host_bridge_ed25519 is a symlink or not a regular file")
        tmp = ".host_bridge_ed25519." + secrets.token_hex(8)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=bfd)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(blob)
                out.flush()
                os.fsync(out.fileno())
            os.rename(tmp, "host_bridge_ed25519", src_dir_fd=bfd, dst_dir_fd=bfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=bfd)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(bfd)
finally:
    os.close(dfd)
PY
}

check_new_ak() {   # $NEWAK is $AK without the bridge key's lines, byte for byte, plus $LINE
  python3 -I - "$AK" "$NEWAK" " $BLOB" "$LINE" <<'PY'
import os, sys
old, new = (open(p, "rb").read() for p in sys.argv[1:3])
key, line = (os.fsencode(a) for a in sys.argv[3:5])
keep = [x for x in old.split(b"\n") if key not in x]
if keep and old[-1:] in (b"", b"\n"):
    keep.pop()                               # what follows the last newline is no line
want = b"".join(x + b"\n" for x in [*keep, line])
if new != want:
    sys.exit(f"install_host_bridge: {len(keep)} other line(s) in authorized_keys, the rewritten file differs ({len(new)} bytes, wanted {len(want)})")
PY
}

verify_edits() {   # $1: a kit directory; host.json as the kit answers `host-config get` holds the added and not the dropped entries
  local out
  out="$(SSH_ORIGINAL_COMMAND="host-config get" "$1/host_exec.py")" || { echo "  host-config get: FAILED" >&2; return 1; }
  python3 -I - "$out" "$DATA" "${#ADD_ROOTS[@]}" "${#ADD_DATA[@]}" "${#ADD_CFG[@]}" "${#ADD_REPO[@]}" ${ADD_ROOTS[@]+"${ADD_ROOTS[@]}"} ${ADD_DATA[@]+"${ADD_DATA[@]}"} ${ADD_CFG[@]+"${ADD_CFG[@]}"} \
      ${ADD_REPO[@]+"${ADD_REPO[@]}"} -- ${DROP_DATA[@]+"${DROP_DATA[@]}"} -- ${DROP_REPO[@]+"${DROP_REPO[@]}"} <<'PY'
import json, os, sys
conf = json.loads(sys.argv[1])
data = sys.argv[2]
nr, nd, nc, np_ = (int(x) for x in sys.argv[3:7])
rest = sys.argv[7:]
adds, tail = rest[:rest.index("--")], rest[rest.index("--") + 1:]
drops, drop_repos = tail[:tail.index("--")], tail[tail.index("--") + 1:]
real = os.path.realpath
roots, datas = [real(r) for r in conf["roots"]], [real(d) for d in [conf["data"], *conf.get("data_dirs", [])]]
bad = [f"root {r}" for r in adds[:nr] if real(r) not in roots]
bad += [f"data folder {d}" for d in [data, *adds[nr:nr + nd]] if real(d) not in datas]
for spec in adds[nr + nd:nr + nd + nc]:
    ident, _, path = spec.partition("=")
    if real(conf.get("config_dirs", {}).get(ident, "/nonexistent")) != real(path):
        bad.append(f"config dir {spec}")
bad += [f"dropped data folder {d} (still listed)" for d in drops if real(d) in datas]
repos = [real(r) for r in [conf["repo"], *conf.get("repos", [])]]
bad += [f"repo {r}" for r in adds[nr + nd + nc:nr + nd + nc + np_] if real(r) not in repos]
bad += [f"dropped repo {r} (still listed)" for r in drop_repos if real(r) in repos]
if bad:
    sys.exit("missing or still there: " + ", ".join(bad))
PY
}

# <bin>/afclaude is replaced only when it is this kit's own link (before anything changes): a plain file, or a link
# to anywhere but the kit directory (another install, the owner's own script), is refused and named
[ ! -e "$BIN_LINK" ] || [ -L "$BIN_LINK" ] || die "$BIN_LINK exists and is not a link: move it away (or pick another --bin), the wrapper is linked there"
if [ -L "$BIN_LINK" ]; then
  case "$(readlink "$BIN_LINK")" in
    "$KITS"/*) ;;
    *) die "$BIN_LINK is a link to $(readlink "$BIN_LINK"), not into $KITS: remove it yourself (rm $BIN_LINK) or pick another --bin; it is not replaced silently";;
  esac
fi
# 1. the kit, as a new version directory
mkd "$KITS"; chmod 700 "$BASE" "$KITS"
if [ -d "$VDIR" ]; then
  cmp -s "$SRC_EXEC" "$VDIR/host_exec.py" && cmp -s "$SRC_KA" "$VDIR/ka_resume.sh" && cmp -s "$SRC_AF" "$VDIR/afclaude" \
    && cmp -s "$SRC_LIM" "$VDIR/session_limit.sh" && cmp -s "$SRC_START" "$VDIR/guard_start.py" \
    && cmp -s "$SRC_GUARD" "$VDIR/memory_guard.py" && cmp -s "$SRC_CAP" "$VDIR/memcap.py" \
    && cmp -s "$SRC_SHIM" "$VDIR/docker" && cmp -s "$SRC_SHIM" "$VDIR/docker-compose" && cmp -s "$SRC_SHIM" "$VDIR/systemd-run" \
    && cmp -s "$SRC_RENEW" "$VDIR/kit_renew.py" \
    || die "kit version $VERSION is installed with different files: bump HOST_KIT_VERSION in docker/host-kit/host_exec.py (a new whitelist command or a changed shape is a new version)"
  echo "kit version $VERSION already installed: $VDIR"
else
  STAGE="$(mktemp -d "$KITS/.stage.XXXXXX")"
  install -m 755 "$SRC_EXEC" "$STAGE/host_exec.py"
  install -m 755 "$SRC_KA" "$STAGE/ka_resume.sh"
  install -m 755 "$SRC_AF" "$STAGE/afclaude"
  install -m 644 "$SRC_LIM" "$STAGE/session_limit.sh"
  install -m 755 "$SRC_START" "$STAGE/guard_start.py"
  install -m 644 "$SRC_GUARD" "$STAGE/memory_guard.py"
  install -m 644 "$SRC_CAP" "$STAGE/memcap.py"
  install -m 755 "$SRC_SHIM" "$STAGE/docker"
  install -m 755 "$SRC_SHIM" "$STAGE/docker-compose"
  install -m 755 "$SRC_SHIM" "$STAGE/systemd-run"
  install -m 644 "$SRC_RENEW" "$STAGE/kit_renew.py"
fi

# 2. host.json (the data directory first: the kit refuses every path it names inside that directory)
mkd "$DATA"
SET_EDIT=0; HOSTJSON_KEPT=0
if [ -e "$HOSTJSON" ] || [ -L "$HOSTJSON" ]; then
  python3 -I "$SRC_EXEC" --check-config "$HOSTJSON" --data "$DATA" || die "$HOSTJSON exists and is not valid for this install: fix or delete it, then run the install again"
  echo "host.json kept: $HOSTJSON"
  HOSTJSON_KEPT=1
  # an older kit refuses a host.json with a key it does not know: the mode is written into the kept file only after the
  # new kit is the current one (below), so a failed install never leaves the old kit with a file it can't read
  SET_CCM="$CCM"
  SET_CCD="$CCD"
  if [ "${#EDITS[@]}" -gt 0 ]; then   # checked now, written later (same reason): a bad entry stops here, nothing has changed yet
    python3 -I "$SRC_EXEC" --edit-config "$HOSTJSON" --dry-run "${EDITS[@]}" || die "the --add-root/--add-data/--add-config-dir/--drop-data/--add-repo/--drop-repo options do not fit $HOSTJSON: nothing was changed"
    SET_EDIT=1
  fi
else
  [ "${#ROOTS[@]}" -ge 1 ] || die "no host.json yet: give the allowed root(s) with --root DIR"
  # a new file is made beside its place, edited, and moved in only when all of it is good
  HJNEW="$HOSTJSON.new.$$"
  args=(--write-config "$HJNEW" --repo "$REPO" --claude "$CLAUDE_BIN" --data "$DATA")
  for r in "${ROOTS[@]}"; do args+=(--root "$r"); done
  [ -z "$CCM" ] || args+=(--claude-config-mode "$CCM")
  [ -z "$CCDAYS" ] || args+=(--shared-days "$CCDAYS")
  [ -z "$CCD" ] || args+=(--claude-config-dir "$CCD")
  python3 -I "$SRC_EXEC" "${args[@]}" || die "could not write $HOSTJSON"
  if [ "${#EDITS[@]}" -gt 0 ]; then
    python3 -I "$SRC_EXEC" --edit-config "$HJNEW" --dry-run "${EDITS[@]}" || die "the --add-root/--add-data/--add-config-dir/--drop-data/--add-repo/--drop-repo options do not fit the new host.json: nothing was written"
    for d in ${ADD_ROOTS[@]+"${ADD_ROOTS[@]}"} ${ADD_DATA[@]+"${ADD_DATA[@]}"}; do mkd "$d"; done
    python3 -I "$SRC_EXEC" --edit-config "$HJNEW" "${EDITS[@]}" || die "could not apply the --add-... options to the new host.json"
  fi
  HJ_MADE=1; mv -T "$HJNEW" "$HOSTJSON"; HJNEW=""
  echo "host.json written: $HOSTJSON"
fi
if [ "$SET_EDIT" = 1 ]; then
  for d in ${ADD_ROOTS[@]+"${ADD_ROOTS[@]}"} ${ADD_DATA[@]+"${ADD_DATA[@]}"}; do mkd "$d"; done
fi

# 3. self-test of the new kit before anything points at it, and before a key goes anywhere
echo "self-test of the kit:"
selftest "${STAGE:-$VDIR}"

# 4. the bridge key. The authoritative private key lives in a host-only directory ($BASE/bridge-key, 0700, outside
# the data dir): it is generated, chmod-ed and derived there, and nothing under <data> (the container can swap
# any path there for a symlink at any moment) is ever read, chmod-ed or fed to ssh-keygen by this script. The
# container gets a COPY in <data>/bridge/, written without following links (publish_key below)
[ ! -L "$KEYDIR" ] || die "$KEYDIR is a symlink"
mkd "$KEYDIR"; chmod 700 "$KEYDIR"
[ ! -L "$KEY" ] || die "$KEY is a symlink"
[ -e "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C afclaude-host-bridge-kit -f "$KEY"
[ -f "$KEY" ] && [ ! -L "$KEY" ] || die "$KEY is not a regular file"
chmod 600 "$KEY"
# The public key is derived from the private one on every run; a .pub file next to it is never read. The
# comment inside the private key is the container's text: only the type and the base64 body of the first
# line are kept (the line must be a single line, no tab, no CR), the comment is this script's own.
PUBOUT="$(ssh-keygen -y -f "$KEY")" || die "ssh-keygen -y could not read the private key $KEY"
case "$PUBOUT" in *$'\n'*|*$'\t'*|*$'\r'*) die "the public key derived from $KEY is not one plain line";; esac
read -r PTYPE BLOB _ <<<"$PUBOUT"
[ "$PTYPE" = ssh-ed25519 ] && [[ "$BLOB" =~ ^[A-Za-z0-9+/]+=*$ ]] || die "the public key derived from $KEY is not an ssh-ed25519 key with a base64 body"
PUBLINE="ssh-ed25519 $BLOB afclaude-host-bridge-kit"
PUBTMP="$(mktemp "$BASE/.pub.XXXXXX")"; printf '%s\n' "$PUBLINE" > "$PUBTMP"
ssh-keygen -lf "$PUBTMP" >/dev/null || die "the derived public key does not parse"
publish_key "$DATA"
for d in ${ADD_DATA[@]+"${ADD_DATA[@]}"}; do publish_key "$d"; done      # one copy per data folder (the container mounts one of them)

if [ -n "$STAGE" ]; then mv -T "$STAGE" "$VDIR"; STAGE=""; fi

# 5. authorized_keys line, then the current link; from here on any failure (set -e, a check, a signal) goes
# through cleanup(), which puts both back. The backup comes first, with a timestamp (the last KEEP_BACKUPS stay)
[ -L "$KITS/current" ] && PREV_LINK="$(readlink "$KITS/current")"
mkd "$HOME/.ssh"; chmod 700 "$HOME/.ssh"
[ -e "$AK" ] || [ -L "$AK" ] || AK_MADE=1
touch "$AK"; chmod 600 "$AK"
TS="$(date +%Y%m%d-%H%M%S)"
SUF="$TS-$$"      # a run that replaces another kit version names it: that backup is the way back, prune keeps the newest one
[ -z "$PREV_LINK" ] || [ "$PREV_LINK" = "$VERSION" ] || [[ ! "$PREV_LINK" =~ ^[0-9A-Za-z._-]+$ ]] || SUF="$SUF-kit$PREV_LINK"
AK_SAVED="$AK.bak-afclaude-$SUF"; cp -p "$AK" "$AK_SAVED"
[ "$HOSTJSON_KEPT" = 0 ] || { HJ_SAVED="$HOSTJSON.bak-afclaude-$SUF"; cp -p "$HOSTJSON" "$HJ_SAVED"; }
AK_TOUCHED=1
NEWAK="$(mktemp "$AK.XXXXXX")"
LINE="command=\"$KITS/current/host_exec.py\",from=\"$FROM\",restrict $PUBLINE"
# LC_ALL=C and -a: else grep calls a file with a NUL or a non-UTF-8 byte binary, prints no line of it and still exits 0
{ LC_ALL=C grep -avF -- " $BLOB" "$AK" || true; printf '%s\n' "$LINE"; } > "$NEWAK"
check_new_ak || die "the new $AK would not hold every other line as it is: not written"
chmod 600 "$NEWAK"; mv "$NEWAK" "$AK"; NEWAK=""
LINK_SWITCHED=1
ln -s "$VERSION" "$KITS/.current.$$"; mv -T "$KITS/.current.$$" "$KITS/current"
mkd "$BINDIR"
[ -L "$BIN_LINK" ] && PREV_BIN="$(readlink "$BIN_LINK")"
BIN_SWITCHED=1
ln -s "$KITS/current/afclaude" "$BINDIR/.afclaude.$$"; mv -T "$BINDIR/.afclaude.$$" "$BIN_LINK"

echo "self-test of the line:"
FP="$(ssh-keygen -lf "$PUBTMP" | cut -d' ' -f2)"
FPS="$(ssh-keygen -lf "$AK" || true)"      # (captured: a `| grep -q` under pipefail can fail on SIGPIPE)
grep -qF -- "$FP" <<<"$FPS" || die "the key is not readable from $AK"
KEYLINES="$(LC_ALL=C grep -aF -- " $BLOB" "$AK" | tr -d '\0' || true)"
grep -qF -- "command=\"$KITS/current/host_exec.py\",from=\"$FROM\",restrict " <<<"$KEYLINES" || die "the line in $AK is not the one written"
[ "$(wc -l <<<"$KEYLINES")" = 1 ] || die "more than one line carries the bridge key"
selftest "$KITS/current" || die "the kit behind the current link fails its self-test"
echo "  authorized_keys line: OK"
[ "$(readlink "$BIN_LINK")" = "$KITS/current/afclaude" ] && [ -x "$BIN_LINK" ] || die "$BIN_LINK does not lead to the installed wrapper"
echo "  wrapper link: OK"
if [ -n "${SET_CCM:-}" ]; then
  python3 -I "$KITS/current/host_exec.py" --set-config-mode "$HOSTJSON" "$SET_CCM" ${CCDAYS:+"$CCDAYS"} || die "could not set claude_config_mode in $HOSTJSON"
  selftest "$KITS/current" || die "the kit fails its self-test with claude_config_mode $SET_CCM in $HOSTJSON"
  echo "  host.json: claude_config_mode $SET_CCM (the other keys unchanged)"
fi
if [ "$SET_EDIT" = 1 ]; then
  python3 -I "$KITS/current/host_exec.py" --edit-config "$HOSTJSON" "${EDITS[@]}" || die "could not apply the --add-root/--add-data/--add-config-dir/--drop-data/--add-repo/--drop-repo options to $HOSTJSON"
  selftest "$KITS/current" || die "the kit fails its self-test with the changed $HOSTJSON"
fi
if [ "${#EDITS[@]}" -gt 0 ]; then
  verify_edits "$KITS/current" || die "$HOSTJSON, as the kit reads it, does not hold what the options asked for"
  echo "  host.json: the --add-root/--add-data/--add-config-dir/--drop-data/--add-repo/--drop-repo options are in (the other keys unchanged)"
fi
if [ -n "${SET_CCD:-}" ]; then
  python3 -I "$KITS/current/host_exec.py" --set-config-dir "$HOSTJSON" "$SET_CCD" || die "could not set config_dirs afclaude in $HOSTJSON"
  selftest "$KITS/current" || die "the kit fails its self-test with config_dirs afclaude in $HOSTJSON"
  echo "  host.json: config_dirs afclaude -> $SET_CCD (the other keys unchanged)"
fi
SHARED_LINE="$(python3 -I "$KITS/current/host_exec.py" --shared-line "$HOSTJSON")" || die "the kit can't read $HOSTJSON"
DONE=1

own_backups() {   # $1: a file; this script's backups of it, the newest first by the time in the name (cp -p gives a backup the date of
  # the file it copies)
  printf '%s\n' "$1".bak-afclaude-* | LC_ALL=C grep -aE '\.bak-afclaude-[0-9]{8}-[0-9]{6}-[0-9]+(-kit[0-9A-Za-z._-]+)?$' | LC_ALL=C sort -r || true
}

prune() {   # $1: a file, $2: this run's backup of it ("" if none): the newest KEEP_BACKUPS stay, this run's always, and the newest one from
  # before a change of the kit version (`-kit<old version>`, the way back) on top of them
  local b n=0 kit=0
  [ -z "$2" ] || n=1
  [[ "$2" != *-kit* ]] || kit=1
  while IFS= read -r b; do
    [ "$b" != "$2" ] || continue
    if [ "$kit" = 0 ] && [[ "${b##*/}" == *-kit* ]]; then kit=1; continue; fi
    n=$((n + 1))
    [ "$n" -le "$KEEP_BACKUPS" ] || rm -f -- "$b"
  done < <(own_backups "$1")
}
prune "$AK" "$AK_SAVED"
prune "$HOSTJSON" "$HJ_SAVED"

echo
echo "host kit $VERSION installed: $VDIR (current -> $VERSION)"
echo "  authorized_keys: $AK (backup of the state before: $AK_SAVED; the last $KEEP_BACKUPS stay, and the one from before the last kit version)"
echo "  host wrapper: $BIN_LINK -> $KITS/current/afclaude (the \`afclaude\` command; $BINDIR must be on PATH)"
echo "  bridge key for the container: $DATA_KEY (a copy of the host-only $KEY; compose still mounts the old key until the deploy that switches it)"
[ -z "$SHARED_LINE" ] || echo "  shared mode: $SHARED_LINE"
# the way back: host.json from before the last change of the kit version, also on a re-run (this run's own backup is this kit's then)
WAY="$(own_backups "$HOSTJSON" | LC_ALL=C grep -a -m1 -e '-kit[0-9A-Za-z._-]*$' || true)"
WAY_KIT="${WAY##*-kit}"
if [ -n "$WAY" ] && [ "$WAY_KIT" != "$VERSION" ] && [ -d "$KITS/$WAY_KIT" ]; then
  echo "  the way back to kit $WAY_KIT (host.json as it was, then the link):"
  echo "    cp -p $WAY $HOSTJSON && ln -sfn $WAY_KIT $KITS/current"
  echo "  and after that the memory guard of kit $VERSION, which an older kit does not know and would leave running:"
  echo "    python3 $VDIR/guard_start.py stop"
fi
OLD="$(LC_ALL=C grep -ac ' afclaude-host-bridge$' "$AK" || true)"
if [ "$OLD" != 0 ]; then
  echo
  echo "$OLD old bridge line(s) (the pre-kit install, comment 'afclaude-host-bridge') are still in $AK."
  echo "They stay until the container uses the new key and the new bridge worked. Then remove them with:"
  echo "  sed -i.bak-afclaude-$TS-old '/ afclaude-host-bridge\$/d' $AK"
fi
