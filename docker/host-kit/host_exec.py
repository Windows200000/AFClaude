#!/usr/bin/env python3
"""Whitelisted host executor for the AFClaude manager container (user-chosen design,
2026-09-29: "container = manager, host executes"). The USER installs it as an SSH
forced command (see install_host_bridge.sh). sshd runs it for every call, with the
requested command in $SSH_ORIGINAL_COMMAND. It is split with shlex (never a shell,
never eval), checked against the whitelist below, and run directly. Everything else
is rejected. Every call is logged to <share>/afclaude/host_exec.log (never in a directory the container
can write, and every caller-supplied character outside printable ASCII is escaped).

The container's data directory (host.json's `data`, and every folder of the optional `data_dirs`: a move on one host
lists the old and the new folder side by side, phase 5e E3) is the one place the container can write on the host.
Nothing the kit trusts or runs may live there: host.json's claude, repo, roots and config dirs are refused
inside any of them (at the install and at every read), a launch's cwd and a doc-files directory inside one are
refused, and the headless `claude` calls run in a kit-owned directory of mode 0700 (SAFE_CWD).

It is part of the host kit (docs/phase5b_plan.md §3.2): installed by install_host_bridge.sh into
<share>/afclaude/host-kit/<HOST_KIT_VERSION>/, run through the `current` link. Its machine-specific
values (data dir, allowed roots, repo, Claude binary) are in <share>/afclaude/host.json (sshd passes no env):
a missing or malformed file refuses every command. host.json is written only by the owner's install on
the host (D-338): there is no command that changes it. Python 3.9 compatible (the host's python3).

Allowed (exact shapes), each optionally behind `--repo <checkout>` (the checkout the caller works on: AFCLAUDE_HOST_REPO;
accepted only when host.json's `repo` or `repos` lists it, else a denial; append-note, doc-files read, df and ka_resume.sh's
KA_REPO use it, none given = `repo`; D-406):
  ka_resume.sh --session <uuid> --tmux <name> --message <text> [--cwd <dir under a root>] [--name <t>]
               [--model <m>] [--effort low|medium|high|xhigh|max] [--config-dir <a host.json config_dirs path>]
               [--opus-model <id>] [--sonnet-model <id>]   (what the aliases opus / sonnet mean in the session: its subagents)
               [--new] [--no-remote-control] [--no-tools] [--push-only]   (--push-only: only with --new)
  claude agents --json [--all]
  claude -p --no-session-persistence --permission-mode dontAsk /usage
  claude -p --model haiku <only the flags usage_sampler.py / notify.py use>   (prompt on stdin)
  claude -p --model claude-<opus|sonnet|haiku>-N[-N] <exactly PROBE_ARGS: no tools>   (prompt on stdin; models.py's check, D-408)
  claude stop <8 hex>
  kill-claude <pid>        SIGTERM, only if /proc/<pid>/cmdline is a claude process
  tmux-has <name>          tmux has-session
  claude-env <pid>         the CLAUDE_* lines of /proc/<pid>/environ, claude pids only
  tmux-panes <name>        tmux list-panes -s -F '#{pane_pid}' (pane pids, read-only)
  tmux-kill <name>         tmux kill-session (the dispatcher's cleanup of its own sessions)
  tmux-clients <name>      tmux list-clients -F '#{client_activity}' (read-only: the owner typing in an
                           attached terminal holds a compaction, D-238)
  tmux-capture <name>      tmux capture-pane -e -p (read-only: a draft in the input box holds a compaction)
  guard-ensure             the memory guard of this kit runs (guard_start.py ensure: starts or replaces it if not); 0 = it does
  tmux-refuse <name>       one Escape into the pane, only if it shows a permission prompt or the question about a new
                           tool server right now and nobody typed there lately (D-424); JSON {refused, why}
  tmux-rename <name> <new>
                           tmux rename-session (the one-time rename to a readable name, D-281)
  (<name>: a tmux session name, afc-<[a-z0-9-], at most 36>: TMUX below, names.py)
  proc-snapshot            JSON {pid: [ppid, starttime, argv|null]} of every process; argv only
                           for claude and keepalive.py processes (preflight / watcher lookup)
  usage-cache              JSON of ~/.claude.json "cachedUsageUtilization" (fetchedAtMs, utilization only)
  append-note PROGRESS.md|ALERTS.md   append stdin (<= 16 KB UTF-8 text) to that repo file
  kit-version              JSON {kit_version, whitelist_hash, commands, config_format, files, renew, platform}: the caller
                           compares kit_version and the sha256 of each kit file (`files`) with its own; `renew` = how the
                           last renewal or way back stands ({state: idle|running|done|failed|unknown, action, version,
                           from, at, reason}), `platform` = {system, wsl} of this host
                           (a mismatch = re-run the install)
  kit-renew <version> <fingerprint>
                           the kit renews itself from the commit checked out in host.json's `repo` (D-692;
                           docs/host_part_update_plan.md): a number and 64 hex characters, nothing else, no --repo. Starts
                           this kit's kit_renew.py as a process of its own and answers {"started": true, "version"} at once.
                           Denied for a version that is not higher than the installed one, while a renewal or way back
                           runs, for RENEW_BACKOFF seconds after a failed one, and when the commit's kit has another
                           version or fingerprint (nothing is written then)
  host-config get          the host.json content (JSON) and `claude_config_shared`: {"open": <the default Claude folder can be
                           exported now>, "why": <the reason when not>}, and `resolved`: {"roots", "data"}, the allowed roots and
                           every data folder with links followed, as the trust marks are judged; read-only, the install is its
                           only writer
  transcripts <config-dir-id> --changed-since <epoch> [--head N] [--tail N]
                           JSON: every transcript (*.jsonl, recursive) under <config dir>/projects changed
                           since then: path, size, mtime, and the projected first/last entries (the fields
                           the stall scan, the keep-alive and the compaction timing read); `truncated` true
                           when a cap cut it and `errors` non-empty when a directory or file could not be
                           read (the caller treats both as an error). The output cap (OUT_MAX) is the real
                           limit: a wider answer is denied ("output over"), never cut off
  transcript-read <config-dir-id> <path> <offset> <length>
                           JSON {path, size, mtime, offset, data}: <length> bytes (1..TX_READ_MAX, base64) of one
                           transcript from <offset> on, <path> as `transcripts` lists it (relative to the config
                           dir's projects/, *.jsonl, no symlink in the way); `size` is the file's size now, so a
                           caller that mirrors the file appends until its copy is that long (K4's reader switch)
  subagent-meta <config-dir-id> <path>
                           JSON {path, size, mtime, meta}: the parsed content of one subagent's label file,
                           <path> relative to the config dir's projects/ as <project>/<session>/subagents/
                           agent-<id>.meta.json (same no-symlink walk as transcript-read; a regular single-link
                           file <= META_MAX bytes holding one JSON object, else a denial; a missing file is the
                           denial `subagent-meta: No such file or directory`, which txsource.py reads as "gone")
  sessions <config-dir-id> JSON of the <config dir>/sessions/*.json files (the running-session registry)
  doc-files read <dir> <name>...
                           JSON {name: text|null} of PROGRESS.md / GOALS.md / EXCEPTIONS.md / DECISIONS.md in
                           a directory at or under an allowed root or the repo (regular files, <= 1 MB)
  claude-config apply <config-id>
                           stdin: a JSON spec (phase 5d X2, claude_home.py): whole-file writes of settings.json and CLAUDE.md
                           into AFClaude's own config dir; hooks/<name>.sh|.py, which THE KIT copies itself from the owner's
                           original (the spec names a root of host.json, the hook and its sha256; the file is read from
                           <root>/.claude/hooks/ where that root's .claude/settings.json names it as a PreToolUse hook, and is
                           never sent by the container); a key-level merge into that dir's .claude.json (hasCompletedOnboarding,
                           theme if none, the afclaude stdio MCP entry, hasTrustDialogAccepted of paths at or below a root);
                           and the CLAUDE.md of the root the config dir lies under (only absent or carrying AFClaude's marker
                           line). Only a host.json config_dirs id, never `default` or a dir named .claude; settings.json may
                           carry only the AFClaude hook shapes, each tied to its event (SessionStart: `afclaude hook
                           session-rules`, UserPromptSubmit: `afclaude hook delegation-reminder`, PreToolUse: the copied
                           scripts with the matchers of the owner's own settings) and the AFClaude permission shapes; every
                           other path or key is a denial, checked in full before the first write; idempotent. JSON answer:
                           what was created / updated / unchanged, with the sha256 of each file
  claude-config auth-status <config-id>
                           `claude auth status` with CLAUDE_CONFIG_DIR of that config dir (the login of AFClaude's own dir;
                           the same id and path gates as apply; exit 124 after CHECK_TIMEOUT)
  claude-export list <scope> <id> [<prefix>...]
                           JSON lines for the export (phase 5d X4): {"base": <resolved dir>}, then {"p": path, "t":
                           f|d|l|o, "s": size, "m": mtime[, "to": link target]} per entry below the dir (or below the
                           prefixes), then {"end": <entries>}; links are listed, never followed. <scope>: `config`
                           (<id> a config-dir id), `root` (<id> an index of host.json's roots) or `json` (<id> a
                           config-dir id: only the file `.claude.json`, which for `default` lives in $HOME). The `root`
                           scope lists and reads only CLAUDE.md, .claude/settings.json and .claude/hooks/** (a root list
                           needs prefixes); `default` (config and json) is open only while the owner-written host.json
                           says "claude_config_mode": "shared" and its end date `claude_config_shared_until` (UTC) has not passed;
                           a missing, malformed or too distant date (over SHARED_DAYS_MAX) counts as passed (D-416)
  claude-export tar <scope> <id>
                           stdin: a JSON list of paths relative to the scope's dir; stdout: a pax tar of those
                           regular files, each with its sha256 in the header AFCLAUDE.sha256. Every path is walked from
                           the resolved base with O_NOFOLLOW (no link anywhere in it), a file whose size or mtime
                           changed during its read is read once more, then the call fails ("changed during the read")
  claude-export version    the output of `claude --version`
  claude-export host-id    sha256 hex of "afclaude-host-id\n" and /etc/machine-id (the raw id never leaves the host): the export records
                           it in the bundle, the restore compares it to tell the same host from another one (D-401); no machine
                           id file, or an empty one, is a denial
  claude-restore <config-id> <root-index> [credentials]
                           stdin: a pax tar (phase 5d X5, kit 12), members `config/<rel>` and `root/<rel>`, each a regular
                           file with its sha256 in the header AFCLAUDE.sha256, already mapped to the new places. `config/`
                           is written under the new config dir (a host.json config_dirs id, never `default`, directly in the
                           root of that index; the dir must be missing or empty) and takes STATE only: projects/<encoded dir>/ with
                           *.jsonl transcripts, memory/*.md and <session>/subagents|tool-results/** data files (.jsonl .json .txt .md .log .csv; no CLAUDE.md or AGENTS.md anywhere),
                           file-history/<session id>/<name>, tasks/<session id>/<name or .highwatermark>, todos/<name>.json (exactly
                           that deep, plain names, nothing hidden), history.jsonl and a .claude.json of known state keys (an allowlist; per-project only the trust mark (for
                           a path at or below a root) and last-session keys; mcpServers absent or exactly the afclaude stdio entry). The login (.credentials.json and
                           the .claude.json keys oauthAccount, userID, managedSettingsNoticeSeenOrg) only when the third argument
                           `credentials` is given (the bundle's manifest says they were included, D-174/D-401); primaryApiKey and
                           customApiKeyResponses never. settings*.json, CLAUDE.md, hooks/, agents/, skills/, plugins/, commands/ and
                           every other name are refused (what runs is written by `claude-config apply` from the spec, D-338). `root/`
                           takes only a project's BACKLOG.md and backlog/**/*.md (nothing else: pytest imports a conftest.py, a session
                           follows a CLAUDE.md) into
                           the top level of an existing git clone (a `.git` in it, none above it) below that root. At least one
                           config/ member is required. Files are made with
                           O_EXCL and O_NOFOLLOW from the resolved base (an existing file is a denial; nothing is
                           overwritten), checked against their sha256, given the header's mtime. Never written: the root's
                           CLAUDE.md, anything below a `.claude`. A denial removes everything this call made and names what
                           it could not remove. JSON answer: {config, root, files: {member: sha256}}
  claude-verify <config-id> <root-index>
                           stdin: a JSON object {member: sha256} (phase 5d X6, kit 14), the members `config/<rel>` and `root/<rel>`
                           a restore wrote (claude-restore's names, and only what claude-restore may write: the same allowlist).
                           READ-ONLY: nothing is written or created; the files are opened with O_NOFOLLOW from the resolved base
                           (the config dir of that id, or the root of that index) and hashed; no content leaves the host. JSON
                           answer: {config, root, checked, ok, missing, missing_count, mismatch, mismatch_count, bad, bad_count}
                           (the lists name the first 50: a mismatch is a file whose sha256 is not the one asked for, a bad one
                           is no regular file, reached through a link or changed during its read)
  claude-purge-dry-run <config-id> <path>
                           `claude purge --dry-run <path>` with CLAUDE_CONFIG_DIR of that config dir (nothing is
                           deleted; <path> at or below an allowed root, resolved: Claude Code records a project by its
                           resolved working directory, and export.py fails when the plan lists no dir for a project
                           dir it asked about): the export's cross-check
  claude auth status       the login state (the host check); claude doctor: the settings check
  tmux-check               creates and kills the tmux session afc-check (the host check)
  df                       JSON of the free space under the Claude dir and the repo
  clock                    JSON {epoch_ms} of the host clock (drift check)
  (<config-dir-id>: `default` = ~/.claude, or a key of host.json's optional `config_dirs`)
  rc-send <name>           a one-shot Haiku `claude -p` (RC_SEND_FLAGS: dontAsk, the SendMessage tool
                           only) asked to SendMessage stdin (<= 16 KB UTF-8 text) to the session named
                           <name> (RC_NAME): the dispatcher's continue of a `claude rc` thread
                           (docs/rc_server_mode.md §4.1); prompt and flags fixed here. Denied unless
                           <name> is one live ~/.claude/sessions entry, sdk-cli and idle; stopped
                           after RC_HOST_TIMEOUT seconds (exit 124)
"""
from __future__ import annotations

import base64
import datetime
import glob
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, NamedTuple, NoReturn, Optional, Set, Tuple

# The kit version: bumped with every change of the whitelist (a new command, a new shape) or of the
# host.json format (13: the optional `data_dirs`, `--edit-config`, ka_resume.sh's KA_DATA_DIRS/KA_REPO; 14: `claude-verify`, `--no-tools`, `--opus-model` / `--sonnet-model`, `--model` required, the model probe; 15: ka_resume.sh's refusing hooks, `tmux-refuse`; 16: the memory
# protection: session_limit.sh, guard_start.py, memory_guard.py, memcap.py; `guard-ensure`, `--push-only`; 17: the config dir's settings.json may switch off
# connectors, account skills and plugins, the page tools and single skills, and hold permissions.deny rules, D-703; 18: the wrapper runs `afclaude setup` in the runner's container; 19: `kit-renew`, kit_renew.py in the kit). host.py's HOST_KIT_VERSION is the same string (test_host_kit.py compares them) and
# the container's host check calls `kit-version` against it.
HOST_KIT_VERSION = "19"
CONFIG_FORMAT = 2
# every command head the whitelist knows (the elif chain in main(); test_host_kit.py compares the two)
COMMANDS = ("append-note", "claude", "claude-config", "claude-env", "claude-export", "claude-purge-dry-run", "claude-restore", "claude-verify", "clock", "df", "doc-files", "guard-ensure", "host-config", "ka_resume.sh",
            "kill-claude", "kit-renew", "kit-version", "proc-snapshot", "rc-send", "sessions", "tmux-capture", "tmux-check",
            "subagent-meta", "tmux-clients", "tmux-has", "tmux-kill", "tmux-panes", "tmux-refuse", "tmux-rename", "transcript-read",
            "transcripts", "usage-cache")
OUT_MAX = 2 * 1024 * 1024    # bytes of output this file produces itself (the commands it only runs write straight through)
KIT_DIR = os.path.dirname(os.path.abspath(__file__))   # <share>/afclaude/host-kit/current when run by sshd
KIT_FILES = ("host_exec.py", "ka_resume.sh", "afclaude", "session_limit.sh", "guard_start.py", "memory_guard.py", "memcap.py",
             "docker", "docker-compose", "systemd-run", "kit_renew.py")   # what `kit-version` hashes (the install copies exactly these;
                                                         # `afclaude` is docker/host-kit/afclaude_host.py, the host wrapper, K5)
# Run by sshd (a forced command with a client command) SSH_ORIGINAL_COMMAND is set: then no env override below
# is read (sshd's AcceptEnv / PermitUserEnvironment must never be able to move host.json or the log) and the
# `--run` test entry is refused. The tests run this file without it and pass the command as `--run <command>`.
FORCED = "SSH_ORIGINAL_COMMAND" in os.environ
# host.json: next to host-kit/, i.e. <share>/afclaude/host.json (override: tests only)
HOST_JSON = (None if FORCED else os.environ.get("AFCLAUDE_HOST_JSON")) or \
    os.path.join(os.path.dirname(os.path.dirname(KIT_DIR)), "host.json")
LOG_OVERRIDE = None if FORCED else os.environ.get("AFCLAUDE_HOST_EXEC_LOG")   # override: tests only
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HEX8 = re.compile(r"^[0-9a-f]{8}$")
# the tmux session names (names.TMUX_RE; kept here: this file runs alone as the SSH forced command)
TMUX = re.compile(r"^(afc-[a-z0-9-]{1,36})\Z")
HOME = pwd.getpwuid(os.getuid()).pw_dir if FORCED else os.path.expanduser("~")
ENV = {"HOME": HOME, "USER": os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name, "LANG": "C.UTF-8",
       "PATH": os.path.join(HOME, ".local/bin") + ":/usr/local/bin:/usr/bin:/bin",
       "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", "TERM": "xterm-256color"}
HAIKU_FLAGS = {"-p", "--model", "haiku", "--no-session-persistence", "--output-format", "json",
               "stream-json", "--verbose", "--permission-mode", "dontAsk", "--tools=",
               "--tools=PushNotification", "--allowedTools=PushNotification",
               "--strict-mcp-config", "--disable-slash-commands"}

# ka_resume.sh's free-text options: no leading dash (a value must never read as an option of claude), a short
# plain model id, a display name without control characters and at most 100 long (review k2 N3)
MODEL = re.compile(r"^[A-Za-z0-9][\w.\-]{0,63}\Z")
# a full id of a class AFClaude uses (models.MODEL_ID): one or two digits each, so no alias, no dated id, no `[1m]`
MODEL_ID = re.compile(r"^claude-(opus|sonnet|haiku)-[0-9]{1,2}(-[0-9]{1,2})?\Z")
# the model probe (models.probe): these arguments after `-p --model <MODEL_ID>`, in this order and nothing else
PROBE_ARGS = ["--no-session-persistence", "--output-format", "json", "--tools=", "--strict-mcp-config",
              "--permission-mode", "dontAsk", "--disable-slash-commands"]
NAME = re.compile(r"^[^\-\s\x00-\x1f\x7f-\x9f][^\x00-\x1f\x7f-\x9f]{0,99}\Z")

# rc-send: kept identical to host.py's RC_NAME / RC_TEXT_MAX / RC_SEND_FLAGS / RC_SEND_PROMPT (test_host.py)
RC_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
RC_TEXT_MAX = 16 * 1024
RC_SEND_FLAGS = ["-p", "--model", "haiku", "--permission-mode", "dontAsk",
                 "--tools=SendMessage", "--allowedTools=SendMessage", "--strict-mcp-config",
                 "--disable-slash-commands", "--output-format", "stream-json", "--verbose"]
RC_HOST_TIMEOUT = 100       # seconds the sender may run here: below the container's 120 s ssh timeout
SESSIONS = (None if FORCED else os.environ.get("AFCLAUDE_HOST_EXEC_SESSIONS")) or os.path.join(HOME, ".claude/sessions")   # override: tests only
RC_SEND_PROMPT = ("Call the SendMessage tool exactly once, to the agent named exactly {name!r}, with the "
                  "message between the BEGIN and END lines below as its text, unchanged. If that agent is "
                  "not reachable, do not try any other name or agent and do not retry. Do nothing else. "
                  "Afterwards reply with the tool's result word for word.\nBEGIN\n{text}\nEND")
# The directory the headless `claude` calls (-p, rc-send, the checks) run in: kit-owned, mode 0700, in no
# directory the container can write, so no project settings, hooks or CLAUDE.md of the data dir load (H3)
SAFE_CWD = os.path.join(HOME, ".local/state/afclaude/cwd")
SETTINGS_ARGS = ["--setting-sources", "user"]                # the headless calls load the owner's user settings only
LOG_LINE_MAX = 600                                          # chars of one log line
CONFIG_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")      # a Claude config dir's id (`default` = ~/.claude)
DOC_NAMES = ("PROGRESS.md", "GOALS.md", "EXCEPTIONS.md", "DECISIONS.md")   # doc-files read: these only
DOC_MAX = 1024 * 1024                                       # bytes of one doc file
TX_MAX_FILES = 2000                                         # transcripts: files / entries per call
TX_MAX_ENTRIES = 20
TX_TEXT = 300                                               # chars of an entry's text in the projection
TX_TAIL_READ = 16 * 1024 * 1024                             # most bytes read back from a file's end for its tail
SESSIONS_MAX = 500
TX_READ_MAX = 1024 * 1024                                   # bytes of one transcript-read answer (base64 stays under OUT_MAX)
TX_PATH = re.compile(r"^[A-Za-z0-9_.@+=-]+(/[A-Za-z0-9_.@+=-]+)*\.jsonl\Z")
META_MAX = 64 * 1024                                        # bytes of one subagent .meta.json (subagent-meta)
META_PATH = re.compile(r"^[A-Za-z0-9_.@+=-]+/[A-Za-z0-9_.@+=-]+/subagents/agent-[A-Za-z0-9_-]+\.meta\.json\Z")
UINT = re.compile(r"[0-9]{1,16}\Z")                         # a number argument (str.isdigit() takes Unicode digits)
RENEW_VERSION = re.compile(r"[1-9][0-9]{0,5}\Z")           # kit-renew's two arguments (kit_renew.VERSION_RE, FINGERPRINT_RE)
RENEW_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
RENEW_BACKOFF = 600                                          # seconds after a failed renewal in which the next is refused
CHECK_SESSION = "afc-check"                                 # tmux-check's session; names.py never generates it (reserved there)
GUARD_TIMEOUT = 100                                         # guard-ensure: above guard_start.BUDGET, below the container's 120 s
CHECK_TIMEOUT = 60                                          # seconds the check commands may run (exit 124)
MAX_ROOTS = 8
EXPORT_SCOPES = ("config", "root", "json")                  # claude-export <scope> <id>
EXPORT_LIST_MAX = 500_000                                   # entries of one listing
EXPORT_PATHS_MAX = 500_000                                  # paths of one tar request
EXPORT_STDIN_MAX = 64 * 1024 * 1024                         # bytes of that request
EXPORT_FILE_MAX = 4 * 1024 ** 3                             # bytes of one exported file
EXPORT_TOTAL_MAX = 16 * 1024 ** 3                           # bytes of one tar stream
EXPORT_SPOOL_MEM = 8 * 1024 * 1024                          # a file up to this size is held in memory, else spooled to SAFE_CWD
EXPORT_BLOCK = 1024 * 1024
CLAUDE_JSON = ".claude.json"
SHARED_DAYS = 14                                            # `shared` ends that many days after the install that wrote it (D-416) ...
SHARED_DAYS_MAX = 60                                        # ... or after another number, this at most (the installer's CCDAYS_MAX)
SHARED_FMT = "%Y-%m-%dT%H:%M:%SZ"
SHARED_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
# test hook: called after each full read of a file (claude-export tar); None in production
EXPORT_AFTER_READ: Optional[Any] = None


def shared_until_text(days: int) -> str:
    """The end date the install writes: now plus `days`, UTC."""
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).strftime(SHARED_FMT)


def not_shared_why(c: "Config") -> str:
    """Why the default Claude dir is closed to the export commands now, or "" while it is open: host.json says claude_config_mode
    shared and its end date is ahead, by SHARED_DAYS_MAX days at most. A missing, malformed or too distant date counts as passed
    (D-416). The dashboard's reads (transcripts, transcript-read, subagent-meta, sessions) don't ask this: open in either mode."""
    if c.config_mode != "shared":
        return "the default config dir is exported only while host.json says claude_config_mode shared"
    raw, how = c.shared_until, "; the owner's install sets a new one (--claude-config-mode shared)"
    if raw is None:
        return "claude_config_mode shared has no end date (claude_config_shared_until) in host.json and counts as ended" + how
    try:
        if not isinstance(raw, str) or not SHARED_RE.match(raw):
            raise ValueError
        end = datetime.datetime.strptime(raw, SHARED_FMT).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return "claude_config_mode shared: the end date claude_config_shared_until in host.json is malformed and counts as passed" + how
    now = datetime.datetime.now(datetime.timezone.utc)
    if end <= now:
        return f"claude_config_mode shared ended at {raw}" + how
    if end > now + datetime.timedelta(days=SHARED_DAYS_MAX):
        return f"claude_config_mode shared: the end date {raw} is more than {SHARED_DAYS_MAX} days ahead and counts as passed" + how
    return ""


def shared_line(c: "Config") -> str:
    """The line the install prints for a host.json that says shared ("" for separate)."""
    if c.config_mode != "shared":
        return ""
    why = not_shared_why(c)
    rest = "the conversations and the list of running sessions there stay readable for the dashboard, in either mode"
    return f"the export of your default Claude folder (login, settings, memory notes) stays closed: {why}; {rest}" if why else \
        f"the container can read your whole default Claude folder, login included, until {c.shared_until} (UTC); then its export ends " \
        f"(login, settings, memory notes); {rest}"


def default_dir_gate(real_config_dir: str) -> None:
    """The default Claude dir (~/.claude, with ~/.claude.json beside it) is exported only while the owner-written host.json
    says claude_config_mode shared and the end date there has not passed (not_shared_why): a denial otherwise, whichever id (or a
    config_dirs entry that points at it) names it."""
    if real_config_dir in (os.path.realpath(os.path.join(HOME, ".claude")), os.path.realpath(HOME)):
        why = not_shared_why(cfg())
        if why:
            deny(f"claude-export: {why}")


def export_base(scope: str, ident: str) -> str:
    """The resolved directory a claude-export scope reads: config <id>: that config dir; json <id>: the directory that
    holds its .claude.json ($HOME for `default`, else the config dir); root <n>: host.json's n-th root. Never inside the
    container-writable data directory; anything else is a denial."""
    if scope not in EXPORT_SCOPES:
        deny("claude-export: scope")
    if scope == "root":
        if not UINT.match(ident) or int(ident) >= len(cfg().roots):
            deny("claude-export: root index")
        base = cfg().roots[int(ident)]
    elif scope == "json" and ident == "default":
        base = HOME
    else:
        base = config_dir(ident)
    real = os.path.realpath(base)
    if scope in ("config", "json"):
        default_dir_gate(real)
    if in_data(real):
        deny("claude-export: inside the data directory")
    if not os.path.isdir(real):
        deny("claude-export: no such directory")
    return real


ROOT_FILES = ("CLAUDE.md", ".claude/settings.json")          # the root scope reads these and ROOT_HOOKS/**, nothing else
ROOT_HOOKS = ".claude/hooks"


PROJECT_LOCAL_FILES = ("BACKLOG.md",)      # the gitignored files AFClaude reads in a project directory below a root (phase 5e G2):
PROJECT_LOCAL_DIRS = ("backlog",)          # the same lists as project_docs.PROJECT_LOCAL_* (test_export pins them equal)


def project_local_depth(parts: List[str]) -> Optional[int]:
    """How many directories lie above a project's local file or directory in `parts`: the project directory is one or two
    components below the root (`<project>` after the move, `work/<project>` in the legacy workspace), and in it comes `BACKLOG.md`
    itself, or `backlog` and anything in it. No hidden component, so `.git/` and `.claude/` of a project are never reached.
    None when `parts` is no such path."""
    if any(p.startswith(".") for p in parts):
        return None
    for depth in (1, 2):
        rest = parts[depth:]
        if rest and (rest == list(PROJECT_LOCAL_FILES) or rest[0] in PROJECT_LOCAL_DIRS):
            return depth
    return None


def project_local_ok(rel: str) -> bool:
    """A project's local path, file or directory (the walk reaches the directories through it)."""
    return project_local_depth(rel.split("/")) is not None


INSTRUCTION_FILES = ("claude.md", "claude.local.md", "agents.md")      # casefolded: Claude Code reads one as instructions wherever it lies


def project_local_file_ok(rel: str) -> bool:
    """A project's local FILE the export lists and the restore writes: `BACKLOG.md` or a `*.md` below `backlog/` and nothing else
    (a conftest.py or __init__.py there would be run by the host's pytest, D-401), and no instruction file: a CLAUDE.md in
    `backlog/` would instruct every session that reads there."""
    return project_local_ok(rel) and rel.endswith(".md") and rel.split("/")[-1].casefold() not in INSTRUCTION_FILES


def root_file_ok(rel: str) -> bool:
    return rel in ROOT_FILES or rel.startswith(ROOT_HOOKS + "/") or project_local_file_ok(rel)


def root_walk_ok(rel: str) -> bool:
    """Is `rel` (a file or a directory) inside what the root scope lists: a ROOT_FILES file, `.claude` and `.claude/hooks`
    themselves (to reach them), everything below `.claude/hooks`, and a project's local files (project_local_ok)?"""
    return root_file_ok(rel) or rel in (".claude", ROOT_HOOKS) or project_local_ok(rel)


MACHINE_ID = (None if FORCED else os.environ.get("AFCLAUDE_MACHINE_ID_FILE")) or "/etc/machine-id"     # override: tests only


def host_id() -> str:
    """The host's identity for the export and the restore (D-401): sha256 of a fixed prefix and the machine id, so the raw id
    never leaves the host. A missing or empty machine id file is a denial (no host identity, no export)."""
    try:
        with open(MACHINE_ID, "r", encoding="ascii") as fh:
            mid = fh.read(256).strip()
    except (OSError, UnicodeError) as e:
        deny(f"claude-export host-id: {MACHINE_ID} can't be read ({type(e).__name__})")
    if not mid:
        deny(f"claude-export host-id: {MACHINE_ID} is empty")
    return hashlib.sha256(b"afclaude-host-id\n" + mid.encode("ascii")).hexdigest()


def export_rel(rel: object, scope: str) -> str:
    """A path of a claude-export request: relative, normalised ('/'-separated, no `.`/`..`/empty part, no NUL), valid UTF-8;
    in the json scope only `.claude.json`. Else a denial."""
    if not isinstance(rel, str) or not rel or len(rel) > 4096 or "\0" in rel or rel.startswith("/"):
        deny("claude-export: path")
    if any(p in ("", ".", "..") for p in rel.split("/")):
        deny("claude-export: path")
    try:
        rel.encode("utf-8")
    except UnicodeError:
        deny("claude-export: path is not UTF-8")
    if scope == "json" and rel != CLAUDE_JSON:
        deny("claude-export: the json scope reads .claude.json only")
    if scope == "root" and not root_walk_ok(rel):
        deny("claude-export: the root scope reads CLAUDE.md, .claude/settings.json, .claude/hooks/ and a project's BACKLOG.md / backlog/ only")
    return rel


def export_entry(path: str, rel: str) -> Dict[str, Any]:
    st = os.lstat(path)
    if stat.S_ISREG(st.st_mode):
        kind = "f"
    elif stat.S_ISDIR(st.st_mode):
        kind = "d"
    elif stat.S_ISLNK(st.st_mode):
        kind = "l"
    else:
        kind = "o"
    out: Dict[str, Any] = {"p": rel, "t": kind, "s": st.st_size if kind == "f" else 0, "m": int(st.st_mtime)}
    if kind == "l":
        out["to"] = os.readlink(path)
    return out


def export_list(args: List[str]) -> None:
    """claude-export list <scope> <id> [<prefix>...] -> JSON lines on stdout (see the docstring). Links are listed and
    never followed; a prefix is walked from the base without a link in its way. An error mid-way is a denial (rc 126)."""
    if len(args) < 2:
        deny("claude-export list needs <scope> <id>")
    scope, base = args[0], export_base(args[0], args[1])
    if scope == "root" and not args[2:]:
        deny("claude-export: a root listing needs prefixes (CLAUDE.md, .claude)")
    prefixes = [export_rel(p, scope) for p in args[2:]] if args[2:] else ([CLAUDE_JSON] if scope == "json" else [""])
    out = sys.stdout
    out.write(json.dumps({"base": base}) + "\n")
    count = 0
    seen: Set[str] = set()
    for pre in prefixes:
        parts = pre.split("/") if pre else []
        for i in range(1, len(parts)):                       # no link in the way to the prefix
            if os.path.islink(os.path.join(base, *parts[:i])):
                deny("claude-export: a link in the way of a prefix")
        top = os.path.join(base, pre) if pre else base
        if not os.path.lexists(top):
            continue
        todo = [(top, pre)]
        try:
            while todo:
                path, rel = todo.pop()
                if rel in seen:
                    continue
                seen.add(rel)
                if scope == "root" and rel and not root_walk_ok(rel):
                    continue                  # inside a prefix but outside what the root scope lists (.claude/other)
                if rel:
                    e = export_entry(path, rel)
                    if scope == "root" and e["t"] != "d" and not root_file_ok(rel):
                        continue              # a project's backlog/ file that is no *.md: neither listed nor carried (D-401)
                    count += 1
                    if count > EXPORT_LIST_MAX:
                        deny(f"claude-export: more than {EXPORT_LIST_MAX} entries")
                    try:
                        rel.encode("utf-8")
                    except UnicodeError:
                        deny("claude-export: a file name that is not UTF-8")
                    out.write(json.dumps(e) + "\n")
                    if e["t"] != "d":
                        continue
                dfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)   # a dir swapped for a link meanwhile: refused
                try:
                    with os.scandir(dfd) as it:
                        names = sorted(x.name for x in it)
                finally:
                    os.close(dfd)
                todo.extend(reversed([(os.path.join(path, n), (rel + "/" + n) if rel else n) for n in names]))
        except OSError as e:
            deny(f"claude-export list: {e.strerror}")
    out.write(json.dumps({"end": count}) + "\n")


def export_open(base: str, rel: str) -> Tuple[int, List[int]]:
    """Open the regular file `rel` below `base` with O_NOFOLLOW at every step (a link anywhere in the path is a denial).
    -> (the file's fd, every fd opened: the caller closes them)."""
    parts = rel.split("/")
    fds: List[int] = []
    try:
        cur = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        fds.append(cur)
        for part in parts[:-1]:
            cur = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
            fds.append(cur)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cur)
        fds.append(fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            deny(f"claude-export: {rel} is not a regular file")
    except OSError as e:
        for f in fds:
            os.close(f)
        deny(f"claude-export: {rel}: {e.strerror}")
    return fd, fds


def export_read(base: str, rel: str) -> Tuple[Any, os.stat_result, str]:
    """The content of `rel` (a spool, positioned at 0), its stat and its sha256. A file whose size, mtime or inode
    changed during the read (or whose length is not what the stat said) is read once more; the second change is a
    denial `<rel> changed during the read`."""
    for _attempt in (1, 2):
        fd, fds = export_open(base, rel)
        spool = tempfile.SpooledTemporaryFile(max_size=EXPORT_SPOOL_MEM, dir=safe_cwd())
        try:
            before = os.fstat(fd)
            h, size = hashlib.sha256(), 0
            while True:
                block = os.read(fd, EXPORT_BLOCK)
                if not block:
                    break
                size += len(block)
                if size > EXPORT_FILE_MAX:
                    deny(f"claude-export: {rel} is over {EXPORT_FILE_MAX} bytes")
                h.update(block)
                spool.write(block)
            if EXPORT_AFTER_READ is not None:
                EXPORT_AFTER_READ(base, rel)
            after = os.fstat(fd)
        except OSError as e:
            deny(f"claude-export: {rel}: {e.strerror}")
        finally:
            for f in fds:
                os.close(f)
        same = (before.st_size, before.st_mtime_ns, before.st_ino) == (after.st_size, after.st_mtime_ns, after.st_ino)
        if same and size == after.st_size:
            spool.seek(0)
            return spool, after, h.hexdigest()
        spool.close()
    deny(f"claude-export: {rel} changed during the read")


def export_tar(args: List[str], request: bytes) -> None:
    """claude-export tar <scope> <id>, the JSON list of paths in `request` -> a pax tar on stdout (each file with its
    sha256 in AFCLAUDE.sha256). Any denial ends the stream with rc 126: the caller discards what it got."""
    import tarfile
    if len(args) != 2:
        deny("claude-export tar needs <scope> <id>")
    scope = args[0]
    base = export_base(scope, args[1])
    try:
        paths = json.loads(request.decode("utf-8"))
    except ValueError:
        deny("claude-export tar: the request is not a JSON list")
    if not isinstance(paths, list) or not 1 <= len(paths) <= EXPORT_PATHS_MAX or len(set(map(str, paths))) != len(paths):
        deny("claude-export tar: the request must be a list of 1.." + str(EXPORT_PATHS_MAX) + " different paths")
    rels = [export_rel(p, scope) for p in paths]
    if scope == "root" and not all(root_file_ok(r) for r in rels):
        deny("claude-export: the root scope's files are CLAUDE.md, .claude/settings.json, .claude/hooks/** and a project's BACKLOG.md / backlog/**")
    total = 0
    sys.stdout.flush()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for rel in rels:
            spool, st, digest = export_read(base, rel)
            try:
                total += st.st_size
                if total > EXPORT_TOTAL_MAX:
                    deny(f"claude-export: more than {EXPORT_TOTAL_MAX} bytes in one stream")
                ti = tarfile.TarInfo(rel)
                ti.size, ti.mtime, ti.mode, ti.uid, ti.gid = st.st_size, int(st.st_mtime), 0o600, 0, 0
                ti.pax_headers = {"AFCLAUDE.sha256": digest}
                tar.addfile(ti, spool)
            finally:
                spool.close()


def whitelist_hash() -> str:
    """What `kit-version` reports next to the version: a hash of the command heads, so a command added
    without a version bump shows (test_host_kit.py pins the pair)."""
    return hashlib.sha256("\n".join(sorted(COMMANDS)).encode()).hexdigest()[:16]


def kit_file(name: str) -> str:
    """The path of a kit file: next to this file when installed (<share>/afclaude/host-kit/<version>/). Run from a
    checkout (docker/host-kit/, the tests and the install's --print-version) ka_resume.sh, memory_guard.py and
    tools/memcap.py are the repo's own, kit_renew.py is docker/'s, `afclaude` is afclaude_host.py and the three shims are tool_shim.py beside this file."""
    path = os.path.join(KIT_DIR, name)
    if not os.path.exists(path) and os.path.basename(os.path.dirname(KIT_DIR)) == "docker":
        beside = {"afclaude": "afclaude_host.py", "docker": "tool_shim.py", "docker-compose": "tool_shim.py", "systemd-run": "tool_shim.py"}
        if name in beside:
            return os.path.join(KIT_DIR, beside[name])
        if name == "kit_renew.py":
            return os.path.join(os.path.dirname(KIT_DIR), name)
        return os.path.join(os.path.dirname(os.path.dirname(KIT_DIR)), *(("tools", name) if name == "memcap.py" else (name,)))
    return path


def kit_file_hashes() -> Dict[str, str]:
    """{file name: sha256 hex} of the kit files this process runs from (KIT_FILES in KIT_DIR). `kit-version`
    reports them: ka_resume.sh and the argument shapes change on main without the command list changing,
    and the container compares them with its own copies (test_host_kit.py pins them with the version)."""
    out: Dict[str, str] = {}
    for name in KIT_FILES:
        try:
            with open(kit_file(name), "rb") as fh:
                out[name] = hashlib.sha256(fh.read()).hexdigest()
        except OSError as e:
            deny(f"kit file {name} unreadable: {e.strerror}")
    return out


# ------------------------------------------------------------------ host.json

class Config(NamedTuple):
    roots: List[str]     # allowed directories (a launch's cwd, project files); symlinks resolved at use
    repo: str            # the checkout the kit's source came from: the notes (PROGRESS.md, ALERTS.md)
    claude: str          # the Claude binary
    data: str            # the data directory the container mounts read-write: nothing above is allowed inside it
    config_dirs: Tuple[Tuple[str, str], ...] = ()   # optional: (id, Claude config dir) beyond `default` (~/.claude)
    config_mode: str = "separate"   # optional `claude_config_mode`: "shared" opens the export of the default config dir (D-165, D-338)
    data_dirs: Tuple[str, ...] = ()  # optional: more container-writable data folders beside `data` (a same-host move lists the old
                                     # and the new one side by side, phase 5e E3); each is refused exactly as `data` is
    repos: Tuple[str, ...] = ()      # optional: more AFClaude checkouts beside `repo` (the new clone next to the old one, D-406); the
                                     # kit uses the one the container names (`--repo DIR` before the command), only if listed
    shared_until: Any = None         # optional `claude_config_shared_until`: the end date of `shared`, as it stands in the file (a bad
                                     # one is no error, it counts as passed: not_shared_why)


class ConfigError(Exception):
    pass


def data_folders(cfg_: Config) -> List[str]:
    """Every container-writable data folder host.json names: `data`, then `data_dirs`."""
    return [cfg_.data, *cfg_.data_dirs]


def repo_folders(cfg_: Config) -> List[str]:
    """Every AFClaude checkout host.json names: `repo`, then `repos`."""
    return [cfg_.repo, *cfg_.repos]


_named_repo: Optional[str] = None      # the checkout the caller named with `--repo DIR` (main sets it; only a listed one)


def repo_path() -> str:
    """The checkout this call works on: the one the container named (already checked to be listed), else host.json's `repo`."""
    return _named_repo or cfg().repo


def in_data(real: str) -> bool:
    """The resolved path `real` is at or below any data folder (resolved too): nothing is read, run or written there."""
    return any(inside(real, os.path.realpath(d)) for d in data_folders(cfg()))


def _abs_path(v: Any, what: str) -> str:
    if not isinstance(v, str) or not v.startswith("/") or "\0" in v:
        raise ConfigError(f"{what} must be an absolute path")
    if os.path.normpath(v) != v or v == "/":
        raise ConfigError(f"{what} must be a normalized path below /, no '..' or '//': {v!r}")
    return v


def parse_config(text: str) -> Config:
    """host.json's text -> Config, or ConfigError. These keys: format (CONFIG_FORMAT), roots (1..MAX_ROOTS
    absolute paths), repo, claude, data (absolute paths), and optionally config_dirs ({id: absolute path}),
    data_dirs (more data folders, MAX_ROOTS at most, none twice or equal to `data`), repos (more checkouts, same rules
    against `repo`) and claude_config_mode ("shared"|"separate", written by the owner only: claude-export reads the default config dir
    and ~/.claude.json only while it says shared) with claude_config_shared_until, its end date (any value is taken here: a bad one
    must not stop the kit, not_shared_why treats it as passed)."""
    try:
        d = json.loads(text)
    except ValueError as e:
        raise ConfigError(f"not JSON: {e}")
    base = {"format", "roots", "repo", "claude", "data"}
    if not isinstance(d, dict) or not base <= set(d) <= base | {"config_dirs", "claude_config_mode", "claude_config_shared_until", "data_dirs",
                                                                  "repos"}:
        raise ConfigError("must be an object with the keys format, roots, repo, claude, data (and optionally config_dirs, "
                          "data_dirs, repos, claude_config_mode, claude_config_shared_until)")
    mode = d.get("claude_config_mode", "separate")
    if mode not in ("shared", "separate"):
        raise ConfigError("claude_config_mode must be shared or separate")
    if d["format"] != CONFIG_FORMAT or isinstance(d["format"], bool):
        raise ConfigError(f"format {d['format']!r}, this kit reads {CONFIG_FORMAT}")
    roots = d["roots"]
    if not isinstance(roots, list) or not 1 <= len(roots) <= MAX_ROOTS or len(set(map(str, roots))) != len(roots):
        raise ConfigError(f"roots must be a list of 1..{MAX_ROOTS} different paths")
    dirs = d.get("config_dirs", {})
    if not isinstance(dirs, dict) or len(dirs) > MAX_ROOTS or not all(
            isinstance(k, str) and CONFIG_ID.match(k) and k != "default" for k in dirs):
        raise ConfigError(f"config_dirs must be an object of at most {MAX_ROOTS} ids ({CONFIG_ID.pattern}, not "
                          "'default') to absolute paths")
    more = d.get("data_dirs", [])
    if not isinstance(more, list) or len(more) > MAX_ROOTS:
        raise ConfigError(f"data_dirs must be a list of at most {MAX_ROOTS} paths")
    data = _abs_path(d["data"], "data")
    extra = tuple(_abs_path(x, "a data_dirs entry") for x in more)
    if len(set(extra) | {data}) != len(extra) + 1:
        raise ConfigError("data_dirs lists a folder twice or the one `data` already names")
    repo = _abs_path(d["repo"], "repo")
    more_repos = d.get("repos", [])
    if not isinstance(more_repos, list) or len(more_repos) > MAX_ROOTS:
        raise ConfigError(f"repos must be a list of at most {MAX_ROOTS} paths")
    extra_repos = tuple(_abs_path(x, "a repos entry") for x in more_repos)
    if len(set(extra_repos) | {repo}) != len(extra_repos) + 1:
        raise ConfigError("repos lists a checkout twice or the one `repo` already names")
    return Config([_abs_path(r, "a root") for r in roots], repo,
                  _abs_path(d["claude"], "claude"), data,
                  tuple((k, _abs_path(v, f"config dir {k}")) for k, v in sorted(dirs.items())), mode, extra, extra_repos,
                  d.get("claude_config_shared_until"))


def inside(real: str, base: str) -> bool:
    """`real` is `base` or below it (both already resolved)."""
    return real == base or real.startswith(base + os.sep)


def check_outside_data(cfg_: Config) -> None:
    """ConfigError when the Claude binary, the repo, a root or a config dir resolves (symlinks followed) to
    a data folder (`data` or one of `data_dirs`) or below it: the container writes there, so anything the host
    executes, appends to or reads as its own from there is the container's. A root that merely contains a data
    folder is fine (the data folder itself is refused as a cwd or doc dir at use)."""
    things = [("claude", cfg_.claude)] + [("repo", r) for r in repo_folders(cfg_)] + [("a root", r) for r in cfg_.roots] \
        + [(f"config dir {k}", v) for k, v in cfg_.config_dirs]
    for data_dir in data_folders(cfg_):
        data = os.path.realpath(data_dir)
        for what, path in things:
            if inside(os.path.realpath(path), data):
                raise ConfigError(f"{what} {path} is inside the data directory {data_dir} (container-writable)")
        # the claude-config command reads the owner's hooks and settings from <root>/.claude/: that must not be a place the
        # container writes, so a data folder may not be at or below any root's .claude either
        for r in cfg_.roots:
            if inside(data, os.path.join(os.path.realpath(r), ".claude")):
                raise ConfigError(f"the data directory {data_dir} is inside {r}/.claude (the kit reads the owner's hooks from there)")


def load_config(path: str) -> Config:
    """Read and check host.json: a regular file (no symlink), the host user's own, no group/other bits, and
    nothing it names inside the data directory (check_outside_data)."""
    try:
        st = os.lstat(path)
    except OSError as e:
        raise ConfigError(f"{path} unreadable: {e.strerror}")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ConfigError(f"{path} must be a regular file of this user with mode 0600")
    try:
        with open(path) as fh:
            c = parse_config(fh.read())
    except OSError as e:
        raise ConfigError(f"{path} unreadable: {e.strerror}")
    check_outside_data(c)
    return c


def config_text(cfg: Config) -> str:
    d: Dict[str, Any] = {"format": CONFIG_FORMAT, "roots": cfg.roots, "repo": cfg.repo, "claude": cfg.claude,
                         "data": cfg.data}
    if cfg.config_dirs:
        d["config_dirs"] = dict(cfg.config_dirs)
    if cfg.data_dirs:
        d["data_dirs"] = list(cfg.data_dirs)
    if cfg.repos:
        d["repos"] = list(cfg.repos)
    if cfg.config_mode != "separate":
        d["claude_config_mode"] = cfg.config_mode
        if cfg.shared_until is not None:            # it belongs to `shared`: gone with it
            d["claude_config_shared_until"] = cfg.shared_until
    return json.dumps(d, indent=2) + "\n"


def write_config(path: str, cfg: Config) -> None:
    """Only the install's `--write-config` calls this (D-338). Atomic: a temp file in the same directory
    (0600), then rename."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".host.json.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(config_text(cfg))
        os.chmod(tmp, 0o600)
        os.rename(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


_cfg: Optional[Config] = None


def cfg() -> Config:
    """host.json, read once per call (sshd starts one process per command); denies when it is missing or
    malformed: nothing is run without it."""
    global _cfg
    if _cfg is None:
        try:
            _cfg = load_config(HOST_JSON)
        except ConfigError as e:
            deny(f"host config: {e}; re-run the host kit install (docker/install_host_bridge.sh)")
    return _cfg


def under_roots(path: str) -> Optional[str]:
    """The resolved path (symlinks and `..` gone) when `path` is absolute, at or below one of the allowed
    roots (resolved too) and not in the container-writable data directory, else None. Part of every command
    that takes a path from the caller. Callers use the RETURNED path, not the one they were given: no
    component of it is one the container can swap for a symlink between this check and the use."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        return None
    real = os.path.realpath(path)
    if in_data(real):
        return None
    return real if root_of(real) is not None else None


def in_config_dir(real: str) -> bool:
    """The resolved path `real` is at or below a Claude config dir: ~/.claude or one host.json lists. No session starts there: the
    container writes files into them (claude-restore), and ka_resume.sh trusts the folder it starts in, so a `.claude/settings.json`
    or CLAUDE.md in one would be loaded."""
    return any(inside(real, os.path.realpath(d)) for d in [os.path.join(HOME, ".claude"), *(d for _, d in cfg().config_dirs)])


def root_of(real: str) -> Optional[str]:
    """The (resolved) allowed root that the resolved path `real` is at or below, else None."""
    for root in cfg().roots:
        if inside(real, os.path.realpath(root)):
            return os.path.realpath(root)
    return None


def log_path() -> str:
    """<share>/afclaude/host_exec.log, beside host.json: a directory only the host user can write (the
    container's data dir is where the log used to be, and it followed symlinks: H2)."""
    return LOG_OVERRIDE or os.path.join(os.path.dirname(HOST_JSON), "host_exec.log")


def printable(text: str) -> str:
    """`text` with every control character and everything outside ASCII escaped (\\x0a, \\xe4, \\u20ac): a
    line of the log is one line, whatever the caller put in its arguments."""
    return text.encode("ascii", "backslashreplace").decode().translate(
        {c: f"\\x{c:02x}" for c in list(range(32)) + [127]})


def log(msg: str) -> None:
    """One escaped line, O_NOFOLLOW (a symlink at the log path is refused, not followed), mode 0600. A
    failure to log goes to stderr (the caller sees it in the ssh output); it never stops the command."""
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')} {printable(msg)[:LOG_LINE_MAX]}\n"
    try:
        fd = os.open(log_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(line)
    except OSError as e:
        print(f"host_exec: log not written ({e.strerror}): {line.strip()[:200]}", file=sys.stderr)


def deny(why: str) -> NoReturn:
    log(f"DENY {why}: {os.environ.get('SSH_ORIGINAL_COMMAND', '')[:300]!r}")
    print(f"host_exec: denied ({why})", file=sys.stderr)
    sys.exit(126)


def emit(text: str) -> None:
    """Write output this file produced itself; over OUT_MAX it is an error, never a cut-off result."""
    if len(text.encode("utf-8", "replace")) > OUT_MAX:
        deny(f"output over {OUT_MAX} bytes")
    sys.stdout.write(text)


def kit_version_json() -> str:
    return json.dumps({"kit_version": HOST_KIT_VERSION, "whitelist_hash": whitelist_hash(),
                       "commands": sorted(COMMANDS), "config_format": CONFIG_FORMAT,
                       "files": kit_file_hashes(), "renew": renew_state(), "platform": platform_info()}) + "\n"


# ------------------------------------------------------------------ kit-renew

def platform_info() -> Dict[str, Any]:
    u = os.uname()
    return {"system": u.sysname, "wsl": "microsoft" in u.release.lower()}


def renew_module() -> Any:
    """kit_renew.py of this kit (never the checkout's working folder); no bytecode is written into the version folder."""
    spec = importlib.util.spec_from_file_location("kit_renew", kit_file("kit_renew.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    before, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


def renew_state() -> Dict[str, str]:
    """How the last renewal or way back stands (kit_renew.status). What can't be read is told as `unknown` with the reason:
    kit-version itself must keep answering, every host call asks it."""
    try:
        kr = renew_module()
        state = kr.status(kr.Install(os.path.dirname(HOST_JSON)))
        out = {k: str(v)[:500] for k, v in state.items() if k in ("state", "action", "version", "from", "at", "reason")}
    except Exception as e:
        return {"state": "unknown", "reason": f"{type(e).__name__}: {e}"[:500]}
    return out if out.get("state") else {"state": "idle"}


def refused_since(state: Dict[str, str]) -> Optional[str]:
    """Why a failed (or cut off) last run still holds the next kit-renew back, or None."""
    if state.get("state") not in ("failed", "running"):       # `running` with the lock in our hand: cut off
        return None
    at = datetime.datetime.strptime(state["at"], SHARED_FMT).replace(tzinfo=datetime.timezone.utc)
    if abs((datetime.datetime.now(datetime.timezone.utc) - at).total_seconds()) >= RENEW_BACKOFF:
        return None
    return (f"the last run failed less than {RENEW_BACKOFF // 60} minutes ago (started or ended {state['at']}: "
            f"{state.get('reason', 'stopped halfway')[:300]}); try again later")


def kit_renew_start(version: str, fingerprint: str) -> int:
    """Take the renewal's lock, write `running` and hand both to this kit's kit_renew.py, a process of its own session with
    no pipe to the caller: the bridge call may break off, the renewal goes on. Its words go into renew.log beside host.json.

    Everything a call can be refused for is asked without the lock: a caller that repeats refused calls never keeps the
    installer's own `--renew` or `--back` out. What a renewal that ends meanwhile changes is asked again under it."""
    kr = renew_module()
    install = kr.Install(os.path.dirname(HOST_JSON))

    def newer_than_installed() -> str:
        try:
            installed = str(install.current())
        except kr.Refused as e:
            deny(f"kit-renew: {e}")
        if int(version) <= int(installed):
            deny(f"kit-renew: kit {version} is not newer than the installed kit {installed}")
        return installed

    def take_lock() -> int:
        try:
            return int(install.take_lock())
        except (kr.Refused, OSError) as e:
            deny(f"kit-renew: {e}")

    def held_back() -> None:
        try:
            why = refused_since(install.read_state())
        except (OSError, ValueError, KeyError, TypeError) as e:
            why = f"{install.state} can't be read ({type(e).__name__}: {e})"
        if why:
            deny(f"kit-renew: {why}")

    newer_than_installed()
    try:
        running = install.read_state().get("state") == "running"
    except (OSError, ValueError, KeyError, TypeError):
        running = False                  # held_back() says that it can't be read
    if running:
        os.close(take_lock())            # "is running", or it was cut off
    held_back()
    # what the commit holds, asked before anything is written: a request it can't fulfil leaves no trace in the state, so it
    # neither holds the next one back nor hides what a deploy's --undo needs. The renewal reads and compares it again.
    try:
        kit = kr.Kit(install.conf()["repo"])
        if (kit.version, kr.fingerprint(kit.files)) != (version, fingerprint):
            deny(f"kit-renew: the checkout holds kit {kit.version}, not the kit {version} with this fingerprint: pull and build first")
    except kr.Refused as e:
        deny(f"kit-renew: {e}")
    lock = take_lock()
    installed = newer_than_installed()
    held_back()
    about = {"action": "renew", "from": installed, "version": version}
    try:
        install.write_state(state="running", **about)
    except OSError as e:
        deny(f"kit-renew: {install.state} can't be written: {e}")
    env = dict(ENV, XDG_DATA_HOME=os.path.dirname(install.base), **{kr.LOCK_FD_ENV: str(lock)})
    # the version folder, not the `current` link: the link moves while this program runs
    program = os.path.realpath(kit_file("kit_renew.py"))
    try:
        out = os.open(os.path.join(install.base, "renew.log"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            subprocess.Popen([sys.executable, "-I", "-B", program, "--renew", version, fingerprint], env=env, cwd=safe_cwd(),
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out, pass_fds=(lock,), start_new_session=True)
        finally:
            os.close(out)
    except OSError as e:
        try:
            install.write_state(state="failed", reason=f"could not be started: {e}", **about)
        except OSError as second:
            deny(f"kit-renew: could not be started: {e}; and {install.state} can't be written: {second}")
        deny(f"kit-renew: could not be started: {e}")
    os.close(lock)                       # the renewal holds it through its own descriptor
    log(f"OK kit-renew {version} {fingerprint}")
    emit(json.dumps({"started": True, "version": version}) + "\n")
    return 0


def _owned_dir(path: str, may_be_new: bool = False) -> str:
    """`path` resolved, for the install's `--write-config`: an existing directory of this user, not the home,
    an ancestor of it or inside a dot-directory of it (~/.ssh, ~/.claude, ...). `may_be_new` (the install's dry run of
    --edit-config, before it makes the folder): a missing path is accepted when its nearest existing folder above is a directory of this user."""
    real = os.path.realpath(_abs_path(path, "a root"))
    try:
        st = os.stat(real)
    except FileNotFoundError:
        if not may_be_new:
            raise ConfigError(f"{path}: No such file or directory")
        above = os.path.dirname(real)
        while not os.path.lexists(above) and above != os.sep:
            above = os.path.dirname(above)
        try:
            st = os.stat(above)
        except OSError as e:
            raise ConfigError(f"{path}: the folder above it ({above}): {e.strerror}")
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}")
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ConfigError(f"{path} is not a directory of this user")
    home = os.path.realpath(HOME)
    if real == home or home.startswith(real + os.sep):
        raise ConfigError(f"{path} is the home directory or contains it")
    if real.startswith(home + os.sep) and real[len(home) + 1:].startswith("."):
        raise ConfigError(f"{path} is inside a dot-directory of the home")
    return real


def safe_cwd() -> str:
    """SAFE_CWD, made (0700) when missing and checked on every use: a real directory of this user that
    nobody else can write. The headless claude calls run here (H3)."""
    try:
        os.makedirs(SAFE_CWD, mode=0o700, exist_ok=True)
        st = os.lstat(SAFE_CWD)
    except OSError as e:
        deny(f"the kit's working directory {SAFE_CWD}: {e.strerror}")
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        deny(f"the kit's working directory {SAFE_CWD} must be a directory of this user with mode 0700")
    return SAFE_CWD


# ------------------------------------------------------------------ the whitelist

def is_claude_cmd(cmd: str) -> bool:
    return os.path.basename(cmd) in ("claude", "2.1.283") or "/claude/versions/" in cmd or cmd.endswith("/claude")


def is_claude_pid(pid: object) -> bool:
    try:
        cmd = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")[0].decode()
    except (OSError, UnicodeDecodeError):
        return False
    return is_claude_cmd(cmd)


def proc_snapshot() -> Dict[str, List[Any]]:
    """{pid: [ppid, starttime, argv or None]}: what preflight needs from /proc (parent
    chains, start times vs ~/.claude/sessions/*.json, rc-server/--sdk-url argv).
    ppid and start time are shown for every pid (as `ps` does to any user); argv only
    for claude processes and keepalive.py watchers."""
    out: Dict[str, List[Any]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as fh:
                fields = fh.read().rsplit(")", 1)[1].split()
            with open(f"/proc/{d}/cmdline", "rb") as fh:
                argv = [a.decode(errors="replace") for a in fh.read().split(b"\0") if a]
            ppid, start = int(fields[1]), fields[19]
        except (OSError, IndexError, ValueError):
            continue
        show = bool(argv) and (is_claude_cmd(argv[0]) or any(os.path.basename(a) == "keepalive.py" for a in argv[:3]))
        out[d] = [ppid, start, argv if show else None]
    return out


def haiku_shape_ok(args: List[str]) -> bool:
    """The one-shot Haiku call (poke, notify, usage sample), prompt on stdin: only HAIKU_FLAGS, and always with
    `--permission-mode dontAsk`, `--strict-mcp-config` and exactly one tool restriction (`--tools=` for none,
    or PushNotification only, which must also be the only allowed tool): leaving any out would give the
    container-written prompt every built-in tool (review k2 N4)."""
    if args[:3] != ["-p", "--model", "haiku"] or not set(args) <= HAIKU_FLAGS or "--strict-mcp-config" not in args:
        return False
    if "--permission-mode" not in args or args[args.index("--permission-mode") + 1:][:1] != ["dontAsk"]:
        return False
    if "--tools=" in args:
        return "--tools=PushNotification" not in args and "--allowedTools=PushNotification" not in args
    return "--tools=PushNotification" in args and "--allowedTools=PushNotification" in args


def probe_shape_ok(args: List[str]) -> bool:
    """The model probe (D-408): one tool-less call to a full model id, prompt on stdin. Exactly PROBE_ARGS, not a set of
    allowed flags: any class but haiku costs real usage, so the container gets this one shape and no variant."""
    return args[:2] == ["-p", "--model"] and len(args) > 2 and bool(MODEL_ID.match(args[2])) and args[3:] == PROBE_ARGS


def check_ka_resume(args: List[str]) -> List[str]:
    """Deny a shape that is not ka_resume.sh's; -> the args with --cwd resolved (the path that was checked
    is the one used) or, when the caller gave none, the first root (the script's own default before
    host.json)."""
    allowed = {"--session", "--tmux", "--message", "--cwd", "--name", "--model", "--effort", "--config-dir",
               "--opus-model", "--sonnet-model"}
    i = 0
    seen: Dict[str, str] = {}
    out: List[str] = []
    while i < len(args):
        a = args[i]
        if a in ("--new", "--no-remote-control", "--no-tools", "--push-only"):   # flags without a value (--no-remote-control: D-269; --no-tools: X6)
            out.append(a)
            i += 1
            continue
        if a not in allowed or i + 1 >= len(args):
            deny(f"ka_resume arg {a!r}")
        seen[a] = args[i + 1]
        if a != "--cwd":
            out += [a, args[i + 1]]
        i += 2
    if "--push-only" in out and "--new" not in out:
        deny("ka_resume --push-only without --new")
    if not UUID.match(seen.get("--session", "")) or not seen.get("--message"):
        deny("ka_resume needs --session <uuid> --message")
    if not TMUX.match(seen.get("--tmux", "")):
        deny("ka_resume needs --tmux <name>")
    cwd = under_roots(seen["--cwd"]) if "--cwd" in seen else cfg().roots[0]
    if cwd is None:
        deny("ka_resume cwd outside the allowed roots")
    if in_config_dir(os.path.realpath(cwd)):
        deny("ka_resume cwd is in a Claude config dir")
    if seen.get("--effort", "high") not in ("low", "medium", "high", "xhigh", "max"):
        deny("effort")
    if not MODEL.match(seen.get("--model", "")):      # required: a default here would name an old version one day (D-408)
        deny("model")
    for family in ("opus", "sonnet"):
        got = MODEL_ID.match(seen.get(f"--{family}-model", f"claude-{family}-0"))      # not given: the CLI's own alias
        if not got or got[1] != family:
            deny(f"ka_resume --{family}-model is no full {family} model id")
    if "--name" in seen and not NAME.match(seen["--name"]):
        deny("name")
    # CLAUDE_CONFIG_DIR of the launched session (phase 5d X1): only a dir the owner's install listed in host.json (a
    # path outside it would load another dir's settings and hooks); the default dir is no --config-dir at all
    if "--config-dir" in seen and seen["--config-dir"] not in [d for _, d in cfg().config_dirs]:
        deny("ka_resume config dir not in host.json")
    if "--config-dir" in seen and os.path.realpath(seen["--config-dir"]) == os.path.realpath(os.path.join(HOME, ".claude")):
        deny("ka_resume config dir is the default dir (pass no --config-dir)")
    return out + ["--cwd", cwd]


def proc_start(pid: object) -> Optional[str]:
    """/proc/<pid>/stat starttime (what the registry's procStart holds), or None: no such process."""
    try:
        with open(f"/proc/{int(str(pid))}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[19]
    except (OSError, ValueError, IndexError):
        return None


def check_rc_thread(name: str) -> None:
    """Deny unless `name` is the registry name of exactly one live ~/.claude/sessions entry (its pid
    alive, procStart matching) that is an sdk-cli thread child and idle. The container picks the
    name, so the host checks it itself: the sender may only ever message such a thread."""
    live: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(SESSIONS, "*.json"))):
        try:
            with open(path) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue                       # being rewritten: not an entry of ours to judge
        if not isinstance(d, dict) or d.get("name") != name:
            continue
        try:
            pid = int(d.get("pid") or os.path.basename(path)[:-5])
        except ValueError:
            continue
        start = proc_start(pid)
        if start is not None and (d.get("procStart") is None or str(d["procStart"]) == start):
            live.append(d)
    if len(live) != 1:
        deny(f"rc-send: {len(live)} live sessions named {name}")
    if live[0].get("entrypoint") != "sdk-cli" or live[0].get("status") != "idle":
        deny(f"rc-send: {name} is {live[0].get('entrypoint')}/{live[0].get('status')}, not an idle sdk-cli thread")


def rc_send_cmd(args: List[str], data: bytes) -> Tuple[List[str], bytes]:
    """rc-send <name> with the message text `data` (stdin bytes) -> (cmd, stdin bytes), or deny
    (also when <name> is no idle live thread: check_rc_thread)."""
    if len(args) != 1 or not RC_NAME.match(args[0]):
        deny("rc-send needs one thread name")
    if not data or len(data) > RC_TEXT_MAX or b"\0" in data:
        deny("rc-send text empty, too long or binary")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        deny("rc-send text not UTF-8")
    check_rc_thread(args[0])
    log(f"OK rc-send {args[0]} ({len(data)} bytes)")
    return [cfg().claude, RC_SEND_FLAGS[0]] + SETTINGS_ARGS + RC_SEND_FLAGS[1:], RC_SEND_PROMPT.format(name=args[0], text=text).encode()


# ------------------------------------------------------------------ reads for the container (§3.4)

def config_dir(ident: str) -> str:
    """The Claude config dir behind an id: `default` is ~/.claude, any other id must be a key of host.json's
    config_dirs. Anything else is a denial (the caller never names a path)."""
    if not CONFIG_ID.match(ident):
        deny("config dir id")
    if ident == "default":
        return os.path.join(HOME, ".claude")
    for k, v in cfg().config_dirs:
        if k == ident:
            return v
    deny(f"config dir id {ident!r} not in host.json")


def project_entry(e: Any) -> Dict[str, Any]:
    """The projection of one transcript entry: the fields the readers use (type, timestamp, uuid, the
    flags, the model, the first TX_TEXT chars of its text), never the raw entry (tool results are large)."""
    if not isinstance(e, dict):
        return {"type": None}
    out: Dict[str, Any] = {k: e[k] for k in ("type", "timestamp", "uuid", "subtype", "operation", "sessionId",
                                              "isSidechain", "isMeta", "isCompactSummary", "isApiErrorMessage")
                           if k in e}
    msg = e.get("message")
    content = msg.get("content") if isinstance(msg, dict) else e.get("content")
    if isinstance(msg, dict) and "model" in msg:
        out["model"] = msg["model"]
    if isinstance(content, str):
        out["text"] = content[:TX_TEXT]
    elif isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        out["text"] = "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")[:TX_TEXT]
        out["tool_result"] = any(b.get("type") == "tool_result" for b in blocks)
    return out


def parse_lines(lines: List[bytes]) -> Tuple[List[Dict[str, Any]], int]:
    """(projected entries, number of lines that were not JSON: a half-written last line)."""
    out: List[Dict[str, Any]] = []
    bad = 0
    for ln in lines:
        if not ln.strip():
            continue
        try:
            out.append(project_entry(json.loads(ln)))
        except ValueError:
            bad += 1
    return out, bad


def read_head(path: str, n: int) -> Tuple[List[Dict[str, Any]], int]:
    if n <= 0:
        return [], 0
    lines: List[bytes] = []
    with open(path, "rb") as fh:
        for ln in fh:
            lines.append(ln)
            if len(lines) >= n:
                break
    return parse_lines(lines)


def read_tail(path: str, n: int, size: int) -> Tuple[List[Dict[str, Any]], int, bool]:
    """The last `n` entries, reading back from the end in blocks; (entries, bad lines, complete). Not
    complete when TX_TAIL_READ bytes did not hold n whole lines."""
    if n <= 0 or size == 0:
        return [], 0, True
    block, data, pos = 256 * 1024, b"", size
    with open(path, "rb") as fh:
        while pos > 0 and data.count(b"\n") <= n and size - pos < TX_TAIL_READ:
            step = min(block, pos)
            pos -= step
            fh.seek(pos)
            data = fh.read(step) + data
    lines = data.split(b"\n")
    if pos > 0:
        lines = lines[1:]               # the first line is cut off
    complete = pos == 0 or len([x for x in lines if x.strip()]) >= n
    entries, bad = parse_lines([x for x in lines if x.strip()][-n:])
    return entries, bad, complete


def transcripts_json(args: List[str]) -> str:
    """transcripts <config-dir-id> --changed-since <epoch> [--head N] [--tail N] -> JSON, or deny."""
    if len(args) < 3 or args[1] != "--changed-since":
        deny("transcripts needs <config-dir-id> --changed-since <epoch>")
    base = os.path.join(config_dir(args[0]), "projects")
    try:
        since = float(args[2])
    except ValueError:
        deny("transcripts: --changed-since is not a number")
    if not 0 <= since < 4e9:
        deny("transcripts: --changed-since out of range")
    opts = {"--head": 1, "--tail": 5}
    rest = args[3:]
    while rest:
        if len(rest) < 2 or rest[0] not in opts or not UINT.match(rest[1]) or int(rest[1]) > TX_MAX_ENTRIES:
            deny(f"transcripts: bad option {rest[0]!r}")
        opts[rest[0]] = int(rest[1])
        rest = rest[2:]
    files: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []                    # what could not be read: reported, never skipped
    truncated = False

    def walk_error(e: OSError) -> None:
        errors.append({"path": os.path.relpath(str(e.filename), base) if e.filename else "", "error": e.strerror or str(e)})

    for dirpath, _dirs, names in os.walk(base, onerror=walk_error):    # no symlinked directories are followed
        for name in sorted(names):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(dirpath, name)
            if not TX_PATH.match(os.path.relpath(path, base)):
                continue                                  # a name transcript-read cannot serve is not listed
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                continue                                  # removed while walking: gone, nothing to report
            except OSError as e:
                errors.append({"path": os.path.relpath(path, base), "error": e.strerror or str(e)})
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_mtime < since:
                continue
            if len(files) >= TX_MAX_FILES:
                truncated = True
                continue
            try:
                head, bad_h = read_head(path, opts["--head"])
                tail, bad_t, complete = read_tail(path, opts["--tail"], st.st_size)
            except FileNotFoundError:
                continue
            except OSError as e:
                errors.append({"path": os.path.relpath(path, base), "error": e.strerror or str(e)})
                continue
            truncated = truncated or not complete
            files.append({"path": os.path.relpath(path, base), "size": st.st_size, "mtime": st.st_mtime,
                          "head": head, "tail": tail, "bad_lines": bad_h + bad_t, "tail_complete": complete})
    files.sort(key=lambda f: f["path"])
    return json.dumps({"config_dir": args[0], "truncated": truncated, "errors": errors, "files": files}) + "\n"


def read_below_projects(cmd: str, config_id: str, rel: str, offset: int, length: int) -> Tuple[os.stat_result, bytes]:
    """The bytes [offset, offset + length) of the regular file `rel` below <config dir>/projects, and its stat. Every
    directory of `rel` and the file itself are opened with O_NOFOLLOW from the projects dir down (a link in the
    way is a denial), the file must be regular with one link (a FIFO or device cannot block it: the open does not
    wait); an offset beyond the end answers no data. A failure is a denial naming `cmd`."""
    parts = rel.split("/")
    fds: List[int] = []
    try:
        cur = os.open(os.path.join(config_dir(config_id), "projects"), os.O_RDONLY | os.O_DIRECTORY)
        fds.append(cur)
        for part in parts[:-1]:
            cur = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
            fds.append(cur)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cur)
        fds.append(fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            deny(f"{cmd}: not a plain regular file")
        os.lseek(fd, offset, os.SEEK_SET)
        data = os.read(fd, length)
    except OSError as e:
        deny(f"{cmd}: {e.strerror}")
    finally:
        for f in fds:
            os.close(f)
    return st, data


def transcript_read_json(args: List[str]) -> str:
    """transcript-read <config-dir-id> <path> <offset> <length> -> JSON, or deny (read_below_projects). A missing
    file is the denial `transcript-read: No such file or directory` (rc 126), which txsource.py reads as "gone"."""
    if len(args) != 4 or not UINT.match(args[2]) or not UINT.match(args[3]):
        deny("transcript-read needs <config-dir-id> <path> <offset> <length>")
    rel, offset, length = args[1], int(args[2]), int(args[3])
    parts = rel.split("/")
    if not TX_PATH.match(rel) or any(p in (".", "..") for p in parts) or offset >= 1 << 50 or not 1 <= length <= TX_READ_MAX:
        deny("transcript-read: path, offset or length out of range")
    st, data = read_below_projects("transcript-read", args[0], rel, offset, length)
    return json.dumps({"path": rel, "size": st.st_size, "mtime": st.st_mtime, "offset": offset,
                       "data": base64.b64encode(data).decode("ascii")}) + "\n"


def subagent_meta_json(args: List[str]) -> str:
    """subagent-meta <config-dir-id> <path> -> JSON {path, size, mtime, meta}, or deny: <path> is
    <project>/<session>/subagents/agent-<id>.meta.json below <config dir>/projects (the same walk as
    transcript-read). The file must be at most META_MAX bytes and hold one JSON object: anything else is a denial
    (never a partial or empty answer). A missing file is `subagent-meta: No such file or directory` (rc 126)."""
    if len(args) != 2:
        deny("subagent-meta needs <config-dir-id> <path>")
    rel = args[1]
    if not META_PATH.match(rel) or any(p in (".", "..") for p in rel.split("/")):
        deny("subagent-meta: path out of range")
    st, data = read_below_projects("subagent-meta", args[0], rel, 0, META_MAX + 1)
    if len(data) > META_MAX:
        deny(f"subagent-meta: file over {META_MAX} bytes")
    try:
        meta = json.loads(data.decode("utf-8"))
        if not isinstance(meta, dict):
            deny("subagent-meta: not a JSON object")
        # a ~1000-level nest parses but re-encoding it overflows the stack: a denial, not a traceback
        return json.dumps({"path": rel, "size": st.st_size, "mtime": st.st_mtime, "meta": meta}) + "\n"
    except RecursionError:
        deny("subagent-meta: not JSON (nested too deep)")
    except ValueError:
        deny("subagent-meta: not JSON")


def sessions_json(args: List[str]) -> str:
    """sessions <config-dir-id> -> JSON of <config dir>/sessions/*.json, or deny."""
    if len(args) != 1:
        deny("sessions needs <config-dir-id>")
    base = os.path.join(config_dir(args[0]), "sessions")
    out: List[Dict[str, Any]] = []
    truncated = False
    for path in sorted(glob.glob(os.path.join(base, "*.json"))):
        if len(out) >= SESSIONS_MAX:
            truncated = True
            break
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
                out.append({"file": os.path.basename(path), "error": "not a small regular file"})
                continue
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:      # being rewritten: reported, the caller decides
            out.append({"file": os.path.basename(path), "error": f"unreadable: {e}"})
            continue
        out.append({"file": os.path.basename(path), "mtime": st.st_mtime, "data": data})
    return json.dumps({"config_dir": args[0], "truncated": truncated, "files": out}) + "\n"


def doc_files_json(args: List[str]) -> str:
    """doc-files read <dir> <name>... -> JSON {name: text or null}: `dir` at or under an allowed root or the
    repo (never the data directory or below), names from DOC_NAMES, regular files only (no symlink), at
    most DOC_MAX bytes, UTF-8. The directory is resolved once and the resolved path is used."""
    if len(args) < 3 or args[0] != "read" or len(set(args[2:])) != len(args[2:]) or not set(args[2:]) <= set(DOC_NAMES):
        deny("doc-files read <dir> <name>... (names: " + ", ".join(DOC_NAMES) + ")")
    real = under_roots(args[1])
    if real is None and args[1].startswith("/") and "\0" not in args[1] and \
            os.path.realpath(args[1]) == os.path.realpath(repo_path()):
        real = os.path.realpath(args[1])      # the repo is outside the data dir (check_outside_data)
    if real is None:
        deny("doc-files: directory outside the allowed roots (or in the data directory)")
    if not os.path.isdir(real):
        deny("doc-files: not a directory")
    out: Dict[str, Optional[str]] = {}
    for name in args[2:]:
        try:
            fd = os.open(os.path.join(real, name), os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            out[name] = None
            continue
        except OSError as e:
            deny(f"doc-files: {name}: {e.strerror}")
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            deny(f"doc-files: {name} is not a regular file")
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(DOC_MAX + 1)
        if len(data) > DOC_MAX:
            deny(f"doc-files: {name} over {DOC_MAX} bytes")
        try:
            out[name] = data.decode("utf-8")
        except UnicodeDecodeError:
            deny(f"doc-files: {name} is not UTF-8")
    return json.dumps(out) + "\n"


def df_json() -> str:
    """Free space under the Claude dir and the repo (host.json's), the two the host check watches."""
    out: Dict[str, Any] = {}
    for key, path in (("claude_dir", os.path.join(HOME, ".claude")), ("repo", repo_path())):
        try:
            v = os.statvfs(path)
        except OSError as e:
            deny(f"df: {key}: {e.strerror}")
        out[key] = {"path": path, "total_bytes": v.f_blocks * v.f_frsize, "free_bytes": v.f_bavail * v.f_frsize}
    return json.dumps(out) + "\n"


def tmux_check() -> int:
    """Create the tmux session afc-check, see it, kill it: what the host check needs to know. A leftover
    session of that name (an interrupted earlier check) is killed first. Output: one line, `ok`."""
    name = CHECK_SESSION
    here = safe_cwd()

    def tmux(*a: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["tmux", *a], env=ENV, cwd=here, capture_output=True, text=True, timeout=CHECK_TIMEOUT)

    if tmux("has-session", "-t", "=" + name).returncode == 0:
        log("tmux-check: killing a leftover afc-check")
        tmux("kill-session", "-t", "=" + name)
    made = tmux("new-session", "-d", "-s", name, "sleep 30")
    seen = made.returncode == 0 and tmux("has-session", "-t", "=" + name).returncode == 0
    gone = tmux("kill-session", "-t", "=" + name).returncode == 0 if made.returncode == 0 else False
    if not (seen and gone):
        log(f"tmux-check FAILED: new-session rc={made.returncode} {made.stderr.strip()[:200]!r} seen={seen} killed={gone}")
        print(f"host_exec: tmux-check failed (created {made.returncode == 0}, seen {seen}, killed {gone}): "
              f"{made.stderr.strip()[:200]}", file=sys.stderr)
        return 1
    log("OK tmux-check")
    sys.stdout.write("ok\n")
    return 0


# ------------------------------------------------------------------ tmux-refuse (D-424, kit version 15)

REFUSE_QUIET = 600           # seconds without a key from an attached terminal: below it the owner is using the session


def refusable_dialog(text: str) -> Optional[str]:
    """What a pane capture (plain text) shows, as far as Escape is a plain "no" to it: "permission" (Claude Code's
    permission prompt), "server" (the question about a new tool server at a session's start), else None. The dialog's
    footer must be the pane's last line: with the input box there the chat may quote anything. Kept identical in
    permission_prompt.py (this file runs alone; test_permission_prompt.py compares them)."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()][-40:]
    if not lines or not re.search(r"\besc to (cancel|reject)\b", lines[-1], re.I):
        return None
    yes = [i for i, ln in enumerate(lines) if re.match(r"(❯ *)?1\. Yes\b", ln)]
    if yes and any(re.match(r"(❯ *)?[2-5]\. No\b", ln) for ln in lines[yes[-1]:]) \
            and any(re.search(r"\bDo you want to\b", ln) for ln in lines[max(0, yes[-1] - 3):yes[-1]]):
        return "permission"
    if re.search(r"\benter to confirm\b", lines[-1], re.I) and any(re.search(r"\bNew MCP servers? found\b", ln) for ln in lines):
        return "server"
    return None


def tmux_refuse(name: str) -> int:
    """Say no to the prompt session `name` stands still on: look at the terminal's use and the pane, and only then, at
    once, one Escape. Never another key, and none into anything else the pane may show. A pane left in scroll mode leaves
    that first: the key would only end the scrolling, and with nobody attached tmux 2.7 crashes on it, with every session."""
    here = safe_cwd()

    def tmux(*a: str) -> str:
        r = subprocess.run(["tmux", *a], env=ENV, cwd=here, capture_output=True, text=True, timeout=CHECK_TIMEOUT)
        if r.returncode != 0:
            raise RuntimeError(f"tmux {a[0]} rc={r.returncode}: {r.stderr.strip()[:200]}")
        return r.stdout

    try:
        keys = [int(x) for x in tmux("list-clients", "-t", "=" + name, "-F", "#{client_activity}").split() if x.isdigit()]
        scrolled = tmux("display-message", "-p", "-t", "=" + name + ":", "#{pane_in_mode}").strip() not in ("", "0")
        kind = refusable_dialog(tmux("capture-pane", "-p", "-t", "=" + name + ":"))
        why = "no prompt" if kind is None else "in use" if keys and time.time() - max(keys) < REFUSE_QUIET else ""
        if not why:
            if scrolled:
                tmux("send-keys", "-t", "=" + name + ":", "-X", "cancel")
            tmux("send-keys", "-t", "=" + name + ":", "Escape")
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        log(f"tmux-refuse {name} FAILED: {e}")
        print(f"host_exec: tmux-refuse failed: {e}", file=sys.stderr)
        return 1
    log(f"OK tmux-refuse {name}: {why or 'refused a ' + str(kind) + ' prompt'}")
    print(json.dumps({"refused": None if why else kind, "why": why}))
    return 0


# ------------------------------------------------------------------ claude-config apply (phase 5d X2, kit version 9)

CONFIG_STDIN_MAX = 4 * 1024 * 1024                          # bytes of one apply spec
CONFIG_FILE_MAX = 512 * 1024                                # bytes of one file in it
CONFIG_FILES = ("settings.json", "CLAUDE.md")               # the whole-file writes of the config dir itself (besides hooks/)
CONFIG_HOOKS = "hooks"
HOOK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(sh|py)\Z")
ROOT_FILE = "CLAUDE.md"                                     # the only file written into a root
ROOT_MARKER = "<!-- afclaude:claude_home -->"               # first line of every CLAUDE.md the apply writes: a file without it is not ours
CLAUDE_JSON_KEYS = ("hasCompletedOnboarding", "theme", "mcpServers", "projects")   # the key-level merges of .claude.json
SETTINGS_KEYS = ("hooks", "permissions", "cleanupPeriodDays", "autoContinueAtUsageLimit",   # the last one: only false (D-407)
                 "disableClaudeAiConnectors", "syncClaudeAiSkills", "syncClaudeAiPlugins", "enableArtifact", "skillOverrides")
# kit 17 (D-703): what Claude Code loads and AFClaude's sessions never use. Only the value that takes something away is accepted,
# and a deny rule is a bare tool name or Agent(name): neither can allow or run anything.
SETTINGS_OFF = {"disableClaudeAiConnectors": True, "syncClaudeAiSkills": False, "syncClaudeAiPlugins": False,
                "enableArtifact": False}
SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")
DENY_RULE = re.compile(r"^([A-Za-z][A-Za-z0-9_]{0,63}|Agent\([A-Za-z][A-Za-z0-9_-]{0,63}\))\Z")
SETTINGS_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure")
# a hook command is tied to its event: the host wrapper's `afclaude hook ...` only under SessionStart (session-rules) and
# UserPromptSubmit (delegation-reminder), and a script of the config dir's own hooks/ (the owner's guard hooks, copied in by
# the kit) only under PreToolUse with a matcher the owner's own settings give it, named by the session's CLAUDE_CONFIG_DIR:
# nothing else runs from this settings.json. (A wrapper hook runs container code: under PreToolUse it could answer "allow".)
# The two memory hooks (kit 16) are the one exception to the wrapper shape: exactly this line, which does nothing outside an
# AFClaude session and nothing with a kit that lacks session_limit.sh; the wrapper answers them itself, on the host.
MEMORY_COMMAND = ('[ "${CLAUDE_GUARD_DISABLE-}" = 1 ] && k=$(command -v afclaude) && [ -f "$(dirname "$(readlink -f "$k")")'
                  '/session_limit.sh" ] || exit 0; exec "$k" hook %s')
_REPORT = re.compile("^%s\\Z" % re.escape(MEMORY_COMMAND % "memory-report"))
EVENT_COMMANDS = {"SessionStart": re.compile(r"^(afclaude hook session-rules (manager|afclaude)|%s)\Z"
                                             % re.escape(MEMORY_COMMAND % "session-limit")),
                  "UserPromptSubmit": re.compile(r"^afclaude hook delegation-reminder\Z"),
                  "PostToolUse": _REPORT, "PostToolUseFailure": _REPORT}
MATCHER = re.compile(r"^[A-Za-z0-9|_.*()-]{1,100}\Z")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}\Z")
OWNER_HOOKS_PARTS = (".claude", "hooks")
HOOK_SCRIPT_CMD = re.compile(r'^(bash|sh|python3) "\$CLAUDE_CONFIG_DIR/hooks/([A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(sh|py))"\Z')
ALLOW_RULE = re.compile(r"^(mcp__afclaude|Bash\(afclaude (tasks|usage-report|keepalive --decide|keepalive --run-stopped):\*\)"
                        r"|Bash\(claude agents:\*\))\Z")
MCP_AFCLAUDE = {"type": "stdio", "command": "afclaude", "args": ["mcp", "stdio"], "env": {}}   # `claude mcp add --scope user afclaude -- afclaude mcp stdio`
THEME = re.compile(r"^[a-z][a-z-]{0,31}\Z")


def config_apply_target(ident: str, who: str = "claude-config apply") -> str:
    """The resolved dir of the config id `apply` writes: a host.json config_dirs entry (never `default`: the owner's
    own ~/.claude is not edited), not the default dir by another name, not inside the data directory, at or below an
    allowed root. The dir itself may be missing (apply makes it)."""
    if ident == "default":
        deny(f"{who}: the default config dir is never written")
    real = os.path.realpath(config_dir(ident))
    if real in (os.path.realpath(os.path.join(HOME, ".claude")), os.path.realpath(HOME)):
        deny(f"{who}: the default config dir is never written")
    if in_data(real):
        deny(f"{who}: inside the data directory")
    if root_of(real) is None:
        deny(f"{who}: the config dir is not at or below an allowed root")
    if ".claude" in real.split(os.sep):
        deny(f"{who}: a path with a .claude component is a project's (or the root's) own settings dir, not AFClaude's config dir")
    if os.path.dirname(real) not in [os.path.realpath(r) for r in cfg().roots]:
        deny(f"{who}: the config dir must be directly inside a root (<root>/.claude-afclaude)")
    return real


def _read_owner(root_real: str, parts: Tuple[str, ...]) -> Optional[bytes]:
    """A file below a root, read without following a link anywhere in the walk; None when it is not there."""
    fd = _open_dir(root_real, False, False)
    try:
        for part in parts[:-1]:
            try:
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return None
            except OSError as e:
                deny(f"claude-config apply: {part}: {e.strerror}")
            os.close(fd)
            fd = nfd
        return _read_in(fd, parts[-1])
    finally:
        os.close(fd)


def owner_hooks(idx: int) -> Dict[str, Tuple[str, Set[Optional[str]]]]:
    """{script name: (interpreter, matchers)} of the PreToolUse command hooks of root `idx`'s own .claude/settings.json that
    name a script directly in <root>/.claude/hooks/ (`[bash|sh|python3] <absolute path>`): where the owner's guard hooks are
    named. The kit copies only these, and settings.json may run them only under one of these matchers."""
    root_real = os.path.realpath(cfg().roots[idx])
    if in_data(root_real):
        deny("claude-config apply: the hooks root is inside the data directory")
    raw = _read_owner(root_real, (".claude", "settings.json"))
    if raw is None:
        deny("claude-config apply: the hooks root has no .claude/settings.json")
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        deny("claude-config apply: the owner's settings.json is not JSON")
    out: Dict[str, Tuple[str, Set[Optional[str]]]] = {}
    hooks = _json_obj(d, "the owner's settings.json").get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else []
    for g in groups if isinstance(groups, list) else []:
        if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
            continue
        matcher = g.get("matcher") if isinstance(g.get("matcher"), str) else None
        for h in g["hooks"]:
            cmd = h.get("command") if isinstance(h, dict) and h.get("type") == "command" else None
            try:
                parts = shlex.split(cmd) if isinstance(cmd, str) else []
            except ValueError:
                continue
            interp = parts.pop(0) if parts and parts[0] in ("bash", "sh", "python3") else "bash"
            if len(parts) != 1 or not parts[0].startswith("/"):
                continue
            name = os.path.basename(parts[0])
            if not HOOK_NAME.match(name) or os.path.normpath(parts[0]) not in (
                    os.path.join(root_real, *OWNER_HOOKS_PARTS, name), os.path.join(cfg().roots[idx], *OWNER_HOOKS_PARTS, name)):
                continue
            have = out.setdefault(name, (interp, set()))
            if have[0] != interp:
                deny(f"claude-config apply: the owner's settings run {name} with two interpreters")
            have[1].add(matcher)
    return out


def _json_obj(v: Any, what: str) -> Dict[str, Any]:
    if not isinstance(v, dict):
        deny(f"claude-config apply: {what} must be an object")
    return v


def _text(v: Any, what: str) -> str:
    if not isinstance(v, str) or "\0" in v or len(v.encode("utf-8")) > CONFIG_FILE_MAX:
        deny(f"claude-config apply: {what} must be text of at most {CONFIG_FILE_MAX} bytes")
    return v


def check_settings(text: str, hook_meta: Dict[str, Tuple[str, Set[Optional[str]]]]) -> None:
    """settings.json: an object with only SETTINGS_KEYS; permissions only `allow` rules of ALLOW_RULE's shapes and `deny` rules of DENY_RULE's; the D-703 switches only off; hooks only
    SETTINGS_EVENTS, each event with its own commands (EVENT_COMMANDS; PreToolUse only a copied script of `hook_meta`, with
    its own interpreter and one of the matchers the owner's settings give it)."""
    try:
        d = json.loads(text)
    except ValueError:
        deny("claude-config apply: settings.json is not JSON")
    d = _json_obj(d, "settings.json")
    if not set(d) <= set(SETTINGS_KEYS):
        deny(f"claude-config apply: settings.json key {sorted(set(d) - set(SETTINGS_KEYS))[0]!r} is not allowed")
    days = d.get("cleanupPeriodDays", 90)
    if isinstance(days, bool) or not isinstance(days, int) or not 30 <= days <= 3650:
        deny("claude-config apply: cleanupPeriodDays must be an integer 30..3650")
    if d.get("autoContinueAtUsageLimit", False) is not False:        # AFClaude's runner continues its sessions, never Claude Code (D-407)
        deny("claude-config apply: autoContinueAtUsageLimit may only be false")
    perms = _json_obj(d.get("permissions", {}), "permissions")
    allow = perms.get("allow", [])
    denied = perms.get("deny", [])
    if not isinstance(denied, list) or not all(isinstance(r, str) and DENY_RULE.match(r) for r in denied):
        deny("claude-config apply: a permissions deny rule must be a tool name or Agent(name)")
    for key, off in SETTINGS_OFF.items():
        if d.get(key, off) is not off:
            deny(f"claude-config apply: {key} may only be {json.dumps(off)}")
    skills = _json_obj(d.get("skillOverrides", {}), "skillOverrides")
    if not all(SKILL_NAME.match(k) and v == "off" for k, v in skills.items()):
        deny("claude-config apply: skillOverrides may only turn a skill off")
    if set(perms) - {"allow", "deny"} or not isinstance(allow, list) or not all(isinstance(r, str) and ALLOW_RULE.match(r) for r in allow):
        deny("claude-config apply: permissions may hold only allow rules of the AFClaude shapes and deny rules")
    hooks = _json_obj(d.get("hooks", {}), "hooks")
    if not set(hooks) <= set(SETTINGS_EVENTS):
        deny(f"claude-config apply: hook event {sorted(set(hooks) - set(SETTINGS_EVENTS))[0]!r} is not allowed")
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            deny("claude-config apply: hooks must be lists")
        for g in groups:
            g = _json_obj(g, "a hook group")
            if not set(g) <= {"matcher", "hooks"}:
                deny(f"claude-config apply: a hook group may hold only matcher and hooks, not {sorted(set(g) - {'matcher', 'hooks'})[0]!r}")
            if not isinstance(g.get("hooks"), list):
                deny("claude-config apply: a hook group needs a hooks list")
            matcher = g.get("matcher")
            if matcher is not None and (not isinstance(matcher, str) or not MATCHER.match(matcher)):
                deny("claude-config apply: a hook matcher")
            for h in g["hooks"]:
                h = _json_obj(h, "a hook")
                if not set(h) <= {"type", "command", "timeout", "statusMessage"}:
                    deny(f"claude-config apply: a hook may hold only type, command, timeout and statusMessage, not {sorted(set(h) - {'type', 'command', 'timeout', 'statusMessage'})[0]!r}")
                cmd = h.get("command")
                if h.get("type") != "command" or not isinstance(cmd, str):
                    deny("claude-config apply: a hook must be a command")
                if "timeout" in h and (isinstance(h["timeout"], bool) or not isinstance(h["timeout"], int) or not 1 <= h["timeout"] <= 600):
                    deny("claude-config apply: a hook timeout must be 1..600 seconds")
                if "statusMessage" in h and (not isinstance(h["statusMessage"], str) or len(h["statusMessage"]) > 200):
                    deny("claude-config apply: a hook statusMessage")
                if event == "PreToolUse":
                    m = HOOK_SCRIPT_CMD.match(cmd)
                    meta = hook_meta.get(m.group(2)) if m else None
                    ok = m is not None and meta is not None and meta[0] == m.group(1) and matcher in meta[1]
                else:
                    ok = EVENT_COMMANDS[event].match(cmd) is not None
                if not ok:
                    deny(f"claude-config apply: hook command {cmd[:80]!r} is not one that {event} may run")


def trust_path_ok(path: str, roots: List[str]) -> bool:
    """May a .claude.json from the container mark `path` as trusted: absolute, normalised, at or below one of the (resolved)
    `roots`, not inside the data directory."""
    return path.startswith("/") and os.path.normpath(path) == path and "\0" not in path \
        and any(inside(path, r) for r in roots) and not in_data(os.path.realpath(path))


def merge_claude_json(old: Dict[str, Any], want: Dict[str, Any], roots: List[str]) -> Dict[str, Any]:
    """The key-level merge into a config dir's .claude.json: hasCompletedOnboarding true; theme only when the file has
    none; mcpServers.afclaude exactly MCP_AFCLAUDE; projects[<path>].hasTrustDialogAccepted true for absolute paths at or
    below an allowed root. Every other key of the file stays as it is; any other key in `want` is a denial."""
    if not set(want) <= set(CLAUDE_JSON_KEYS):
        deny(f"claude-config apply: .claude.json key {sorted(set(want) - set(CLAUDE_JSON_KEYS))[0]!r} is not allowed")
    new = dict(old)
    if "hasCompletedOnboarding" in want:
        if want["hasCompletedOnboarding"] is not True:
            deny("claude-config apply: hasCompletedOnboarding can only be set to true")
        new["hasCompletedOnboarding"] = True
    if "theme" in want:
        if not isinstance(want["theme"], str) or not THEME.match(want["theme"]):
            deny("claude-config apply: theme")
        new.setdefault("theme", want["theme"])
    if "mcpServers" in want:
        if _json_obj(want["mcpServers"], "mcpServers") != {"afclaude": MCP_AFCLAUDE}:
            deny("claude-config apply: mcpServers may hold only the afclaude stdio entry")
        servers = dict(_json_obj(new.get("mcpServers", {}), "mcpServers in the file"))
        servers["afclaude"] = dict(MCP_AFCLAUDE)
        new["mcpServers"] = servers
    if "projects" in want:
        projects = dict(_json_obj(new.get("projects", {}), "projects in the file"))
        for path, entry in _json_obj(want["projects"], "projects").items():
            if _json_obj(entry, "a projects entry") != {"hasTrustDialogAccepted": True}:
                deny("claude-config apply: a projects entry may hold only hasTrustDialogAccepted true")
            if not trust_path_ok(path, [os.path.realpath(r) for r in roots]):
                deny("claude-config apply: a trusted path must be at or below an allowed root, normalised")
            cur = dict(_json_obj(projects.get(path, {}), "a projects entry in the file"))
            cur["hasTrustDialogAccepted"] = True
            projects[path] = cur
        new["projects"] = projects
    return new


def _open_dir(path: str, create: bool, strict: bool = True) -> int:
    """An fd of the directory `path` (resolved already): not a link, this user's, and with `strict` not writable by group
    or other (AFClaude's own config dir; a working root may be group-writable); made (0700) when missing and `create`."""
    try:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            if not create:
                raise
            os.mkdir(path, 0o700)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        deny(f"claude-config apply: {os.path.basename(path)}: {e.strerror}")
    st = os.fstat(fd)
    if st.st_uid != os.getuid() or (strict and st.st_mode & 0o022):
        os.close(fd)
        deny(f"claude-config apply: {os.path.basename(path)} must be this user's" + (" and not writable by others" if strict else ""))
    return fd


def _sub_dir(dfd: int, name: str) -> int:
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
        except FileNotFoundError:
            os.mkdir(name, 0o700, dir_fd=dfd)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
    except OSError as e:
        deny(f"claude-config apply: {name}: {e.strerror}")
    return fd


def _read_in(dfd: int, name: str) -> Optional[bytes]:
    """The regular file `name` in the dir, None when missing; a link or anything else is a denial."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except FileNotFoundError:
        return None
    except OSError as e:
        deny(f"claude-config apply: {name}: {e.strerror}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > CONFIG_FILE_MAX * 8:
            deny(f"claude-config apply: {name} is not a regular file of a size apply reads")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read()
    finally:
        os.close(fd)


def _put(dfd: int, name: str, data: bytes, mode: int) -> str:
    """Write `data` as the file `name` (atomic: a temp file, then rename), unless it already holds exactly that with
    that mode. -> created | updated | unchanged."""
    old = _read_in(dfd, name)
    if old is not None:
        if old == data and stat.S_IMODE(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode) == mode:
            return "unchanged"
    tmp = f".{name}.afc-{os.getpid()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
            os.fchmod(fh.fileno(), mode)
        os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except OSError as e:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        deny(f"claude-config apply: {name}: {e.strerror}")
    return "created" if old is None else "updated"


def claude_config_apply(args: List[str], raw: bytes) -> str:
    """`claude-config apply <config-id>`, spec on stdin (JSON, version 1):
      config_files {settings.json, CLAUDE.md: text}     whole-file writes into the config dir
      hooks {<name>.sh|.py: {root, sha256}}             copies into <config dir>/hooks/ (mode 0755) that THIS KIT reads from
                                                        <roots[root]>/.claude/hooks/<name> (named there as a PreToolUse hook;
                                                        its sha256 must be the one given): no script bytes come from the caller
      claude_json {hasCompletedOnboarding, theme, mcpServers.afclaude, projects[<path>].hasTrustDialogAccepted}
                                                        key-level merges into <config dir>/.claude.json (mode 0600)
      root {index, files {CLAUDE.md: text}}             the CLAUDE.md of the root the config dir lies under (only when absent
                                                        or carrying ROOT_MARKER)
    Everything else is a denial, checked in full before the first write. Idempotent: a second call with the same spec
    writes nothing. -> JSON {config, results: {<path>: created|updated|unchanged}, sha256: {<path>: hex}}."""
    if len(args) != 2 or args[0] != "apply" or not CONFIG_ID.match(args[1]):
        deny("claude-config: shape")
    if len(raw) > CONFIG_STDIN_MAX:
        deny("claude-config apply: spec too large")
    try:
        spec = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        deny("claude-config apply: the spec is not JSON")
    spec = _json_obj(spec, "the spec")
    if spec.get("version") != 1 or isinstance(spec.get("version"), bool) or not set(spec) <= {
            "version", "config_files", "hooks", "claude_json", "root"}:
        deny("claude-config apply: the spec must be version 1 with config_files, hooks, claude_json and root only")
    target = config_apply_target(args[1])
    files = _json_obj(spec.get("config_files", {}), "config_files")
    if not set(files) <= set(CONFIG_FILES):
        deny(f"claude-config apply: config file {sorted(set(files) - set(CONFIG_FILES))[0]!r} is not one apply writes")
    texts = {n: _text(t, n) for n, t in files.items()}
    hooks_in = _json_obj(spec.get("hooks", {}), "hooks")
    hooks: Dict[str, bytes] = {}
    hook_meta: Dict[str, Tuple[str, Set[Optional[str]]]] = {}
    owner: Dict[int, Dict[str, Tuple[str, Set[Optional[str]]]]] = {}
    for name, ref in hooks_in.items():
        ref = _json_obj(ref, "a hook")
        hidx = ref.get("root")
        if not HOOK_NAME.match(name) or set(ref) != {"root", "sha256"} or isinstance(hidx, bool) or not isinstance(hidx, int) \
                or not 0 <= hidx < len(cfg().roots) or not isinstance(ref["sha256"], str) or not SHA256_HEX.match(ref["sha256"]):
            deny(f"claude-config apply: hook {str(name)[:40]!r} must be {{root: <index of host.json's roots>, sha256: <hex>}}")
        if hidx not in owner:
            owner[hidx] = owner_hooks(hidx)
        if name not in owner[hidx]:
            deny(f"claude-config apply: {name} is not named as a PreToolUse hook script in root {hidx}'s .claude/settings.json")
        data = _read_owner(os.path.realpath(cfg().roots[hidx]), (*OWNER_HOOKS_PARTS, name))
        if data is None or not data or len(data) > CONFIG_FILE_MAX:
            deny(f"claude-config apply: the owner's {name} is missing, empty or too large")
        if hashlib.sha256(data).hexdigest() != ref["sha256"]:
            deny(f"claude-config apply: the owner's {name} is not the file with the sha256 given (changed since it was read?)")
        hooks[name] = data
        hook_meta[name] = owner[hidx][name]
    if "settings.json" in texts:
        check_settings(texts["settings.json"], hook_meta)
    for n in ("CLAUDE.md",):
        if n in texts and texts[n].split("\n", 1)[0] != ROOT_MARKER:
            deny(f"claude-config apply: {n} must start with the AFClaude marker line")
    if "CLAUDE.md" in texts and os.path.lexists(target):
        tfd = _open_dir(target, False)
        try:
            have_md = _read_in(tfd, "CLAUDE.md")
        finally:
            os.close(tfd)
        if have_md is not None and have_md.decode("utf-8", "replace").split("\n", 1)[0] != ROOT_MARKER:
            deny("claude-config apply: the config dir has a CLAUDE.md that is not AFClaude's (no marker line): not overwritten")
    want_json = _json_obj(spec.get("claude_json", {}), "claude_json")
    merge_claude_json({}, want_json, [os.path.realpath(r) for r in cfg().roots])     # the same checks as the write's, before it
    root_spec = _json_obj(spec.get("root", {}), "root")
    root_dir: Optional[str] = None
    root_text: Optional[str] = None
    if root_spec:
        idx = root_spec.get("index")
        rfiles = _json_obj(root_spec.get("files", {}), "root files")
        if set(root_spec) != {"index", "files"} or isinstance(idx, bool) or not isinstance(idx, int) \
                or not 0 <= idx < len(cfg().roots) or set(rfiles) != {ROOT_FILE}:
            deny("claude-config apply: root must be {index, files: {CLAUDE.md}} naming one of host.json's roots")
        root_dir = os.path.realpath(cfg().roots[idx])
        if in_data(root_dir):
            deny("claude-config apply: the root is inside the data directory")
        if root_dir != os.path.dirname(target):
            deny("claude-config apply: the CLAUDE.md goes only into the root the config dir lies directly in")
        root_text = _text(rfiles[ROOT_FILE], "the root's CLAUDE.md")
        if root_text.split("\n", 1)[0] != ROOT_MARKER:
            deny("claude-config apply: the root's CLAUDE.md must start with the AFClaude marker line")
    roots = [os.path.realpath(r) for r in cfg().roots]
    rfd = -1
    if root_dir is not None:
        rfd = _open_dir(root_dir, False, False)
        have = _read_in(rfd, ROOT_FILE)
        if have is not None and have.decode("utf-8", "replace").split("\n", 1)[0] != ROOT_MARKER:
            os.close(rfd)
            deny("claude-config apply: the root has a CLAUDE.md that is not AFClaude's (no marker line): not overwritten")
    # --- every check above ran: the writes
    results: Dict[str, str] = {}
    sums: Dict[str, str] = {}
    try:
        return _apply_writes(target, texts, hooks, want_json, roots, rfd, root_text, args[1])
    finally:
        if rfd >= 0:
            os.close(rfd)


def _apply_writes(target: str, texts: Dict[str, str], hooks: Dict[str, bytes], want_json: Dict[str, Any], roots: List[str],
                  rfd: int, root_text: Optional[str], ident: str) -> str:
    results: Dict[str, str] = {}
    sums: Dict[str, str] = {}
    dfd = _open_dir(target, True)
    try:
        for name, text in texts.items():
            data = text.encode("utf-8")
            results[name] = _put(dfd, name, data, 0o644)
            sums[name] = hashlib.sha256(data).hexdigest()
        if hooks:
            hfd = _sub_dir(dfd, CONFIG_HOOKS)
            try:
                for name, data in sorted(hooks.items()):
                    results[f"{CONFIG_HOOKS}/{name}"] = _put(hfd, name, data, 0o755)
                    sums[f"{CONFIG_HOOKS}/{name}"] = hashlib.sha256(data).hexdigest()
            finally:
                os.close(hfd)
        if want_json:
            old_raw = _read_in(dfd, CLAUDE_JSON)
            try:
                old = json.loads(old_raw.decode("utf-8")) if old_raw is not None else {}
            except (ValueError, UnicodeDecodeError):
                deny("claude-config apply: the dir's .claude.json is not JSON: not touched")
            new = merge_claude_json(_json_obj(old, ".claude.json"), want_json, roots)
            data = (json.dumps(new, indent=2) + "\n").encode("utf-8")
            if old_raw is not None and json.loads(old_raw.decode("utf-8")) == new:
                results[CLAUDE_JSON] = "unchanged"
                data = old_raw
            else:
                results[CLAUDE_JSON] = _put(dfd, CLAUDE_JSON, data, 0o600)
            sums[CLAUDE_JSON] = hashlib.sha256(data).hexdigest()
    finally:
        os.close(dfd)
    if rfd >= 0 and root_text is not None:
        data = root_text.encode("utf-8")
        results["root/" + ROOT_FILE] = _put(rfd, ROOT_FILE, data, 0o644)
        sums["root/" + ROOT_FILE] = hashlib.sha256(data).hexdigest()
    return json.dumps({"config": ident, "results": results, "sha256": sums}, sort_keys=True) + "\n"


RESTORE_SCOPES = ("config", "root")                         # the member prefixes of claude-restore: config/<rel>, root/<rel>
RESTORE_DIR_MODE, RESTORE_FILE_MODE = 0o700, 0o600          # the config dir's files (credentials, transcripts)
ROOT_DIR_MODE, ROOT_FILE_MODE = 0o755, 0o644                # a project's local files in its clone (the runner's container reads them)
# What a restore may put under the new config dir: state and data, never anything Claude Code or its tools RUN (a compromised container
# must not plant code the host executes, D-338, D-400). settings*.json, CLAUDE.md, hooks/, agents/, skills/, plugins/, commands/ and
# every other name are refused here; `claude-config apply` writes the AFClaude settings, hooks and CLAUDE.md from the spec.
RESTORE_CONFIG_DIRS = ("projects", "file-history", "todos", "tasks")      # each with its own exact shapes: restore_state_ok
RESTORE_CONFIG_FILES = ("history.jsonl", ".credentials.json", CLAUDE_JSON)      # .credentials.json: only with `credentials`
RESTORE_JSON_MAX = 16 * 1024 * 1024                          # bytes of the carried .claude.json
# The carried .claude.json is an ALLOWLIST of known state keys (D-401): everything else, notably every key that makes Claude Code run
# or allow something (hooks, helpers, env, permissions, plugins, per-project MCP servers and allow rules), is a denial. The container
# drops what is not listed before it sends the file and records it in the restore record; the kit does not trust that.
RESTORE_JSON_KEYS = ("hasCompletedOnboarding", "lastOnboardingVersion", "theme", "numStartups", "firstStartTime", "firstStartVersion",
                     "installMethod", "autoUpdates", "migrationVersion", "tipsHistory", "tipsHistoryByCommand", "tipLifetimeShownCounts",
                     "promptQueueUseCount", "seenNotifications", "githubRepoPaths", "projects", "mcpServers")      # mcpServers: exactly the afclaude entry
RESTORE_JSON_LOGIN_KEYS = ("oauthAccount", "userID", "managedSettingsNoticeSeenOrg")           # the login: with `credentials` only
RESTORE_JSON_NEVER = ("primaryApiKey", "customApiKeyResponses")                                  # never restored (D-401)
RESTORE_JSON_PROJECT_KEYS = ("hasTrustDialogAccepted", "hasCompletedProjectOnboarding", "projectOnboardingSeenCount",
                             "hasClaudeMdExternalIncludesWarningShown", "lastSessionId")
RESTORE_JSON_TRUST = "hasTrustDialogAccepted"                # only for a path trust_path_ok lets `claude-config apply` mark too
CRED_FLAG = "credentials"           # the optional third argument of claude-restore: the bundle's manifest says the login was included
CRED_FILE = ".credentials.json"
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")           # a file or session directory name below projects/<dir>/
PROJECT_DIR = re.compile(r"^-[A-Za-z0-9-]+\Z")                     # an encoded project dir (every character but letters and digits is `-`)
STATE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_@-]*(\.json)?\Z")   # a file in file-history/<session>/ (`<hash>@v<n>`) or tasks/<session>/ (`<n>.json`)
TASKS_MARK = ".highwatermark"                                       # the one hidden name: tasks/<session>/.highwatermark


def restore_json_check(data: bytes, credentials: bool) -> None:
    """The carried .claude.json holds only allowlisted state keys (the login keys only with `credentials`, primaryApiKey and
    customApiKeyResponses never), mcpServers absent or exactly {afclaude: MCP_AFCLAUDE}, and per project only the trust and
    last-session keys, the trust mark only for a path at or below an allowed root (trust_path_ok). Else a denial."""
    roots = [os.path.realpath(r) for r in cfg().roots]
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        deny("claude-restore: the carried .claude.json is not JSON")
    if not isinstance(doc, dict):
        deny("claude-restore: the carried .claude.json is not an object")
    for k in doc:
        if k in RESTORE_JSON_NEVER:
            deny(f"claude-restore: .claude.json key {k!r} is never restored")
        if k in RESTORE_JSON_LOGIN_KEYS:
            if not credentials:
                deny(f"claude-restore: .claude.json key {k!r} is the login: restored only when the bundle carries the credentials")
        elif k not in RESTORE_JSON_KEYS:
            deny(f"claude-restore: .claude.json key {str(k)[:40]!r} is not a known state key")
    if doc.get("mcpServers", {}) not in ({}, {"afclaude": MCP_AFCLAUDE}):
        deny("claude-restore: .claude.json mcpServers may be absent or hold only the afclaude stdio entry")
    projects = doc.get("projects", {})
    if not isinstance(projects, dict):
        deny("claude-restore: .claude.json projects is not an object")
    for path, entry in projects.items():
        if not isinstance(entry, dict):
            deny("claude-restore: a .claude.json projects entry is not an object")
        bad = [k for k in entry if k not in RESTORE_JSON_PROJECT_KEYS]
        if bad:
            deny(f"claude-restore: .claude.json projects[...] key {str(bad[0])[:40]!r} is not a known state key")
        if RESTORE_JSON_TRUST in entry and not trust_path_ok(path, roots):
            deny(f"claude-restore: .claude.json trusts {path[:80]!r}, which is not at or below an allowed root")


DATA_SUFFIXES = (".jsonl", ".json", ".txt", ".md", ".log", ".csv")     # session data files: never a script, a settings file's name is no suffix here


def restore_projects_ok(parts: List[str]) -> bool:
    """`parts` below `projects/` (D-401): `<encoded dir>/<name>.jsonl` (a transcript), `<dir>/memory/<name>.md`, and below
    `<dir>/<session>/` the session data: `subagents/**/<file>` (transcripts and meta files) and `tool-results/**/<file>`, each file
    of a DATA_SUFFIXES name. Every name plain (no hidden or odd component), so no `.claude/`, no settings.json, no script."""
    if len(parts) < 2 or not PROJECT_DIR.match(parts[0]) or not all(SAFE_NAME.match(p) for p in parts[1:]):
        return False
    rest = parts[1:]
    if len(rest) == 1:
        return rest[0].endswith(".jsonl")
    if rest[-1].casefold() in INSTRUCTION_FILES:
        return False
    if rest[0] == "memory":
        return len(rest) == 2 and rest[1].endswith(".md")
    return len(rest) >= 3 and rest[1] in ("subagents", "tool-results") and rest[-1].endswith(DATA_SUFFIXES) \
        and (rest[1] == "tool-results" or rest[-1].endswith((".jsonl", ".json")))


def restore_state_ok(parts: List[str]) -> bool:
    """`parts` below the config dir, for the state dirs beside `projects/`, in exactly the shape and depth Claude Code writes them:
    `file-history/<session id>/<name>`, `tasks/<session id>/<name or .highwatermark>`, `todos/<name>.json`. A session starts
    in no such folder (in_config_dir); no `.claude/`, .mcp.json, CLAUDE.md or script gets there in the first place."""
    if parts[0] == "todos":
        return len(parts) == 2 and bool(STATE_NAME.match(parts[1])) and parts[1].endswith(".json")
    return len(parts) == 3 and parts[0] in ("file-history", "tasks") and bool(UUID.match(parts[1])) \
        and (bool(STATE_NAME.match(parts[2])) or parts[0] == "tasks" and parts[2] == TASKS_MARK)


class _Made:
    """What claude-restore created, in order: a failed restore removes exactly that again (nothing half-restored, D-235)."""

    def __init__(self) -> None:
        self.items: List[Tuple[str, Tuple[str, ...], bool]] = []     # (the resolved base dir, parts below it, is a dir)

    def add(self, base: str, parts: List[str], is_dir: bool) -> None:
        self.items.append((base, tuple(parts), is_dir))

    def undo(self) -> List[str]:
        """Remove what was made, newest first. -> the paths (relative to their base) that could not be removed."""
        left: List[str] = []
        for base, parts, is_dir in reversed(self.items):
            try:
                cur = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                continue
            fds = [cur]
            try:
                for p in parts[:-1]:
                    cur = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
                    fds.append(cur)
                if parts:
                    os.rmdir(parts[-1], dir_fd=cur) if is_dir else os.unlink(parts[-1], dir_fd=cur)
                else:
                    os.rmdir(base)
            except OSError:
                left.append("/".join(parts) or os.path.basename(base))
            finally:
                for f in fds:
                    os.close(f)
        return left


def restore_member(name: str, who: str = "claude-restore") -> Tuple[str, List[str]]:
    """A tar member's name `config/<rel>` or `root/<rel>` -> (scope, the parts of <rel>), or a denial: relative, normalised,
    valid UTF-8, no control character; a root member is a project's local file (project_local_ok) and nothing else (never the
    root's CLAUDE.md, never anything below a `.claude`: the owner's settings and hooks there are read by the kit, not written)."""
    parts = name.split("/")
    if len(parts) < 2 or parts[0] not in RESTORE_SCOPES or len(name) > 4096 or "\0" in name or any(
            p in ("", ".", "..") for p in parts) or any(ord(c) < 32 or c == "\x7f" for c in name):
        deny(f"{who}: member name")
    try:
        name.encode("utf-8")
    except UnicodeError:
        deny(f"{who}: member name is not UTF-8")
    rel = "/".join(parts[1:])
    if parts[0] == "root" and not project_local_file_ok(rel):
        deny(f"{who}: the root scope takes a project's BACKLOG.md and backlog/**/*.md only (no CLAUDE.md)")
    if parts[0] == "config":
        if parts[1] == "projects":
            if not restore_projects_ok(parts[2:]):
                deny(f"{who}: config/{'/'.join(parts[1:])[:80]} is not a transcript, memory or session data file of an encoded "
                     "project dir")
        elif parts[1] in RESTORE_CONFIG_DIRS:
            if not restore_state_ok(parts[1:]):
                deny(f"{who}: config/{'/'.join(parts[1:])[:80]} is no file Claude Code keeps there (file-history/<session id>/<name>, "
                     "tasks/<session id>/<name>, todos/<name>.json)")
        elif len(parts) != 2 or parts[1] not in RESTORE_CONFIG_FILES:
            deny(f"{who}: config/{parts[1][:40]} is not state a restore writes (only {', '.join(RESTORE_CONFIG_DIRS)}, "
                 f"{', '.join(RESTORE_CONFIG_FILES)})")
    return parts[0], parts[1:]


def _has_git(dfd: int) -> bool:
    try:
        os.stat(".git", dir_fd=dfd, follow_symlinks=False)
        return True
    except OSError:
        return False


def _restore_create(base: str, parts: List[str], scope: str, made: "_Made") -> Tuple[int, List[int]]:
    """Walk `parts[:-1]` below the resolved `base` with O_NOFOLLOW and open the file `parts[-1]` for writing with O_EXCL (an
    existing file is a denial). The config scope makes the directories it needs. The root scope writes only into a clone's TOP
    level: the directory that holds BACKLOG.md / backlog must exist and hold a `.git`, no directory above it may (a clone inside
    another clone, or a plain folder that only looks like one, is no place), and only directories below `backlog` are made.
    -> (the file's fd, every fd opened)."""
    dmode = RESTORE_DIR_MODE if scope == "config" else ROOT_DIR_MODE
    fmode = RESTORE_FILE_MODE if scope == "config" else ROOT_FILE_MODE
    top = 0 if scope == "config" else (project_local_depth(parts) or 0)     # the dirs parts[:top] must exist already
    fds: List[int] = []
    try:
        cur = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        fds.append(cur)
        for i, part in enumerate(parts[:-1]):
            try:
                cur = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
            except FileNotFoundError:
                if i < top:
                    deny(f"claude-restore: {'/'.join(parts[:i + 1])} does not exist (the project's clone must be there)")
                os.mkdir(part, dmode, dir_fd=cur)
                made.add(base, parts[:i + 1], True)
                cur = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
            fds.append(cur)
            if i < top - 1 and _has_git(cur):
                deny(f"claude-restore: {'/'.join(parts[:i + 1])} is a git clone and holds the project: a project's files go into a clone's top level only")
            if i == top - 1 and not _has_git(cur):
                deny(f"claude-restore: {'/'.join(parts[:i + 1])} is not a git clone (no .git): a project's files go into a clone's top level only")
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, fmode, dir_fd=cur)
        made.add(base, parts, False)
        fds.append(fd)
        return fd, fds
    except OSError as e:
        for f in fds:
            os.close(f)
        deny(f"claude-restore: {'/'.join(parts)}: {e.strerror}")


def _undo_report(made: "_Made") -> None:
    """Undo what claude-restore made; what could not be removed is named on stderr and in the log (never claimed as clean)."""
    left = made.undo()
    if left:
        msg = f"NOT removed: {', '.join(left[:5])}{' ...' if len(left) > 5 else ''}"
        log(f"RESTORE-LEFT {msg}")
        print(f"host_exec: {msg}", file=sys.stderr)


def claude_restore(args: List[str], stream: Any) -> str:
    """`claude-restore <config-id> <root-index> [credentials]`, a pax tar stream on `stream` (stdin): the members of a restored Claude part,
    already mapped to the new places (phase 5d X5, kit version 12). Every member is `config/<rel>` (written under the new config dir:
    a host.json config_dirs entry, never `default`, directly inside the root of that index; the dir must be missing or empty) or
    `root/<rel>` (a project's BACKLOG.md / backlog/** in its existing clone below that root). Every file is made with O_EXCL and
    O_NOFOLLOW from the resolved base (an existing file is a denial: nothing is overwritten, no link anywhere is followed), its sha256
    (header AFCLAUDE.sha256) is checked against what was written, and its mtime is the header's. The root's CLAUDE.md and everything
    below a `.claude` of a root are never written (the owner's originals are read from there; `claude-config apply` writes the
    AFClaude files). Any denial removes what this call made (the config dir included). -> JSON {config, root, files: {member: sha256}}."""
    import tarfile
    if len(args) not in (2, 3) or not CONFIG_ID.match(args[0]) or not UINT.match(args[1]) or (len(args) == 3 and args[2] != CRED_FLAG):
        deny("claude-restore: shape")
    credentials = len(args) == 3
    target = config_apply_target(args[0])
    idx = int(args[1])
    if idx >= len(cfg().roots):
        deny("claude-restore: root index")
    root_real = os.path.realpath(cfg().roots[idx])
    if in_data(root_real):
        deny("claude-restore: the root is inside the data directory")
    if os.path.dirname(target) != root_real:
        deny("claude-restore: the config dir must lie directly in the root of that index")
    if not os.path.isdir(root_real):
        deny("claude-restore: no such root directory")
    if os.path.lexists(target) and (os.path.islink(target) or not os.path.isdir(target) or os.listdir(target)):
        deny("claude-restore: the config dir exists and is not an empty directory: a restore never writes into one that holds files")
    made = _Made()
    files: Dict[str, str] = {}
    total = 0
    try:
        if not os.path.lexists(target):
            os.mkdir(target, RESTORE_DIR_MODE)
            made.add(root_real, [os.path.basename(target)], True)
        try:
            tar = tarfile.open(fileobj=stream, mode="r|")
        except (tarfile.TarError, EOFError, OSError) as e:
            deny(f"claude-restore: the stream is not a tar ({type(e).__name__})")
        with tar:
            for ti in tar:
                scope, parts = restore_member(ti.name)
                if scope == "config" and parts == [CRED_FILE] and not credentials:
                    deny("claude-restore: .credentials.json is the login: restored only when the bundle carries the credentials")
                if not ti.isreg() or ti.name in files or len(files) >= EXPORT_PATHS_MAX:
                    deny(f"claude-restore: {ti.name[:80]!r} is not a new regular file")
                want = ti.pax_headers.get("AFCLAUDE.sha256", "")
                if not SHA256_HEX.match(want) or ti.size > EXPORT_FILE_MAX:
                    deny(f"claude-restore: {ti.name[:80]!r} has no sha256 or is over {EXPORT_FILE_MAX} bytes")
                total += ti.size
                if total > EXPORT_TOTAL_MAX:
                    deny(f"claude-restore: more than {EXPORT_TOTAL_MAX} bytes in one stream")
                src = tar.extractfile(ti)
                if src is None:
                    deny(f"claude-restore: {ti.name[:80]!r} can't be read")
                blocks: Any = None
                if scope == "config" and parts == [CLAUDE_JSON]:
                    payload = src.read(RESTORE_JSON_MAX + 1)
                    if len(payload) > RESTORE_JSON_MAX:
                        deny(f"claude-restore: the carried .claude.json is over {RESTORE_JSON_MAX} bytes")
                    restore_json_check(payload, credentials)
                    blocks = [payload]
                fd, fds = _restore_create(target if scope == "config" else root_real, parts, scope, made)
                try:
                    h = hashlib.sha256()
                    with os.fdopen(fd, "wb", closefd=False) as out:
                        for block in blocks if blocks is not None else iter(lambda: src.read(EXPORT_BLOCK), b""):
                            h.update(block)
                            out.write(block)
                        out.flush()
                        os.fsync(out.fileno())
                    os.utime(fd, (ti.mtime, ti.mtime))
                except OSError as e:
                    deny(f"claude-restore: {ti.name[:80]!r}: {e.strerror}")
                finally:
                    for f in fds:
                        os.close(f)
                if h.hexdigest() != want:
                    deny(f"claude-restore: {ti.name[:80]!r} does not match its sha256 (damaged in transit)")
                files[ti.name] = want
        if not any(n.startswith("config/") for n in files):
            deny("claude-restore: the stream holds no config/ member (a call that makes no config file could be repeated for ever)")
    except (tarfile.TarError, EOFError) as e:
        _undo_report(made)
        deny(f"claude-restore: the tar stream is damaged ({type(e).__name__})")
    except BaseException:
        _undo_report(made)          # a denial (SystemExit) or an error: what this call made goes again
        raise
    return json.dumps({"config": args[0], "root": idx, "files": files}, sort_keys=True) + "\n"


VERIFY_LIST_MAX = 50                                         # names per kind of finding in claude-verify's answer


def _verify_file(base: str, parts: List[str]) -> Tuple[str, str]:
    """One file of claude-verify, below the resolved `base`, every step opened with O_NOFOLLOW. -> ("ok", its sha256), ("missing", ""),
    or ("bad", why): not a regular file, a link in the way, unreadable, or changed during the read."""
    fds: List[int] = []
    try:
        cur = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        fds.append(cur)
        for part in parts[:-1]:
            cur = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
            fds.append(cur)
        if not stat.S_ISREG(os.stat(parts[-1], dir_fd=cur, follow_symlinks=False).st_mode):      # before any open: a device or fifo is never opened
            return "bad", "not a regular file"
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cur)
        fds.append(fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):          # swapped between the stat and the open
            return "bad", "not a regular file"
        h, size = hashlib.sha256(), 0
        while True:
            block = os.read(fd, EXPORT_BLOCK)
            if not block:
                break
            size += len(block)
            h.update(block)
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino) or size != after.st_size:
            return "bad", "changed during the read"
        return "ok", h.hexdigest()
    except FileNotFoundError:
        return "missing", ""
    except OSError as e:
        return "bad", e.strerror or "unreadable"
    finally:
        for f in fds:
            os.close(f)


def claude_verify(args: List[str], request: bytes) -> str:
    """`claude-verify <config-id> <root-index>`, the JSON object {member: sha256} in `request` (phase 5d X6, kit version 14): is every
    file a restore wrote there, with the checksum it was written with. Read-only (nothing is created, written or removed), and
    confined like claude-restore: the config dir is a host.json config_dirs entry (never `default`) directly in the root of that
    index, a member's name passes claude-restore's own allowlist (restore_member), every step of its path is opened with O_NOFOLLOW.
    Only findings and counts leave the host, never a file's content. A config dir that is not there is a denial."""
    if len(args) != 2 or not CONFIG_ID.match(args[0]) or not UINT.match(args[1]):
        deny("claude-verify: shape")
    target = config_apply_target(args[0], "claude-verify")
    idx = int(args[1])
    if idx >= len(cfg().roots):
        deny("claude-verify: root index")
    root_real = os.path.realpath(cfg().roots[idx])
    if in_data(root_real):
        deny("claude-verify: the root is inside the data directory")
    if os.path.dirname(target) != root_real:
        deny("claude-verify: the config dir must lie directly in the root of that index")
    if not os.path.isdir(target) or os.path.islink(target):
        deny("claude-verify: the config dir does not exist")
    if len(request) > EXPORT_STDIN_MAX:
        deny(f"claude-verify: the request is over {EXPORT_STDIN_MAX} bytes")
    try:
        want = json.loads(request.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        deny("claude-verify: the request is not a JSON object")
    if not isinstance(want, dict) or not 1 <= len(want) <= EXPORT_PATHS_MAX:
        deny("claude-verify: the request must be an object of 1.." + str(EXPORT_PATHS_MAX) + " members")
    parsed = []
    for name, sha in want.items():
        if not isinstance(sha, str) or not SHA256_HEX.match(sha):
            deny(f"claude-verify: {str(name)[:80]!r} has no sha256")
        scope, parts = restore_member(name, "claude-verify")
        parsed.append((name, sha, target if scope == "config" else root_real, parts))
    missing: List[str] = []
    mismatch: List[str] = []
    bad: List[Dict[str, str]] = []
    n_ok = 0
    counts = {"missing": 0, "mismatch": 0, "bad": 0}
    for name, sha, base, parts in parsed:
        status, value = _verify_file(base, parts)
        if status == "ok" and value == sha:
            n_ok += 1
        elif status == "ok":
            counts["mismatch"] += 1
            if len(mismatch) < VERIFY_LIST_MAX:
                mismatch.append(name)
        elif status == "missing":
            counts["missing"] += 1
            if len(missing) < VERIFY_LIST_MAX:
                missing.append(name)
        else:
            counts["bad"] += 1
            if len(bad) < VERIFY_LIST_MAX:
                bad.append({"member": name, "why": value})
    return json.dumps({"config": args[0], "root": idx, "checked": len(parsed), "ok": n_ok, "missing": missing,
                       "missing_count": counts["missing"], "mismatch": mismatch, "mismatch_count": counts["mismatch"],
                       "bad": bad, "bad_count": counts["bad"]}, sort_keys=True) + "\n"


def main() -> int:
    global _named_repo
    config = cfg()          # first: no host.json (or a malformed one) refuses every command
    raw = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        argv = shlex.split(raw)
    except ValueError:
        deny("unparsable")
    if not argv:
        deny("empty")
    if argv[0] == "--repo":        # the checkout the container works on (AFCLAUDE_HOST_REPO), accepted only when host.json lists it (D-406)
        if len(argv) < 3 or argv[1] not in repo_folders(config):
            deny(f"repo {argv[1] if len(argv) > 1 else ''!r} is not one of host.json's repo/repos; re-run the host kit install (--add-repo)")
        _named_repo, argv = argv[1], argv[2:]
    head, args = argv[0], argv[1:]
    if head not in COMMANDS:
        deny("not whitelisted")
    stdin: Optional[bytes] = None
    cmd: List[str]
    root = config.roots[0]
    if head == "ka_resume.sh":
        cmd = [kit_file("ka_resume.sh")] + check_ka_resume(args)
        # the script writes its launch files outside the versioned kit directory
        ENV["AFCLAUDE_KIT_RUN"] = os.path.join(os.path.dirname(os.path.dirname(KIT_DIR)), "run")
        # its auto-trust step only trusts inside ONE root: the one this launch's (resolved) cwd is in
        ENV["KA_TRUST_ROOT"] = root_of(cmd[-1]) or root
        # the script's own check of --cwd / --config-dir against the container-writable folders (every data folder of
        # host.json, newline-separated), and the checkout whose keepalive.py --rules-for a session may run unasked
        ENV["KA_DATA_DIRS"] = "\n".join(os.path.realpath(d) for d in data_folders(config))
        ENV["KA_REPO"] = repo_path()
    elif head == "claude" and args in (["agents", "--json"], ["agents", "--json", "--all"]):
        cmd = [config.claude] + args
    elif head == "claude" and args == ["-p", "--no-session-persistence", "--permission-mode", "dontAsk", "/usage"]:
        cmd = [config.claude, args[0]] + SETTINGS_ARGS + args[1:]
    elif head == "claude" and (haiku_shape_ok(args) or probe_shape_ok(args)):
        cmd, stdin = [config.claude, args[0]] + SETTINGS_ARGS + args[1:], sys.stdin.buffer.read(200_000)
    elif head == "rc-send":
        cmd, stdin = rc_send_cmd(args, sys.stdin.buffer.read(RC_TEXT_MAX + 1))
    elif head == "claude" and len(args) == 2 and args[0] == "stop" and HEX8.match(args[1]):
        cmd = [config.claude] + args
    elif head == "claude" and args in (["auth", "status"], ["doctor"]):
        cmd = [config.claude] + args
    elif head == "kill-claude" and len(args) == 1 and args[0].isdigit():
        pid = int(args[0])
        if not is_claude_pid(pid):
            deny("not a claude pid")
        log(f"OK kill-claude {pid}")
        os.kill(pid, signal.SIGTERM)
        return 0
    elif head == "tmux-has" and len(args) == 1 and TMUX.match(args[0]):
        cmd = ["tmux", "has-session", "-t", "=" + args[0]]
    elif head == "tmux-panes" and len(args) == 1 and TMUX.match(args[0]):
        cmd = ["tmux", "list-panes", "-s", "-t", "=" + args[0], "-F", "#{pane_pid}"]
    elif head == "tmux-kill" and len(args) == 1 and TMUX.match(args[0]):
        cmd = ["tmux", "kill-session", "-t", "=" + args[0]]
    elif head == "tmux-clients" and len(args) == 1 and TMUX.match(args[0]):
        cmd = ["tmux", "list-clients", "-t", "=" + args[0], "-F", "#{client_activity}"]
    elif head == "tmux-capture" and len(args) == 1 and TMUX.match(args[0]):
        cmd = ["tmux", "capture-pane", "-e", "-p", "-t", "=" + args[0] + ":"]
    elif head == "tmux-rename" and len(args) == 2 and TMUX.match(args[0]) and TMUX.match(args[1]):
        old, new = args
        cmd = ["tmux", "rename-session", "-t", "=" + old, new]
        log(f"OK {shlex.join(cmd)}")
        here = safe_cwd()
        r = subprocess.run(cmd, env=ENV, cwd=here, capture_output=True, text=True)
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
        # tmux can rename successfully and still exit 1 with "no current client" (no terminal
        # attached to a forced-command/cron run): verify from tmux's own state, not rc (D-281,
        # incident 2026-10-22 05:16).
        renamed = subprocess.run(["tmux", "has-session", "-t", "=" + new], env=ENV, cwd=here,
                                 capture_output=True).returncode == 0 and \
            subprocess.run(["tmux", "has-session", "-t", "=" + old], env=ENV, cwd=here,
                           capture_output=True).returncode != 0
        if renamed:
            if r.returncode != 0:
                log(f"tmux-rename {old} {new}: rc={r.returncode} {r.stderr.strip()[:200]!r} but verified renamed")
            return 0
        log(f"tmux-rename {old} {new} FAILED rc={r.returncode}: {r.stderr.strip()[:200]!r}")
        return r.returncode or 1
    elif head == "proc-snapshot" and not args:
        emit(json.dumps(proc_snapshot()) + "\n")
        log("OK proc-snapshot")
        return 0
    elif head == "usage-cache" and not args:
        try:
            with open(os.path.join(ENV["HOME"], ".claude.json")) as fh:
                raw_cache = json.load(fh).get("cachedUsageUtilization") or {}
            cache = {k: raw_cache[k] for k in ("fetchedAtMs", "utilization") if k in raw_cache}
        except (OSError, ValueError) as e:
            deny(f"usage-cache unreadable: {e}")
        emit(json.dumps(cache) + "\n")
        log("OK usage-cache")
        return 0
    elif head == "append-note" and len(args) == 1 and args[0] in ("PROGRESS.md", "ALERTS.md"):
        data = sys.stdin.buffer.read(16 * 1024 + 1)
        if len(data) > 16 * 1024 or b"\0" in data:
            deny("append-note too long or binary")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            deny("append-note not UTF-8")
        try:      # O_NOFOLLOW: a symlink in the repo is refused, not followed (the repo is outside the data dir)
            fd = os.open(os.path.join(repo_path(), args[0]), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        except OSError as e:
            deny(f"append-note {args[0]}: {e.strerror}")
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        log(f"OK append-note {args[0]} ({len(data)} bytes)")
        return 0
    elif head == "claude-env" and len(args) == 1 and args[0].isdigit():
        if not is_claude_pid(int(args[0])):
            deny("not a claude pid")
        env = open(f"/proc/{args[0]}/environ", "rb").read().split(b"\0")
        emit("\n".join(x.decode(errors="replace") for x in env if x.startswith(b"CLAUDE")) + "\n")
        log(f"OK claude-env {args[0]}")
        return 0
    elif head == "transcripts":
        emit(transcripts_json(args))
        log(f"OK transcripts {args[0]}")
        return 0
    elif head == "transcript-read":
        emit(transcript_read_json(args))
        log(f"OK transcript-read {args[0]} {args[1] if len(args) > 1 else ''} {args[2:3]}")
        return 0
    elif head == "subagent-meta":
        emit(subagent_meta_json(args))
        log(f"OK subagent-meta {args[0]} {args[1] if len(args) > 1 else ''}")
        return 0
    elif head == "sessions":
        emit(sessions_json(args))
        log(f"OK sessions {args[0]}")
        return 0
    elif head == "doc-files":
        emit(doc_files_json(args))
        log(f"OK doc-files {' '.join(args[2:])}")
        return 0
    elif head == "claude-config" and len(args) == 2 and args[0] == "auth-status" and CONFIG_ID.match(args[1]):
        # `claude auth status` for AFClaude's own config dir (the owner's login line is printed by setup): the same gates as apply
        auth_env = dict(ENV, CLAUDE_CONFIG_DIR=config_apply_target(args[1]))
        log(f"OK claude-config auth-status {args[1]}")
        try:
            return subprocess.run([config.claude, "auth", "status"], env=auth_env, cwd=safe_cwd(), stdin=subprocess.DEVNULL,
                                  timeout=CHECK_TIMEOUT).returncode
        except subprocess.TimeoutExpired:
            return 124
    elif head == "claude-config" and args[:1] == ["apply"]:
        emit(claude_config_apply(args, sys.stdin.buffer.read(CONFIG_STDIN_MAX + 1)[:CONFIG_STDIN_MAX + 1]))
        log(f"OK claude-config {' '.join(args)}")
        return 0
    elif head == "claude-export" and args[:1] == ["list"]:
        export_list(args[1:])
        log(f"OK claude-export list {args[1] if len(args) > 1 else ''} {args[2] if len(args) > 2 else ''}")
        return 0
    elif head == "claude-export" and args[:1] == ["tar"]:
        export_tar(args[1:], sys.stdin.buffer.read(EXPORT_STDIN_MAX + 1)[:EXPORT_STDIN_MAX + 1])
        log(f"OK claude-export tar {args[1] if len(args) > 1 else ''} {args[2] if len(args) > 2 else ''}")
        return 0
    elif head == "claude-export" and args == ["host-id"]:
        emit(host_id() + "\n")
        log("OK claude-export host-id")
        return 0
    elif head == "claude-export" and args == ["version"]:
        r = subprocess.run([config.claude, "--version"], env=ENV, cwd=safe_cwd(), capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=CHECK_TIMEOUT)
        if r.returncode != 0:
            deny(f"claude --version failed (rc {r.returncode})")
        emit(r.stdout)
        log("OK claude-export version")
        return 0
    elif head == "claude-restore":
        emit(claude_restore(args, sys.stdin.buffer))
        log(f"OK claude-restore {' '.join(args)}")
        return 0
    elif head == "claude-verify":
        emit(claude_verify(args, sys.stdin.buffer.read(EXPORT_STDIN_MAX + 1)[:EXPORT_STDIN_MAX + 1]))
        log(f"OK claude-verify {' '.join(args)}")
        return 0
    elif head == "claude-purge-dry-run" and len(args) == 2 and CONFIG_ID.match(args[0]):
        project = under_roots(args[1])       # the resolved path (no component can be swapped between check and use)
        if project is None:
            deny("claude-purge-dry-run: path not at or below an allowed root")
        default_dir_gate(os.path.realpath(config_dir(args[0])))
        if args[0] != "default":
            ENV["CLAUDE_CONFIG_DIR"] = config_dir(args[0])
        cmd = [config.claude, "purge", "--dry-run", project]
    elif head == "df" and not args:
        emit(df_json())
        log("OK df")
        return 0
    elif head == "clock" and not args:
        emit(json.dumps({"epoch_ms": int(time.time() * 1000)}) + "\n")
        return 0
    elif head == "tmux-refuse" and len(args) == 1 and TMUX.match(args[0]):
        return tmux_refuse(args[0])
    elif head == "guard-ensure" and not args:
        cmd = ["python3", "-I", "-B", kit_file("guard_start.py"), "ensure"]
    elif head == "tmux-check" and not args:
        return tmux_check()
    elif head == "kit-renew" and len(args) == 2 and _named_repo is None and RENEW_VERSION.match(args[0]) \
            and RENEW_FINGERPRINT.match(args[1]):
        return kit_renew_start(args[0], args[1])
    elif head == "kit-version" and not args:
        emit(kit_version_json())
        log("OK kit-version")
        return 0
    elif head == "host-config" and args == ["get"]:
        why = not_shared_why(config)
        resolved = {"roots": [os.path.realpath(r) for r in config.roots], "data": [os.path.realpath(d) for d in data_folders(config)]}
        emit(json.dumps({**json.loads(config_text(config)), "claude_config_shared": {"open": not why, "why": why}, "resolved": resolved},
                        indent=2) + "\n")
        log("OK host-config get")
        return 0
    else:
        deny("not whitelisted")
    log(f"OK {shlex.join(cmd)[:300]}")
    run_cwd = root if head == "ka_resume.sh" else safe_cwd()     # (ka_resume.sh moves to its own --cwd)
    limit = RC_HOST_TIMEOUT if head == "rc-send" else GUARD_TIMEOUT if head == "guard-ensure" else CHECK_TIMEOUT if (
        args in (["auth", "status"], ["doctor"]) or head == "claude-purge-dry-run") else None
    try:
        # no stdin of the client's own (sshd's pipe) for a command that was given none: `claude doctor` waits
        # for a key on an open stdin without a TTY (review k2 L5); the timeout is the other half of that
        return subprocess.run(cmd, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                              env=ENV, cwd=run_cwd, timeout=limit).returncode
    except subprocess.TimeoutExpired:      # run() has killed the child
        log(f"TIMEOUT {head} after {limit} s")
        print(f"host_exec: {head} stopped after {limit} s", file=sys.stderr)
        return 124


AFCLAUDE_CONFIG_ID = "afclaude"                              # the config_dirs id of AFClaude's own Claude config dir (install --claude-config-dir)


def own_config_dir(path: str, roots: List[str]) -> str:
    """The install's `--claude-config-dir`: AFClaude's own Claude config dir, an absolute path strictly below one of
    the roots (its settings and hooks are run on the host), never the default dir or a dir that contains it. The dir may
    not exist yet (`claude-config apply` makes it)."""
    path = _abs_path(path, "the Claude config dir")
    real = os.path.realpath(path)
    home_claude = os.path.realpath(os.path.join(HOME, ".claude"))
    if inside(home_claude, real) or inside(real, home_claude):
        raise ConfigError(f"{path} is, contains or is inside the default Claude dir {home_claude}")
    if ".claude" in real.split(os.sep):
        raise ConfigError(f"{path} has a .claude component: that is a root's or a project's own settings dir, not AFClaude's")
    if os.path.dirname(real) not in [os.path.realpath(r) for r in roots]:
        raise ConfigError(f"{path} is not directly inside one of the roots {roots} (<root>/.claude-afclaude)")
    return path


def edit_config(old: Config, add_roots: List[str], add_data: List[str], add_config_dirs: List[str], drop_data: List[str],
                dry_run: bool, add_repos: Optional[List[str]] = None,
                drop_repos: Optional[List[str]] = None) -> Tuple[Config, List[str]]:
    """The install's `--edit-config` (phase 5e E3): `old` with roots and data folders added, config dirs added (ID=DIR) and
    data folders dropped, every other key as it is. -> the new Config and a line per change (nothing for an entry that is
    already there: a re-run with the same arguments changes nothing). All or nothing: any bad entry raises ConfigError, and the
    caller writes only the finished, checked result. Added roots and data folders are checked as `--write-config` checks
    them; added config dirs as `--claude-config-dir` checks its (directly in a root); an id that already names another dir
    is refused, not replaced; a dropped folder must be listed, may not be one that was just added, and at least one data
    folder stays (dropping `data` promotes the first of `data_dirs`). `dry_run`: folders that do not exist yet are fine
    (the install makes them next). Checkouts (`--add-repo`, `--drop-repo`, D-406) work like data folders, with `repos` beside
    `repo`, except that an added one need not exist yet (the cut-over's driver clones it later)."""
    changes: List[str] = []
    roots = list(old.roots)
    for r in add_roots:
        real = _owned_dir(r, dry_run)
        if real in [os.path.realpath(x) for x in roots]:
            continue
        roots.append(real)
        changes.append(f"root {real} added")
    data = old.data
    more = list(old.data_dirs)
    added: List[str] = []
    for d in add_data:
        real = _owned_dir(d, dry_run)
        if real in [os.path.realpath(x) for x in [data, *more]]:
            continue
        more.append(real)
        added.append(real)
        changes.append(f"data folder {real} added")
    for d in drop_data:
        real = os.path.realpath(_abs_path(d, "a data folder to drop"))
        if real in added:
            raise ConfigError(f"{d} is added and dropped in the same call")
        listed = [x for x in [data, *more] if os.path.realpath(x) == real]
        if not listed:
            raise ConfigError(f"{d} is not one of host.json's data folders {[data, *more]}")
        if len(more) == 0:
            raise ConfigError(f"{d} is the only data folder: at least one stays")
        if listed[0] == data:
            data, more = more[0], more[1:]
        else:
            more.remove(listed[0])
        changes.append(f"data folder {listed[0]} dropped (the folder and its bridge/ key copy stay where they are)")
    repo = old.repo
    repos = list(old.repos)
    added_repos: List[str] = []
    for r in add_repos or []:
        real = _owned_dir(r, True)
        if real in [os.path.realpath(x) for x in [repo, *repos]]:
            continue
        repos.append(real)
        added_repos.append(real)
        changes.append(f"repo {real} added")
    for r in drop_repos or []:
        real = os.path.realpath(_abs_path(r, "a repo to drop"))
        if real in added_repos:
            raise ConfigError(f"{r} is added and dropped in the same call")
        listed = [x for x in [repo, *repos] if os.path.realpath(x) == real]
        if not listed:
            raise ConfigError(f"{r} is not one of host.json's repo/repos {[repo, *repos]}")
        if len(repos) == 0:
            raise ConfigError(f"{r} is the only repo: at least one stays")
        if listed[0] == repo:
            repo, repos = repos[0], repos[1:]
        else:
            repos.remove(listed[0])
        changes.append(f"repo {listed[0]} dropped (the checkout stays where it is)")
    dirs = dict(old.config_dirs)
    probe = old._replace(roots=roots)
    for spec in add_config_dirs:
        ident, sep, path = spec.partition("=")
        if not sep or not CONFIG_ID.match(ident) or ident == "default":
            raise ConfigError(f"--add-config-dir takes ID=DIR with an id like {CONFIG_ID.pattern} (not 'default'), got {spec!r}")
        path = own_config_dir(path, probe.roots)
        if ident in dirs:
            if os.path.realpath(dirs[ident]) != os.path.realpath(path):
                raise ConfigError(f"config dir id {ident!r} is {dirs[ident]}, not {path}: it is not replaced here (edit host.json "
                                  "yourself or pick another id)")
            continue
        dirs[ident] = path
        changes.append(f"config dir {ident} -> {path} added")
    new = old._replace(roots=roots, data=data, data_dirs=tuple(more), repo=repo, repos=tuple(repos),
                       config_dirs=tuple(sorted(dirs.items())))
    parse_config(config_text(new))      # the same checks a reader makes: counts, duplicates, shapes
    check_outside_data(new)
    return new, changes


def shared_days(text: str) -> int:
    if not UINT.match(text) or not 1 <= int(text) <= SHARED_DAYS_MAX:
        raise ConfigError(f"the days `shared` lasts must be 1..{SHARED_DAYS_MAX}, got {text!r}")
    return int(text)


def install_args(argv: List[str]) -> int:
    """What this file does when it is run from a shell, with arguments (sshd's forced command never has any,
    and when the client sent a command SSH_ORIGINAL_COMMAND is set, which refuses all of these: FORCED; an
    SSH login of the owner is fine, it only has SSH_CONNECTION):
      --print-version
      --check-config <host.json> [--data DIR]   (exit 0 when it passes load_config, else 1 with the reason;
                                                 with --data also when it names that data directory)
      --write-config <host.json> --root DIR... --repo DIR --claude FILE --data DIR [--claude-config-dir DIR]
                                                [--claude-config-mode shared|separate] [--shared-days N]
                                                (a new file; never overwrites; `shared` gets an end date N days ahead,
                                                default SHARED_DAYS, 1..SHARED_DAYS_MAX, D-416; --claude-config-dir: AFClaude's own Claude
                                                config dir, host.json's config_dirs `afclaude`, below a root)
      --set-config-dir <host.json> DIR          (rewrites an existing host.json with config_dirs `afclaude` = DIR and every
                                                other key as it is; the install's `--claude-config-dir` on a kept file)
      --set-config-mode <host.json> shared|separate [N]   (rewrites an existing host.json with that claude_config_mode, for
                                                `shared` with a new end date N days ahead, and every other key as it is; the
                                                install's `--claude-config-mode` and `--claude-config-days`)
      --shared-line <host.json>                 (one line for the owner: until when the default Claude folder can be exported, or why it
                                                can't; nothing for `separate`)
      --edit-config <host.json> [--dry-run] [--add-root DIR]... [--add-data DIR]... [--add-config-dir ID=DIR]...
                                                [--drop-data DIR]... [--add-repo DIR]... [--drop-repo DIR]...
                                                (rewrites an existing host.json with those changes, every other key as it is, in
                                                one step: any bad entry changes nothing; `data_dirs` is where the added data
                                                folders go, `repos` for the added checkouts (D-406: the kit works on the
                                                one the container names, only if listed). --dry-run only checks; the install's
                                                --add-root, --add-data, --add-config-dir, --drop-data, --add-repo, --drop-repo)
      --run <command>                           (tests: main() with <command> as the client's command)"""
    if FORCED:
        deny("install mode over ssh")
    if argv == ["--print-version"]:
        print(HOST_KIT_VERSION)
        return 0
    if len(argv) in (2, 4) and argv[0] == "--check-config" and (len(argv) == 2 or argv[2] == "--data"):
        try:
            c = load_config(argv[1])
            if len(argv) == 4 and os.path.realpath(argv[3]) not in [os.path.realpath(d) for d in data_folders(c)]:
                raise ConfigError(f"{argv[1]} names the data directory {c.data}"
                                  + (f" and the data_dirs {list(c.data_dirs)}" if c.data_dirs else "") + f", this install was given {argv[3]}: "
                                  "fix or delete it, then run the install again")
        except ConfigError as e:
            print(f"host_exec: {e}", file=sys.stderr)
            return 1
        return 0
    if len(argv) >= 2 and argv[0] == "--write-config":
        roots: List[str] = []
        opts: Dict[str, str] = {}
        rest = argv[2:]
        while rest:
            if len(rest) < 2 or rest[0] not in ("--root", "--repo", "--claude", "--data", "--claude-config-mode",
                                                "--claude-config-dir", "--shared-days"):
                print("usage: --write-config FILE --root DIR [--root DIR...] --repo DIR --claude FILE --data DIR "
                      "[--claude-config-mode shared|separate] [--shared-days N] [--claude-config-dir DIR]", file=sys.stderr)
                return 2
            if rest[0] == "--root":
                roots.append(rest[1])
            else:
                opts[rest[0]] = rest[1]
            rest = rest[2:]
        try:
            if os.path.lexists(argv[1]):
                raise ConfigError(f"{argv[1]} exists")
            if not {"--repo", "--claude", "--data"} <= set(opts):
                raise ConfigError("--repo, --claude and --data are required")
            mode = opts.get("--claude-config-mode", "separate")
            if mode not in ("shared", "separate"):
                raise ConfigError("--claude-config-mode must be shared or separate")
            new = Config([_owned_dir(r) for r in roots], _owned_dir(opts["--repo"]),
                         _abs_path(opts["--claude"], "claude"), _owned_dir(opts["--data"]), (), mode)
            if mode == "shared":
                new = new._replace(shared_until=shared_until_text(shared_days(opts.get("--shared-days", str(SHARED_DAYS)))))
            elif "--shared-days" in opts:
                raise ConfigError("--shared-days goes with --claude-config-mode shared only")
            if "--claude-config-dir" in opts:
                new = new._replace(config_dirs=((AFCLAUDE_CONFIG_ID, own_config_dir(opts["--claude-config-dir"], new.roots)),))
            if not os.access(new.claude, os.X_OK):
                raise ConfigError(f"{new.claude} is not executable")
            parse_config(config_text(new))
            check_outside_data(new)
            write_config(argv[1], new)
        except ConfigError as e:
            print(f"host_exec.py: {e}", file=sys.stderr)
            return 1
        return 0
    if len(argv) == 3 and argv[0] == "--set-config-dir":
        try:
            old = load_config(argv[1])                 # a valid file of this user, or nothing is touched
            dirs = dict(old.config_dirs)
            dirs[AFCLAUDE_CONFIG_ID] = own_config_dir(argv[2], old.roots)
            new = old._replace(config_dirs=tuple(sorted(dirs.items())))
            check_outside_data(new)
            write_config(argv[1], new)
            load_config(argv[1])
        except ConfigError as e:
            print(f"host_exec.py: {e}", file=sys.stderr)
            return 1
        return 0
    if len(argv) == 2 and argv[0] == "--shared-line":
        try:
            line = shared_line(load_config(argv[1]))
        except ConfigError as e:
            print(f"host_exec.py: {e}", file=sys.stderr)
            return 1
        if line:
            print(line)
        return 0
    if len(argv) in (3, 4) and argv[0] == "--set-config-mode":
        try:
            if argv[2] not in ("shared", "separate") or (len(argv) == 4 and argv[2] != "shared"):
                raise ConfigError("the mode must be shared or separate, and only shared takes a number of days")
            until = shared_until_text(shared_days(argv[3] if len(argv) == 4 else str(SHARED_DAYS))) if argv[2] == "shared" else None
            old = load_config(argv[1])                 # a valid file of this user, or nothing is touched
            write_config(argv[1], old._replace(config_mode=argv[2], shared_until=until))
            load_config(argv[1])
        except ConfigError as e:
            print(f"host_exec.py: {e}", file=sys.stderr)
            return 1
        return 0
    if len(argv) >= 2 and argv[0] == "--edit-config":
        flags = {"--add-root": "roots", "--add-data": "data", "--add-config-dir": "dirs", "--drop-data": "drop",
                 "--add-repo": "repos", "--drop-repo": "drop_repos"}
        got: Dict[str, List[str]] = {k: [] for k in flags.values()}
        dry = False
        rest = argv[2:]
        while rest:
            if rest[0] == "--dry-run":
                dry = True
                rest = rest[1:]
            elif rest[0] in flags and len(rest) >= 2:
                got[flags[rest[0]]].append(rest[1])
                rest = rest[2:]
            else:
                print("usage: --edit-config FILE [--dry-run] [--add-root DIR] [--add-data DIR] [--add-config-dir ID=DIR] "
                      "[--drop-data DIR] [--add-repo DIR] [--drop-repo DIR]", file=sys.stderr)
                return 2
        try:
            old = load_config(argv[1])                 # a valid file of this user, or nothing is touched
            new, changes = edit_config(old, got["roots"], got["data"], got["dirs"], got["drop"], dry, got["repos"],
                                       got["drop_repos"])
            if not dry and new != old:
                write_config(argv[1], new)
                load_config(argv[1])
        except ConfigError as e:
            print(f"host_exec.py: {e}", file=sys.stderr)
            return 1
        for line in changes:
            print(f"host.json: {line}")
        return 0
    if len(argv) == 2 and argv[0] == "--run":
        os.environ["SSH_ORIGINAL_COMMAND"] = argv[1]
        return main()
    print("usage: host_exec.py --print-version | --check-config FILE [--data DIR] | --write-config ... | --set-config-dir FILE DIR | "
          "--set-config-mode FILE MODE [DAYS] | --shared-line FILE | --edit-config FILE [options] | --run CMD",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(install_args(sys.argv[1:]) if len(sys.argv) > 1 else main())
