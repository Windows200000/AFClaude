#!/usr/bin/env python3
"""Run things on the HOST, wherever AFClaude itself runs.

On the host (AFCLAUDE_IN_CONTAINER unset or empty/0) every function here is the
plain local call it replaces: subprocess.run, os.kill, reading /proc, appending
to a file. Host behaviour is unchanged.

Inside the manager container (docker/, AFCLAUDE_IN_CONTAINER=1) the same calls go
over SSH to the host, where docker/host_exec.py (an SSH forced command installed
by the user, docker/install_host_bridge.sh) checks each one against a strict
whitelist. So every host call is mapped onto one of those shapes here:

  claude ...                              -> claude ...        (whitelisted forms only)
  <repo>/ka_resume.sh ...                 -> ka_resume.sh ...
  tmux has-session -t =NAME               -> tmux-has NAME
  tmux list-panes -s -t =NAME -F #{pane_pid} -> tmux-panes NAME
  tmux kill-session -t =NAME              -> tmux-kill NAME
  tmux list-clients -t =NAME -F #{client_activity} -> tmux-clients NAME
  tmux capture-pane -e -p -t =NAME:       -> tmux-capture NAME   (the compaction's owner-typing check)
  tmux-refuse NAME                        (one Escape, only into an open permission prompt; kit version 15, D-424)
  tmux rename-session -t =NAME NEW        -> tmux-rename NAME NEW   (the one-time rename, D-281)
  (NAME, NEW: a tmux session name, afc-<[a-z0-9-], at most 36>, names.TMUX_RE)
  os.kill(pid, SIGTERM)                   -> kill-claude <pid>   (claude pids only)
  /proc/<pid>/environ                     -> claude-env <pid>    (CLAUDE* lines, claude pids only)
  /proc/<pid>/{stat,cmdline} (preflight)  -> proc-snapshot       (ppid + start of every pid, argv of
                                                                  claude / keepalive.py pids only)
  ~/.claude.json cachedUsageUtilization   -> usage-cache
  append to PROGRESS.md / ALERTS.md       -> append-note PROGRESS.md|ALERTS.md (text on stdin)
  rc_send(NAME, text): the Haiku sender     -> rc-send NAME (text on stdin; host_exec.py builds the
                                               same `claude -p` + prompt as rc_send_argv/_prompt here)
  kit_info() / check_kit() / check_host() -> kit-version          (the installed kit's version, whitelist hash,
                                                                  command list and file hashes; check_kit compares
                                                                  the version with HOST_KIT_VERSION, check_host the
                                                                  files and the repo path too: HostKitError)
  host-config get                         (the host kit's host.json, read-only: only the owner's install writes
                                           it, D-338)
  transcripts ID --changed-since TS [--head N] [--tail N] | sessions ID | doc-files read DIR NAME...
                                          (the container's reads of the host's transcripts, the session registry
                                           and the project docs; kit version 2)
  transcript-read ID PATH OFFSET LENGTH   (up to 1 MB of one transcript from an offset, base64 in JSON; the reader
                                           switch's mirror, txsource.py; kit version 6)
  subagent-meta ID PATH                   (one subagent's agent-<id>.meta.json, parsed, <= 64 KB; usage_report's
                                           labels in bridge mode; kit version 8)
  ka_resume.sh ... --config-dir DIR       (the session's CLAUDE_CONFIG_DIR, only a dir host.json's config_dirs
                                           lists; phase 5d X1, kit version 9)
  ka_resume.sh ... --opus-model ID --sonnet-model ID      (what those aliases mean in the session, D-408; kit version 14)
  --repo DIR <one of REPO_COMMANDS>       (kit version 14: which of the kit's checkouts; an older kit gets the call
                                           without both, for_kit())
  claude-config apply|auth-status ID      (AFClaude's own config dir: the spec on stdin writes the template files and
                                           key-level merges, claudehome.py; the login state of that dir; phase 5d X2, kit
                                           version 9)
  claude auth status | claude doctor | tmux-check | df | clock       (the host checks; kit version 2)

Anything else raises ValueError instead of being sent: it would be denied anyway.
Settings (env, set by docker/compose.yml): AFCLAUDE_BRIDGE_HOST, AFCLAUDE_BRIDGE_USER,
AFCLAUDE_BRIDGE_KEY, AFCLAUDE_BRIDGE_KNOWN_HOSTS.

The export's kit commands (phase 5d X4, kit version 10; export.py reads the Claude
files with them):
  claude-export list|tar SCOPE ID ... | version | host-id   (SCOPE config|json: ID a config id; root: ID the index of host.json's roots)
  claude-purge-dry-run ID PATH            (`claude purge --dry-run` of one project path in a config dir, read-only)
  claude-verify ID INDEX              (read-only: a JSON {member: sha256} on stdin, which restored files are missing or differ, phase 5d X6)
  claude-restore ID INDEX [credentials]   (the mapped Claude part of a restore as a tar on stdin: AFClaude's new config dir and the projects' BACKLOG.md / backlog/, phase 5d X5)

The code runs from /app in the image, so a path the HOST must understand (the project of "this
checkout", the cwd of a launch, a path in a message to a session) is never the code's own directory:
repo_dir() is the host path of the repo (the container gets it as AFCLAUDE_HOST_REPO from
docker/.env; it never calls the bridge: check_host() compares it with the kit's host.json `repo`, in the
host check, not at import); local_path() / to_local() map it back to the code directory for the places
that read a file or run a stored command inside the container.
"""
import hashlib
import json
import pwd
import os
import re
import shlex
import signal
import subprocess
import sys
import time

# names.TMUX_RE with the target's "=" (exact match) and capture-pane's ":" (the current pane)
TMUX_NAME = re.compile(r"^=?(afc-[a-z0-9-]{1,36})\Z")
TMUX_PANE = re.compile(r"^=(afc-[a-z0-9-]{1,36}):\Z")
TMUX_NEW = re.compile(r"^(afc-[a-z0-9-]{1,36})\Z")   # rename-session's new name
NOTE_FILES = ("PROGRESS.md", "ALERTS.md")
CONFIG_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")   # a Claude config dir's id (host_exec.py CONFIG_ID)
DIGITS = re.compile(r"[0-9]{1,16}\Z")      # a number argument (str.isdigit() takes Unicode digits; host_exec.py UINT)
TX_PATH = re.compile(r"^[A-Za-z0-9_.@+=-]+(/[A-Za-z0-9_.@+=-]+)*\.jsonl\Z")   # transcript-read path (host_exec.py TX_PATH)
META_PATH = re.compile(r"^[A-Za-z0-9_.@+=-]+/[A-Za-z0-9_.@+=-]+/subagents/agent-[A-Za-z0-9_-]+\.meta\.json\Z")   # subagent-meta path (host_exec.py META_PATH)
EXPORT_SCOPE = {"config": CONFIG_ID, "json": CONFIG_ID, "root": re.compile(r"[0-9]{1,2}\Z")}   # claude-export <scope> <ident> (host_exec.py)
DOC_NAMES = ("PROGRESS.md", "GOALS.md", "EXCEPTIONS.md", "DECISIONS.md")   # doc-files read (host_exec.py DOC_NAMES)
# The bridge of before the host kit (docker/host_exec.py, still the owner's authorized_keys line until the kit
# is installed): these heads are what it knows. Everything else (and `claude auth|doctor`) needs the kit.
LEGACY_HEADS = frozenset(("ka_resume.sh", "claude", "kill-claude", "tmux-has", "claude-env", "tmux-panes",
                          "tmux-kill", "tmux-clients", "tmux-capture", "tmux-rename", "proc-snapshot",
                          "usage-cache", "append-note", "rc-send"))
# the kit files `kit-version` hashes (host_exec.py's KIT_FILES: installed name, and where this code has the file)
KIT_FILES = (("host_exec.py", os.path.join("docker", "host-kit", "host_exec.py")), ("ka_resume.sh", "ka_resume.sh"),
             ("afclaude", os.path.join("docker", "host-kit", "afclaude_host.py")),
             ("session_limit.sh", os.path.join("docker", "host-kit", "session_limit.sh")),
             ("guard_start.py", os.path.join("docker", "host-kit", "guard_start.py")),
             ("memory_guard.py", "memory_guard.py"), ("memcap.py", os.path.join("tools", "memcap.py")),
             ("docker", os.path.join("docker", "host-kit", "tool_shim.py")),
             ("docker-compose", os.path.join("docker", "host-kit", "tool_shim.py")),
             ("systemd-run", os.path.join("docker", "host-kit", "tool_shim.py")),
             ("kit_renew.py", os.path.join("docker", "kit_renew.py")))
# The older kit this code still runs with until the owner has installed the current one (the pattern of D-341): exactly these
# files. check_host and tools/deploy.py accept it, for_kit() leaves out what it does not know; everything that needs a
# newer kit command still says so. Drop the entry once no install runs it.
OLD_KITS = {"8": {"host_exec.py": "b1e183cd3057be68f0a9e4567cc6259b09003a6adf9a652a724e2943e4a39e9b",  # public-check: allow (sha256 pin)
                  "ka_resume.sh": "5e1d35b7abc508288e439ba97d6009549700a8da71af72c7eeddd2c4e49328af",  # public-check: allow (sha256 pin)
                  "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
            "14": {"host_exec.py": "c23772230907f5eb6cea7a785c60b033a815f2a014dde01c4c2c7cbb1024a98b",  # public-check: allow (sha256 pin)
                   "ka_resume.sh": "80f940efbbab8de342404e4e7f034eff7d0e7425a52e0a8c890561b607d50539",  # public-check: allow (sha256 pin)
                   "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
            "15": {"host_exec.py": "eccba8d53de8615d19855d191c78ecb870a23022e89a6857a4930c6e9e041c3e",  # public-check: allow (sha256 pin)
                   "ka_resume.sh": "6b034c7c4964a372ad8bee82f5bb9f68c7a016e191afbf01555ffc04ed1874f4",  # public-check: allow (sha256 pin)
                   "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
            "16": {"host_exec.py": "c6af88bc0dedf7d04e8e524f8a10b1748721110b34494e904a1e301e9f09af35",  # public-check: allow (sha256 pin)
                   "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                   "afclaude": "872c22fc49adad1d3bd9428f34b9a2d3154f5b7b53cb681ca6fbe713b7c913cf",  # public-check: allow (sha256 pin)
                   "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                   "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                   "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                   "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                   "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"},  # public-check: allow (sha256 pin)
            "17": {"host_exec.py": "e9140c30323997290b5b816395ba02e8643e0b2b72028aba2f7c47536a81e1bd",  # public-check: allow (sha256 pin)
                   "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                   "afclaude": "872c22fc49adad1d3bd9428f34b9a2d3154f5b7b53cb681ca6fbe713b7c913cf",  # public-check: allow (sha256 pin)
                   "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                   "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                   "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                   "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                   "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"},  # public-check: allow (sha256 pin)
            "18": {"host_exec.py": "235e40bea7846c0df6618373679a422055d4519a97f9329f778f9d9a5619e2e4",  # public-check: allow (sha256 pin)
                   "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                   "afclaude": "f2cf22ded04500d2734b2f4560409675e6750a9cbc94956319d64bb3bf8354f9",  # public-check: allow (sha256 pin)
                   "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                   "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                   "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                   "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                   "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                   "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"}}  # public-check: allow (sha256 pin)
KIT_NUMBER = re.compile(r"[1-9][0-9]{0,5}\Z")         # kit-renew's arguments (host_exec.py's RENEW_VERSION, RENEW_FINGERPRINT)
KIT_MARK = re.compile(r"[0-9a-f]{64}\Z")
NEW_ARGS_KIT = 14                                      # the first installed kit that knows `--repo` and MODEL_OPTIONS
MODEL_OPTIONS = ("--opus-model", "--sonnet-model")     # ka_resume.sh: what the aliases mean in the session (D-408)
GUARD_KIT = 16                                         # the first kit with the memory guard, `guard-ensure` and `--push-only`
KA_FLAGS = ("--new", "--no-remote-control", "--no-tools", "--push-only")      # ka_resume.sh's options without a value
# rc_send (docs/rc_server_mode.md §4.1, §8; D-288). Kept identical in docker/host_exec.py (it runs
# alone as the SSH forced command; test_host.py compares them).
RC_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")   # a thread's registry `name` (dir + 2 hex)
RC_TEXT_MAX = 16 * 1024                                          # bytes of UTF-8 message text
RC_SEND_FLAGS = ["-p", "--model", "haiku", "--permission-mode", "dontAsk",   # D-047: Haiku in dontAsk
                 "--tools=SendMessage", "--allowedTools=SendMessage", "--strict-mcp-config",   # only that tool exists
                 "--disable-slash-commands", "--output-format", "stream-json", "--verbose"]
RC_HOST_TIMEOUT = 100       # seconds the host side lets the sender run: below rc_continue.SEND_TIMEOUT (the ssh
                            # call's), so it can't deliver after the dispatcher recorded the failure
RC_SEND_PROMPT = ("Call the SendMessage tool exactly once, to the agent named exactly {name!r}, with the "
                  "message between the BEGIN and END lines below as its text, unchanged. If that agent is "
                  "not reachable, do not try any other name or agent and do not retry. Do nothing else. "
                  "Afterwards reply with the tool's result word for word.\nBEGIN\n{text}\nEND")
# The host kit this code was written for (docker/host_exec.py's HOST_KIT_VERSION; test_host_kit.py compares
# them): a kit with another version is the first host check's fail, "re-run the host kit install".
HOST_KIT_VERSION = "19"
HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT_TTL = 2.0          # seconds; one preflight reads many pids, a take-over loop polls
_snapshot = {"at": 0.0, "data": None}


def in_container() -> bool:
    return os.environ.get("AFCLAUDE_IN_CONTAINER", "").strip() not in ("", "0")


def caller_dir():
    """The directory that stands for "here" in a CLI call: $CLAUDE_PROJECT_DIR when it is an absolute path
    (Claude Code sets it for hooks and tools; the host wrapper passes the caller's cwd through `docker exec`,
    where the container's own cwd says nothing), else os.getcwd(). Same order as mcp_server.caller_dir."""
    env = os.environ.get("CLAUDE_PROJECT_DIR", "")
    return os.path.normpath(env) if env and os.path.isabs(env) else os.getcwd()


class HostRepoError(RuntimeError):
    """In a container, the host path of the repo is missing or not an absolute path (D-235)."""


def repo_dir() -> str:
    """The host path of the AFClaude repo (what projects.path holds for this checkout). On the host it
    is the code's own directory. In the container (code at /app) it is AFCLAUDE_HOST_REPO (docker/.env,
    an absolute path; unset or relative raises HostRepoError: no guess, no fallback to /app, D-235). No
    bridge call here, so a bridge outage never breaks work that only reads the DB: check_host() compares
    this value with the installed kit's host.json `repo` and raises on a mismatch."""
    if not in_container():
        return HERE
    v = os.environ.get("AFCLAUDE_HOST_REPO", "").strip()
    if not v.startswith("/"):
        raise HostRepoError("AFCLAUDE_HOST_REPO (the host path of the repo, docker/.env) is not set to an "
                            f"absolute path: {v!r}")
    return os.path.normpath(v)


def local_path(path: str) -> str:
    """The path inside this process for a host path: in a container a path at or under repo_dir()
    becomes the same path under the code directory (the repo's local-only files are linked there);
    anything else, and everything on the host, is returned unchanged."""
    if not in_container() or not path:
        return path
    root = repo_dir()
    if root == HERE:
        return path
    p = os.path.normpath(path)
    if p == root or p.startswith(root + os.sep):
        return HERE + p[len(root):]
    return path


def headless_cwd() -> str:
    """The cwd of a one-shot `claude -p` run directly on the host (usage, Haiku, rc-send): a
    bridge-owned 0700 directory under ~/.local/state/afclaude, never <repo>/data, which the
    container writes: a .claude/settings.json (hooks) there would run on the host. docker/host_exec.py
    uses the same directory for the calls that come over the bridge (and ignores a cwd sent along);
    in the container the value is only a placeholder. AFCLAUDE_HEADLESS_CWD overrides it (tests)."""
    path = os.environ.get("AFCLAUDE_HEADLESS_CWD") or os.path.join(os.path.expanduser("~"), ".local", "state",
                                                                    "afclaude", "cwd")
    if not in_container():
        os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def to_local(text: str) -> str:
    """`text` (a stored command line, a cwd) with every occurrence of the host repo path replaced
    by the code directory: at-jobs scheduled before the code moved to /app still name the host
    path. Only whole path prefixes are replaced (AFClaude-wt-x is not AFClaude)."""
    if not text or not in_container() or repo_dir() == HERE:
        return text
    return re.sub(re.escape(repo_dir()) + r"(?![\w.-])", lambda m: HERE, text)


def login_name():
    """The host account this process's calls run as: AFCLAUDE_BRIDGE_USER (docker/.env: the account the host kit is installed
    for) in a container, else this process's own account. Never a name baked into the code (phase 5e G3)."""
    return os.environ.get("AFCLAUDE_BRIDGE_USER") or pwd.getpwuid(os.getuid()).pw_name


def bridge_user():
    """The account the bridge's ssh logs in as: AFCLAUDE_BRIDGE_USER, required (compose names it from docker/.env, no
    default: D-235)."""
    user = os.environ.get("AFCLAUDE_BRIDGE_USER", "").strip()
    if not user:
        raise HostRepoError("AFCLAUDE_BRIDGE_USER (the host account the kit is installed for, docker/.env) is not set")
    return user


def ssh_argv(remote, multiplex=True):
    """The ssh command that asks the host's host_exec.py to run `remote` (an argv list).
    sshd hands the joined string to the forced command as $SSH_ORIGINAL_COMMAND,
    which host_exec.py splits again with shlex (never a shell). The multiplexing socket's name carries a hash of
    the key path: ssh's %C hashes host, port and user but not the key, so a master opened with another key
    (the pre-kit bridge's) would otherwise carry this call to that key's forced command. multiplex=False: a
    connection of its own, no master socket used or opened (ControlPath=none), for a retry after a call over
    the master did not answer (a hung master would hang the retry too)."""
    e = os.environ.get
    key = e("AFCLAUDE_BRIDGE_KEY", "/run/secrets/host_bridge_ed25519")
    tag = hashlib.sha256(key.encode()).hexdigest()[:12]
    control = (["-o", "ControlMaster=auto", "-o", f"ControlPath=/tmp/afclaude-ssh-{tag}-%C", "-o", "ControlPersist=60"]
               if multiplex else ["-o", "ControlMaster=no", "-o", "ControlPath=none"])
    return ["ssh", "-T", "-i", key,
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile=" + e("AFCLAUDE_BRIDGE_KNOWN_HOSTS", os.path.expanduser("~/.ssh/known_hosts")),
            "-o", "HostKeyAlias=afclaude-host", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
            *control,
            f"{bridge_user()}@{e('AFCLAUDE_BRIDGE_HOST', 'host.docker.internal')}",
            "--", shlex.join(remote)]


def _is_number(v):
    try:
        float(v)
    except ValueError:
        return False
    return True


def _tx_opts(rest):
    """`--head N` / `--tail N` pairs (host_exec.py's transcripts), each at most once."""
    seen = set()
    while rest:
        if len(rest) < 2 or rest[0] not in ("--head", "--tail") or rest[0] in seen or not DIGITS.match(rest[1]):
            return False
        seen.add(rest[0])
        rest = rest[2:]
    return True


def _export_prefix(p):
    """A path prefix of claude-export list: relative, no `.`/`..`/empty part, no control character."""
    return bool(p) and not p.startswith("/") and not {"", ".", ".."} & set(p.split("/")) \
        and not any(ord(c) < 32 or c == "\x7f" for c in p)


def bridge_argv(argv):
    """Map a host command onto host_exec.py's whitelisted shape, or raise ValueError."""
    argv = [str(a) for a in argv]
    if not argv:
        raise ValueError("empty command")
    head, rest = os.path.basename(argv[0]), argv[1:]
    if head == "claude":      # claude auth status / claude doctor are whitelisted by the kit, not here
        return ["claude"] + rest
    if head == "ka_resume.sh":
        return ["ka_resume.sh"] + rest
    if head == "tmux":
        shapes = {"tmux-has": (["has-session", "-t"], []), "tmux-kill": (["kill-session", "-t"], []),
                  "tmux-panes": (["list-panes", "-s", "-t"], ["-F", "#{pane_pid}"]),
                  "tmux-clients": (["list-clients", "-t"], ["-F", "#{client_activity}"]),
                  "tmux-capture": (["capture-pane", "-e", "-p", "-t"], [])}
        for shape, (pre, post) in shapes.items():
            n = len(pre)
            if len(rest) == n + 1 + len(post) and rest[:n] == pre and rest[n + 1:] == post:
                m = (TMUX_PANE if shape == "tmux-capture" else TMUX_NAME).match(rest[n])
                if m:
                    return [shape, m.group(1)]
        if len(rest) == 4 and rest[:2] == ["rename-session", "-t"]:
            m, new_name = TMUX_NAME.match(rest[2]), TMUX_NEW.match(rest[3])
            if m and new_name and rest[2].startswith("="):
                return ["tmux-rename", m.group(1), rest[3]]
    if head in ("kill-claude", "claude-env") and len(rest) == 1 and rest[0].isdigit():
        return argv
    if head in ("proc-snapshot", "usage-cache") and not rest:
        return argv
    if head == "append-note" and len(rest) == 1 and rest[0] in NOTE_FILES:
        return argv
    if head == "rc-send" and len(rest) == 1 and RC_NAME.match(rest[0]):
        return argv
    if head == "kit-version" and not rest:
        return argv
    if head == "kit-renew" and len(rest) == 2 and KIT_NUMBER.match(rest[0]) and KIT_MARK.match(rest[1]):
        return argv
    if head == "host-config" and rest == ["get"]:      # there is no `set`: host.json is the owner's (D-338)
        return argv
    if head in ("tmux-check", "df", "clock", "guard-ensure") and not rest:
        return argv
    if head == "tmux-refuse" and len(rest) == 1 and TMUX_NAME.match("=" + rest[0]):   # no "=" of its own
        return argv
    if head == "sessions" and len(rest) == 1 and CONFIG_ID.match(rest[0]):
        return argv
    if head == "transcripts" and len(rest) >= 3 and CONFIG_ID.match(rest[0]) and rest[1] == "--changed-since" \
            and _is_number(rest[2]) and _tx_opts(rest[3:]):
        return argv
    if head == "transcript-read" and len(rest) == 4 and CONFIG_ID.match(rest[0]) and TX_PATH.match(rest[1]) \
            and not {".", ".."} & set(rest[1].split("/")) and DIGITS.match(rest[2]) and DIGITS.match(rest[3]):
        return argv
    if head == "subagent-meta" and len(rest) == 2 and CONFIG_ID.match(rest[0]) and META_PATH.match(rest[1]) \
            and not {".", ".."} & set(rest[1].split("/")):
        return argv
    if head == "claude-export" and (rest in (["version"], ["host-id"]) or (
            len(rest) >= 3 and rest[0] in ("list", "tar") and rest[1] in EXPORT_SCOPE and EXPORT_SCOPE[rest[1]].match(rest[2])
            and (rest[0] == "list" or len(rest) == 3) and all(_export_prefix(x) for x in rest[3:]))):
        return argv
    if head == "claude-config" and len(rest) == 2 and rest[0] in ("apply", "auth-status") and CONFIG_ID.match(rest[1]):
        return argv                       # apply: the spec on stdin (claudehome.py, phase 5d X2, kit version 9)
    if head == "claude-verify" and len(rest) == 2 and CONFIG_ID.match(rest[0]) and DIGITS.match(rest[1]):
        return argv                       # the {member: sha256} object on stdin (validate_restore.py, phase 5d X6, kit version 14)
    if head == "claude-restore" and len(rest) in (2, 3) and CONFIG_ID.match(rest[0]) and DIGITS.match(rest[1]) \
            and rest[2:] in ([], ["credentials"]):
        return argv                       # the mapped members as a tar on stdin (restore_claude.py, phase 5d X5, kit version 12)
    if head == "claude-purge-dry-run" and len(rest) == 2 and CONFIG_ID.match(rest[0]) and rest[1].startswith("/") \
            and "\0" not in rest[1] and not {".", ".."} & set(rest[1].split("/")):
        return argv
    if head == "doc-files" and len(rest) >= 3 and rest[0] == "read" and rest[1].startswith("/") \
            and set(rest[2:]) <= set(DOC_NAMES) and len(set(rest[2:])) == len(rest[2:]):
        return argv
    raise ValueError(f"no host_exec.py shape for {shlex.join(argv)[:200]!r}")


REPO_COMMANDS = ("append-note", "doc-files", "df", "ka_resume.sh")      # the kit commands that work on an AFClaude checkout


def repo_prefixed(remote):
    """`remote` (a kit shape) with `--repo <AFCLAUDE_HOST_REPO>` in front when the command works on a checkout (D-406): the kit
    then uses that checkout, and only if host.json lists it (`repo` or `repos`), instead of always its first one."""
    return ["--repo", repo_dir(), *remote] if remote and remote[0] in REPO_COMMANDS else remote


def is_old_kit(info, oldest=0):
    """Is this kit-version answer an older kit this code still runs with (OLD_KITS: version and every file), and from
    kit `oldest` on?"""
    return info is not None and info["kit_version"] in OLD_KITS and int(info["kit_version"]) >= oldest \
        and OLD_KITS[info["kit_version"]] == info.get("files")


def for_kit(remote, info):
    """`remote` (a kit shape of REPO_COMMANDS) as the installed kit takes it. `info` is its kit-version answer (None = the
    pre-kit bridge). From NEW_ARGS_KIT on with the `--repo` prefix; an older one denies `--repo` and MODEL_OPTIONS, and a
    session start must not fail for them: it gets the call as before they existed (it works on its one checkout, which
    check_host compares; the session's subagents then follow the project's settings.json)."""
    version = info["kit_version"] if info else ""
    if version.isdigit() and int(version) >= NEW_ARGS_KIT:
        return repo_prefixed(remote)
    if remote[0] != "ka_resume.sh":
        return remote
    out, i = [remote[0]], 1
    while i < len(remote):
        n = 1 if remote[i] in KA_FLAGS else 2
        if remote[i] not in MODEL_OPTIONS:
            out += remote[i:i + n]
        i += n
    if len(out) != len(remote):
        print(f"host kit {version or 'not installed'}: the session's subagent models are not set (needs kit {NEW_ARGS_KIT}, "
              "docker/install_host_bridge.sh)", file=sys.stderr)
    return out


def default_tmux_env(env=None):
    """The environment (default: this process's) for a tmux call of AFClaude's own. Its sessions are in the user's default tmux server, and
    a session's Bash names another one: TMUX_TMPDIR (session_limit.sh in the host kit) and, in a pane, TMUX."""
    return {k: v for k, v in (os.environ if env is None else env).items() if k not in ("TMUX", "TMUX_PANE", "TMUX_TMPDIR")}


def run_on_host(argv, input=None, cwd=None, env=None, timeout=None, multiplex=True):
    """subprocess.run(argv, capture_output=True, text=True) on the host.
    Returns a CompletedProcess (stdout/stderr are str). In the container `cwd` and
    `env` are ignored: host_exec.py runs every command with its own fixed env/cwd; multiplex=False: the ssh
    call does not go over the shared master socket (ssh_argv). A command of REPO_COMMANDS first asks the kit's version,
    within the same timeout: what is sent depends on it (for_kit). When that question fails, its result is the call's
    (nothing else was sent). On the host a
    one-shot `claude -p` gets `--setting-sources user` like the bridge's (docker/host_exec.py): no
    project or local .claude/settings.json (hooks) of its cwd is ever loaded; tmux is the default server (default_tmux_env)."""
    if not in_container():
        if os.path.basename(argv[0]) == "tmux":
            env = default_tmux_env(env)
        if os.path.basename(argv[0]) == "claude" and "-p" in argv and "--setting-sources" not in argv:
            argv = [argv[0], "--setting-sources", "user", *argv[1:]]
        return subprocess.run(argv, input=input, cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=timeout)
    remote = bridge_argv(argv)
    if remote[0] in REPO_COMMANDS:
        end = None if timeout is None else time.monotonic() + timeout
        asked = _ask_kit(30 if timeout is None else min(30, timeout), multiplex)
        if asked.returncode != 0 and not _no_kit(asked):
            return subprocess.CompletedProcess(argv, asked.returncode, asked.stdout, asked.stderr)
        remote = for_kit(remote, _kit_answer(asked))
        timeout = None if end is None else max(1.0, end - time.monotonic())
    r = subprocess.run(ssh_argv(remote, multiplex), input=input, capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL if input is None else None)
    if r.returncode == 126 and "not whitelisted" in r.stderr:
        # the bridge does not know this shape: the pre-kit bridge for a kit-only command, or a kit older than
        # this code. One answer, no extra round trip before the call (D-235)
        raise HostKitError(f"the host bridge does not know {shlex.join(remote)[:80]!r}: it needs the host kit "
                           f"{HOST_KIT_VERSION!r} (run docker/install_host_bridge.sh on the host)")
    return subprocess.CompletedProcess(argv, r.returncode, r.stdout, r.stderr)


class HostKitError(RuntimeError):
    """The installed host kit is not the one this code needs, or does not answer (D-235)."""


class HostKitTooNew(HostKitError):
    """The installed kit's version is NEWER than this code's: the install must not be re-run from this checkout
    (it would downgrade the kit); the matching, newer code is what to deploy."""


def kit_is_newer(installed, expected=None):
    """True when the installed kit version is a number above this code's (versions are counted: "6" < "7")."""
    expected = HOST_KIT_VERSION if expected is None else expected
    return isinstance(installed, str) and installed.isdigit() and expected.isdigit() and int(installed) > int(expected)


def _ask_kit(timeout, multiplex=True):
    return subprocess.run(ssh_argv(bridge_argv(["kit-version"]), multiplex), capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _no_kit(r):
    return r.returncode == 126 and "not whitelisted" in r.stderr


def _kit_answer(r):
    """kit_info()'s value from the answered call `r`."""
    if _no_kit(r):
        return None
    if r.returncode != 0:
        raise HostKitError(f"kit-version failed (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:300]!r}; "
                           "the bridge is down or host.json is missing: "
                           "re-run the host kit install (docker/install_host_bridge.sh)")
    try:
        info = json.loads(r.stdout)
        if not isinstance(info, dict) or not isinstance(info.get("kit_version"), str) \
                or not isinstance(info.get("commands"), list):
            raise ValueError("no kit_version or commands")
    except ValueError as e:
        raise HostKitError(f"kit-version answered something else: {e}: {r.stdout[:200]!r}")
    return info


def kit_info(timeout=30):
    """The installed kit's `kit-version` answer ({kit_version, whitelist_hash, commands, config_format}) over
    the bridge, or None when the bridge is the one from before the host kit (it denies the command as
    "not whitelisted", rc 126: no kit installed yet, a state the callers report). Raises HostKitError when
    the call fails otherwise (bridge down; a kit whose host.json is missing or malformed refuses it too)
    or the answer is not that JSON."""
    return _kit_answer(_ask_kit(timeout))


def has_guard_kit(timeout=30):
    """Is the installed kit GUARD_KIT or newer? On the host itself the scripts are the checkout's own: yes. Raises HostKitError when
    the bridge does not say."""
    if not in_container():
        return True
    info = kit_info(timeout)
    return info is not None and info["kit_version"].isdigit() and int(info["kit_version"]) >= GUARD_KIT


def check_kit(timeout=30, old_ok=False, oldest=0):
    """kit_info(), or HostKitError when its version is not HOST_KIT_VERSION (naming both); old_ok: an older kit of
    OLD_KITS passes too, from kit `oldest` on (export, restore and move: NEW_ARGS_KIT, the first with all their commands;
    D-406: the owner installs once for the move). None: no kit
    installed yet (the legacy bridge answers): the first host check reports that, it is not an error here."""
    info = kit_info(timeout)
    if info is not None and kit_is_newer(info["kit_version"]):
        raise HostKitTooNew(f"host kit version {info['kit_version']!r} is newer than this code's {HOST_KIT_VERSION!r}: "
                            "deploy the matching code (tools/deploy.py from the checkout that has that kit version); "
                            "do not re-run the install from this older checkout")
    if info is not None and info["kit_version"] != HOST_KIT_VERSION and not (old_ok and is_old_kit(info, oldest)):
        raise HostKitError(f"host kit version {info['kit_version']!r}, this code needs {HOST_KIT_VERSION!r}: "
                           "re-run the host kit install (docker/install_host_bridge.sh)")
    return info


def kit_source_hashes():
    """{file name: sha256 hex} of this code's own copies of the kit files (what the install copies)."""
    out = {}
    for name, rel in KIT_FILES:
        with open(os.path.join(HERE, rel), "rb") as fh:
            out[name] = hashlib.sha256(fh.read()).hexdigest()
    return out


def kit_fingerprint(files=None):
    """One sha256 over all files of a kit ({name: sha256}; default: this code's own), as kit_renew.fingerprint computes it."""
    files = kit_source_hashes() if files is None else files
    return hashlib.sha256("".join(f"{name} {files[name]}\n" for name in sorted(files)).encode()).hexdigest()


def renewal_of(info):
    """How the installed kit's last renewal stands, from its kit-version answer: {state: idle|running|done|failed|unknown,
    action, version, from, at, reason}. None: the kit is from before `kit-renew` and reports none."""
    state = (info or {}).get("renew")
    return state if isinstance(state, dict) and isinstance(state.get("state"), str) else None


def platform_of(info):
    """The host's {system, wsl} from a kit-version answer; None from a kit that reports none."""
    platform = (info or {}).get("platform")
    return platform if isinstance(platform, dict) and isinstance(platform.get("system"), str) else None


def request_kit_renew(timeout=30):
    """Ask the installed kit to renew itself to this code's kit (`kit-renew`, over the bridge): it starts and answers at once,
    renewal_of(kit_info()) tells how it ends. HostKitError with the kit's reason when it refuses or does not know the command."""
    r = run_on_host(["kit-renew", HOST_KIT_VERSION, kit_fingerprint()], timeout=timeout)
    if r.returncode != 0:
        raise HostKitError(f"the host part did not start its renewal (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:500]}")


def host_config(timeout=30):
    """The installed kit's host.json (`host-config get`) as a dict; HostKitError when the call fails or
    does not answer JSON."""
    r = run_on_host(["host-config", "get"], timeout=timeout)
    try:
        if r.returncode != 0:
            raise ValueError(f"rc {r.returncode}: {(r.stderr or r.stdout).strip()[:200]!r}")
        conf = json.loads(r.stdout)
        if not isinstance(conf, dict):
            raise ValueError("not an object")
    except ValueError as e:
        raise HostKitError(f"host-config get did not give host.json: {e}")
    return conf


def check_host(timeout=30):
    """The bridge half of the host check (D-164), run by a runner job or the dashboard, never at import or
    per request: kit_info(), and for an installed kit its version (HOST_KIT_VERSION), the sha256 of each kit
    file against this code's own copies (a ka_resume.sh or argument-shape change without a version bump
    shows here; the older kit of OLD_KITS passes, is_old_kit tells) and repo_dir() (AFCLAUDE_HOST_REPO) against host.json's `repo` / `repos`. Any difference raises
    HostKitError: the caller alerts and pauses (D-235, D-257). -> the kit info, or None while no kit is
    installed yet (the pre-kit bridge)."""
    info = check_kit(timeout, old_ok=True)
    if info is None:
        return None
    mine = info.get("files") if is_old_kit(info) else kit_source_hashes()
    theirs = info.get("files")
    if theirs != mine:
        raise HostKitError(f"the installed host kit {info['kit_version']!r} has other files than this code "
                           f"(kit {theirs!r}, here {mine!r}): re-run the host kit install "
                           "(docker/install_host_bridge.sh), and bump HOST_KIT_VERSION if the files changed")
    conf = host_config(timeout)
    listed = [r for r in [conf.get("repo"), *(conf.get("repos") or [])] if isinstance(r, str)]
    if not listed or repo_dir() not in [os.path.normpath(r) for r in listed]:
        raise HostKitError(f"host.json's repo/repos are {listed!r} but AFCLAUDE_HOST_REPO is {repo_dir()!r}: fix docker/.env "
                           "or re-run the host kit install with the right checkout (--add-repo)")
    return info


# ------------------------------------------------------------------ helpers

def kill_claude(pid):
    """SIGTERM a claude process. On the host a vanished pid raises ProcessLookupError
    (as os.kill does); via the bridge a refused/vanished pid just returns False."""
    if not in_container():
        os.kill(int(pid), signal.SIGTERM)
        return True
    return run_on_host(["kill-claude", str(int(pid))], timeout=30).returncode == 0


def claude_env(pid):
    """The CLAUDE* entries of a claude process's environment (list of 'K=V'), or None."""
    if not in_container():
        try:
            env = open(f"/proc/{int(pid)}/environ", "rb").read().split(b"\0")
        except (OSError, ValueError):
            return None
        return [x.decode(errors="replace") for x in env if x.startswith(b"CLAUDE")]
    try:
        r = run_on_host(["claude-env", str(int(pid))], timeout=30)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return [l for l in r.stdout.splitlines() if l.strip()] if r.returncode == 0 else None


def usage_cache():
    """Bridge only: the host's ~/.claude.json cachedUsageUtilization (dict, {} if none).
    A bind mount of ~/.claude.json would go stale: claude replaces that file."""
    r = run_on_host(["usage-cache"], timeout=30)
    if r.returncode != 0:
        raise OSError(f"usage-cache via host bridge failed rc={r.returncode}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout or "{}") or {}


def proc_snapshot(max_age=SNAPSHOT_TTL):
    """Bridge only: {pid: {"ppid": int, "start": str, "argv": [..] or None}} of the host."""
    now = time.monotonic()
    if _snapshot["data"] is None or now - _snapshot["at"] > max_age:
        r = run_on_host(["proc-snapshot"], timeout=30)
        if r.returncode != 0:
            raise OSError(f"proc-snapshot via host bridge failed rc={r.returncode}: {r.stderr.strip()[:200]}")
        raw = json.loads(r.stdout or "{}")
        _snapshot["data"] = {int(k): {"ppid": v[0], "start": str(v[1]), "argv": v[2]} for k, v in raw.items()}
        _snapshot["at"] = now
    return _snapshot["data"]


def proc_info(pid):
    """Bridge only: the proc_snapshot() entry of `pid`, or None if it is not alive."""
    try:
        return proc_snapshot().get(int(pid))
    except (TypeError, ValueError):
        return None


def append_note(path, text):
    """Append `text` to PROGRESS.md / ALERTS.md. In the container the host repo is
    read-only, so the append goes through the bridge (by file name)."""
    if not in_container():
        with open(path, "a") as fh:
            fh.write(text)
        return
    name = os.path.basename(path)
    r = run_on_host(["append-note", name], input=text, timeout=30)
    if r.returncode != 0:
        raise OSError(f"append-note {name} via host bridge failed rc={r.returncode}: {r.stderr.strip()[:200]}")


def rc_send_prompt(name, text):
    """The Haiku sender's prompt: deliver `text` to the rc thread named `name` (rc_send)."""
    return RC_SEND_PROMPT.format(name=name, text=text)


def rc_send(name, text, timeout):
    """One-shot Haiku `claude -p` on the host whose SendMessage delivers `text` into the
    cross-session inbox of the live session named `name` (docs/rc_server_mode.md §4.1: the
    documented sender; the socket protocol is never written by hand). -> CompletedProcess with
    the sender's stream-json on stdout; the caller checks it. In the container this is the
    whitelisted `rc-send NAME` shape (D-164: the container can't reach host sockets). A bad name
    or text raises ValueError; a timeout raises subprocess.TimeoutExpired (D-234)."""
    if not RC_NAME.match(name or ""):
        raise ValueError(f"not an rc thread name: {name!r}")
    if not text or "\0" in text or len(text.encode()) > RC_TEXT_MAX:
        raise ValueError("rc_send text empty, binary or too long")
    if in_container():
        return run_on_host(["rc-send", name], input=text, timeout=timeout)
    return subprocess.run(["claude"] + RC_SEND_FLAGS, input=rc_send_prompt(name, text), cwd=headless_cwd(),
                          capture_output=True, text=True, timeout=timeout)
