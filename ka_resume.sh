#!/usr/bin/env bash
# Continue a Claude Code session WITHOUT --bg (bg sessions get retired by the
# daemon after 60 min idle and inherit the daemon's env). The session lives in a
# detached tmux session named by --tmux (the caller's stored name, driven_sessions; names.py:
# afc-<[a-z0-9-], at most 36>), as a normal interactive process
# (Remote-Control-visible unless --no-remote-control) whose env is exactly what this script sets.
#
#   ka_resume.sh --session <full-uuid> --tmux NAME --message <text> --cwd DIR [--name RC-NAME]
#                --model M [--effort E] [--opus-model ID] [--sonnet-model ID] [--config-dir DIR] [--new]
#                [--no-remote-control] [--no-tools] [--push-only]
#
# --model is required: a default here would name an old version one day (D-408; models.py knows the newest).
# --cwd and the environment KA_TRUST_ROOT (the root the launch dir must be in to be auto-trusted) are required: this
# script knows no folder of its own (the host kit always passes both; phase 5e E3). Optional environment, set by the
# kit: KA_DATA_DIRS (the container-writable data folders, one per line: a --cwd or --config-dir in any is refused, besides
# <this dir>/data) and KA_REPO (the AFClaude checkout, default this script's own dir: its keepalive.py --rules-for is
# pre-allowed, the standing-rule command a session outside the repo root is told to run).
#
# - tmux session already running  -> type the message into it (send-keys)
# - otherwise                      -> start `claude --resume <uuid> ... "<msg>"` in tmux
#   (--name: the Remote Control display name, default the tmux name;
#    --new: start a brand-new session with --session-id <uuid> instead of resuming; a tmux
#    session of that name already running is then an error, never typed into;
#    --config-dir: the session's CLAUDE_CONFIG_DIR (an absolute path of an existing dir, passed through the env -i
#    line below, and the dir whose .claude.json gets the trust mark); none = the default dir (~/.claude), phase 5d;
#    --opus-model / --sonnet-model: the full ids the aliases `opus` / `sonnet` stand for in the session, so its subagents run on
#    the versions AFClaude adopted (D-408): `--settings` with ANTHROPIC_DEFAULT_OPUS_MODEL / _SONNET_MODEL, which wins over the
#    project's settings and the process environment; none = Claude Code's own versions;
#    every start also gets the hooks that refuse a permission prompt or an MCP server's form while nobody is there
#    (`--settings`, KA_REPO's permission_prompt.py, D-424), so they hold in every project, not only in AFClaude's own;
#    --no-tools: start it with no tools at all and no MCP server (`--tools "" --strict-mcp-config`): a one-turn probe of a restored
#    session (afclaude validate --resume-turn, kit 14) must not act on the project's settings that allow tasks.py, deploy or MCP tools;
#    --push-only: a phone message (phone_push.py; only with --new): the session has the push tool and nothing else, no MCP server, so it
#    can start no process and is started without the memory guard too, with the reason on stderr: the alert about a missing guard is such
#    a message. A hook of this script holds each push back for PUSH_WAIT seconds (phone_push.py says why);
#    --no-remote-control: start it without --remote-control, the session category's setting,
#    D-269 / remote_control.py; a live tmux session keeps what it was started with)
# - with --config-dir, first of all: the memory guard runs (guard_start.py beside this script in the host kit; D-659, D-667). No guard:
#   no session but a --push-only one is started, exit 1 and the reason on stderr (D-235); into a live session the message still goes, the reason on stderr
set -euo pipefail
# AFClaude's sessions are in the user's default tmux server. Called from a session's Bash these name another one (session_limit.sh), where
# a live session would not be found and a second claude would start on its session id
unset TMUX TMUX_PANE TMUX_TMPDIR
DIR="$(dirname "$(readlink -f "$0")")"
SID="" T="" MSG="" CWD="" NAME="" MODEL="" OPUS="" SONNET="" EFFORT=high NEW=0 RC=(--remote-control) CFG="" TOOLS=() PUSH=0 PUSH_WAIT=75
while [ $# -gt 0 ]; do
  case "$1" in
    --session) SID="$2"; shift 2;;
    --tmux) T="$2"; shift 2;;
    --message) MSG="$2"; shift 2;;
    --cwd) CWD="$2"; shift 2;;
    --name) NAME="$2"; shift 2;;
    --model) MODEL="$2"; shift 2;;
    --opus-model) OPUS="$2"; shift 2;;
    --sonnet-model) SONNET="$2"; shift 2;;
    --effort) EFFORT="$2"; shift 2;;
    --config-dir) CFG="$2"; shift 2;;
    --new) NEW=1; shift;;
    --no-remote-control) RC=(); shift;;
    --no-tools) TOOLS=(--tools "" --strict-mcp-config); shift;;
    --push-only) PUSH=1; shift;;
    *) echo "unknown arg $1" >&2; exit 2;;
  esac
done
[[ "$SID" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || { echo "need full --session uuid" >&2; exit 2; }
[ -n "$MSG" ] || { echo "need --message" >&2; exit 2; }
[ -n "$MODEL" ] || { echo "need --model (this script has no default model)" >&2; exit 2; }
[ -n "$CWD" ] || { echo "need --cwd (this script has no default launch dir)" >&2; exit 2; }
[ -n "${KA_TRUST_ROOT:-}" ] || { echo "need KA_TRUST_ROOT in the environment (this script has no default trust root)" >&2; exit 2; }
# the same names as docker/host_exec.py and names.py; also keeps run/<name>.sh inside run/
[[ "$T" =~ ^(afc-[a-z0-9-]{1,36})$ ]] ||
  { echo "need --tmux afc-<[a-z0-9-], at most 36>" >&2; exit 2; }
NAME="${NAME:-$T}"
if [ "$PUSH" = 1 ]; then
  [ "$NEW" = 1 ] || { echo "--push-only is for a --new session" >&2; exit 2; }
  TOOLS=(--tools PushNotification --strict-mcp-config)
fi
# the ids go into a JSON text: only the plain shape (host_exec.py's MODEL_ID), each for its own class
for pair in "opus=$OPUS" "sonnet=$SONNET"; do
  [ -z "${pair#*=}" ] || [[ "${pair#*=}" =~ ^claude-"${pair%%=*}"-[0-9]{1,2}(-[0-9]{1,2})?$ ]] ||
    { echo "--${pair%%=*}-model ${pair#*=} is no full ${pair%%=*} model id" >&2; exit 2; }
done
# <repo>/data is the container's read-write mount: a .claude/settings.json (hooks) or CLAUDE.md
# written there would run on the host in a session started there (review k2 H3). docker/host_exec.py
# refuses it too (and any --cwd that is not already its own realpath); this is the same check for a
# direct call. From here on only the resolved path is used (trust step, run script `cd -P`): a
# `data/link/..` is read by a plain `cd` as data, and a symlink swapped in after this check is not followed.
DATA_REALS=("$(realpath -m -- "$DIR/data")")
while IFS= read -r d; do
  [ -z "$d" ] || DATA_REALS+=("$(realpath -m -- "$d")")
done <<<"${KA_DATA_DIRS:-}"
in_data() {   # $1: a resolved path; 0 when it is at or below a container-writable data dir
  local d
  for d in "${DATA_REALS[@]}"; do
    if [ "$1" = "$d" ] || [[ "$1" == "$d"/* ]]; then return 0; fi
  done
  return 1
}
CWD_REAL="$(realpath -m -- "$CWD")"
if in_data "$CWD_REAL"; then
  echo "--cwd $CWD is inside the container-writable data dir; refused" >&2; exit 2
fi
CWD="$CWD_REAL"
# --config-dir: an absolute, existing dir, never inside the container-writable data dir (its settings.json hooks and
# .claude.json would be read and run on the host); not ~-expanded by Claude Code, so only an absolute path is passed.
if [ -n "$CFG" ]; then
  [[ "$CFG" == /* ]] || { echo "--config-dir $CFG must be an absolute path" >&2; exit 2; }
  [ -d "$CFG" ] || { echo "--config-dir $CFG is not a directory" >&2; exit 2; }
  CFG="$(realpath -- "$CFG")"
  # the default dir is "no --config-dir": with CLAUDE_CONFIG_DIR set Claude reads <dir>/.claude.json, not ~/.claude.json
  if [ "$CFG" = "$(realpath -m -- "$HOME/.claude")" ]; then
    echo "--config-dir $CFG is the default dir: pass no --config-dir for it" >&2; exit 2
  fi
  if in_data "$CFG"; then
    echo "--config-dir $CFG is inside the container-writable data dir; refused" >&2; exit 2
  fi
fi

# The memory guard watches the sessions with both marks: AFClaude's config folder and CLAUDE_GUARD_DISABLE=1 (the env -i line
# below). A session in the default folder carries only the second (naming that folder would make Claude read another .claude.json),
# so it is not covered. Guard and limits run from the installed kit only (D-338): a checkout's copy of this script starts none.
guard_runs() {
  if [ -z "$CFG" ]; then
    echo "no memory protection: the session is in the default Claude folder" >&2
  elif [ -e "$DIR/host_exec.py" ]; then
    python3 -I -B "$DIR/guard_start.py" ensure --config-dir "$CFG"
  else
    echo "no memory protection: $DIR is no installed host kit" >&2
  fi
}

if tmux has-session -t "=$T" 2>/dev/null; then
  if [ "$NEW" = 1 ]; then echo "tmux session $T already exists; a --new session is never typed into it" >&2; exit 1; fi
  # the session runs already: held back, a message (save, stop) would leave it as unprotected and unsupervised as well
  guard_runs || echo "the message goes to the live session $T all the same" >&2
  # "=name" (exact match) is valid for has-session but is read as a pane name by send-keys
  # a failed send-keys is an error the caller sees (exit 1), never a silent "sent" (D-234/D-235)
  # a pane left in scroll mode takes the text as commands, and with nobody attached tmux 2.7 crashes on it, with every session
  case "$(tmux display-message -p -t "$T" '#{pane_in_mode}')" in
    ""|0) ;;
    *) tmux send-keys -t "$T" -X cancel || { echo "send-keys to $T failed (scroll mode)" >&2; exit 1; } ;;
  esac
  tmux send-keys -t "$T" -l "$MSG" || { echo "send-keys to $T failed (text)" >&2; exit 1; }
  sleep 1
  tmux send-keys -t "$T" Enter || { echo "send-keys to $T failed (Enter)" >&2; exit 1; }
  echo "sent-keys $T"
  exit 0
fi

if ! guard_runs; then
  [ "$PUSH" = 1 ] || { echo "error: no session is started without the memory guard (D-235)" >&2; exit 1; }
  echo "the phone message goes out all the same: its session can start no process" >&2
fi

# Unattended launches must never stop at the "trust this folder?" prompt. Mark the
# launch dir trusted in the session's .claude.json (<--config-dir>/.claude.json, else ~/.claude.json;
# per-path, no parent inheritance), but only inside the trust root (the working root, or the legacy
# root of this install: the host kit's KA_TRUST_ROOT), so a stray cwd can't auto-trust an arbitrary folder.
# A mark that cannot be written stops the launch (D-235; a session that would sit at the trust prompt is a hung run).
TRUST_ROOT="$KA_TRUST_ROOT"
if ! python3 -I - "$CWD" "$TRUST_ROOT" "$CFG" <<'PY'
import json, os, sys, tempfile
cwd, root = (os.path.realpath(p) for p in sys.argv[1:3])
cfg = sys.argv[3]
if cwd != root and not cwd.startswith(root + os.sep):
    sys.exit(f"{cwd} is outside {root}; not auto-trusting")
path = os.path.join(cfg, ".claude.json") if cfg else os.path.expanduser("~/.claude.json")
if not os.path.exists(path):
    sys.exit(f"{path} does not exist: that Claude config dir is not set up yet (login first)")
data = json.load(open(path))
proj = data.setdefault("projects", {}).setdefault(cwd, {})
if proj.get("hasTrustDialogAccepted") is True:
    sys.exit(0)
proj["hasTrustDialogAccepted"] = True
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".claude.json.")
with os.fdopen(fd, "w") as fh:
    json.dump(data, fh, indent=2)
os.chmod(tmp, os.stat(path).st_mode & 0o777)
os.replace(tmp, path)
print(f"marked {cwd} trusted", file=sys.stderr)
PY
then
  # a dir that cannot be marked is not set up (no login, no .claude.json, a cwd outside the trust root): nothing is started
  echo "error: could not mark $CWD trusted in ${CFG:-$HOME}/.claude.json; not started (D-235)" >&2; exit 1
fi

if [ "$NEW" = 1 ]; then START=(--session-id "$SID"); else START=(--resume "$SID"); fi
# Permission mode for unattended runs: auto (classifier judges, nothing hangs) for
# models that support it; dontAsk (anything not pre-allowed is denied, nothing
# hangs) otherwise, e.g. Haiku, which silently falls back to manual under "auto".
case "$MODEL" in
  *haiku*) MODE=dontAsk;;
  *) MODE=auto;;
esac
# Narrow allow rules, checked before the auto-mode classifier, for this launch only:
# AFClaude sessions may start/continue sessions via this script and list sessions.
# and a session outside the repo root may read its standing rules (`keepalive.py --rules-for DIR`, prompts.rules_command):
# only that one script of the AFClaude checkout with that one option (KA_REPO; the rule syntax breaks on , ( ) in the path)
KA_REPO="${KA_REPO:-$DIR}"
[[ "$KA_REPO" == /* && "$KA_REPO" != *[,\(\)$'\n']* ]] || { echo "KA_REPO $KA_REPO must be an absolute path without , ( ) or a newline" >&2; exit 2; }
# The hooks of D-423/D-424, for the session and its subagents: they only refuse, outside a run the prompt opens as always. A hook
# that can't run refuses too ("onFailure": block; the form hook's exit 2), so a checkout without the file never freezes a run.
SETTINGS="$(python3 -I - "$KA_REPO/permission_prompt.py" "$OPUS" "$SONNET" "$((PUSH * PUSH_WAIT))" <<'PY'
import json, shlex, sys
script, opus, sonnet = sys.argv[1:4]
wait = int(sys.argv[4])
def hook(rc, **more):
    return [{"hooks": [{"type": "command", "command": f"python3 {shlex.quote(script)} || exit {rc}", "timeout": 30, **more}]}]
env = {k: v for k, v in (("ANTHROPIC_DEFAULT_OPUS_MODEL", opus), ("ANTHROPIC_DEFAULT_SONNET_MODEL", sonnet)) if v}
print(json.dumps({**({"env": env} if env else {}),
                  "hooks": {"PermissionRequest": hook(1, onFailure="block"), "Elicitation": hook(2),
                            **({"PreToolUse": [{"matcher": "PushNotification", "hooks": [
                                {"type": "command", "command": f"sleep {wait}", "timeout": wait + 30}]}]} if wait else {})}}))
PY
)"
ALLOW="Bash($DIR/ka_resume.sh:*),Bash(claude agents:*),Bash(python3 $KA_REPO/keepalive.py --rules-for:*)"
# the host kit (host_exec.py) names a directory outside its versioned install dir
RUN_DIR="${AFCLAUDE_KIT_RUN:-$DIR/run}"
RUN="$RUN_DIR/$T.sh"
mkdir -p "$RUN_DIR"
{
  echo '#!/usr/bin/env bash'
  printf 'cd -P -- %q || exit 1\n' "$CWD"
  printf 'exec env -i HOME=%q USER=%q LOGNAME=%q SHELL=/bin/bash LANG=C.UTF-8 TERM=xterm-256color ' "$HOME" "$USER" "$USER"
  # Hook bypass for AFClaude-launched sessions only (user-requested, core to the
  # project: unattended runs must not hang on a guard "ask"). The continue
  # message tells the session to read the guard hooks and respect them anyway.
  printf 'XDG_RUNTIME_DIR=%q PATH=%q CLAUDE_GUARD_DISABLE=1 ' "/run/user/$(id -u)" "$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin"
  # env -i drops everything: the session's own config dir has to be named here (phase 5d X1)
  [ -z "$CFG" ] || printf 'CLAUDE_CONFIG_DIR=%q ' "$CFG"
  printf 'claude'
  printf ' %q' "${START[@]}" ${RC[@]+"${RC[@]}"} ${TOOLS[@]+"${TOOLS[@]}"} --settings "$SETTINGS" --name "$NAME" --model "$MODEL" --effort "$EFFORT" \
    --permission-mode "$MODE" "--allowedTools=$ALLOW" -- "$MSG"
  echo
} >"$RUN"
chmod 700 "$RUN"
tmux new-session -d -s "$T" -x 220 -y 50 "bash $(printf %q "$RUN")" || { echo "tmux new-session $T failed" >&2; exit 1; }
echo "started $T"
