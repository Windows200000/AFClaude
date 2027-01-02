#!/usr/bin/env python3
"""
Keep-alive for the AFClaude task-manager session (no dashboard).

Runs begin only at STARTS (D-205): each session-window start of the night window (--window-start:
the resident runner's window_start job at the start itself with --start-key, phase 3a S5; cron
every 30 min in the legacy mode, acting only when a start is due; each start is decided once, the
keepalive state's "window_starts": 23:00 and 04:00 for the default
23:00 x 2, generally start + k x session_hours per weekday, schedule.py, D-202/D-203; a start postponed for
an active user is re-decided by the watcher before the next start, D-018) and each last-stretch
slot start (D-020). A session-window start that passes the budget rule fires late in its session
window, at its end - the session % it can use / measured fill rate x run_start_factor (D-274,
"Run timing" below; the watcher fires it), or at once when the run before is still going. A start
whose run begins later or is held sends one tiny context-free request while no Claude session
window is open, so that window opens on the schedule (D-277, "Window-start ping" below). A start
that fires continues the task-manager session with

    ka_resume.sh --session <full-uuid> --tmux <its stored name> --message "<continue msg>"   (tmux, no --bg)

(a non-bg resume continues under the same ID and reconnects Remote Control; it
would only fork if another live process held the session, which preflight refuses).
A start continues the task-manager of the project it picks (phase 3b S4: pick_start /
store.pick_project, after the gate and the timing); --session is only the start's anchor.

No continue after a limit (D-204): when the session stops on the synthetic "You've hit your
... limit" notice, the run is done. The watcher only detects and logs it (once per stall: a
PROGRESS note); it never continues the session at the limit reset. The next session-window
start (or the next last-stretch slot start) decides by its own check; that start may well
find the previous run stopped at a limit and continue it (e.g. limit hit before 04:00, next
run at 04:00). Approved stalled sessions of the owner are the dispatcher's job (D-206).

A run ends at the earliest of (D-224, run_active()): the task-manager's clean stop (it runs
`keepalive.py --run-stopped`), a limit hit, RUN_IDLE without a transcript write, and the end of
its session window. The owner's own messages to the session never end a run. A run the owner
ordered in chat, or work that goes on by itself after a limit or its window's end, has no start of
ours: the watch pass notices it and records it, and it is a run like any other (D-417, note_chat_run).

Compaction (D-238, D-328): the watcher resets the task-manager (save a hand-off, /clear, give the
hand-off back into the new session; D-233) when a run has ended, after 50 min without a request,
and during a run (D-307), while its prompt cache is still warm, if its context is at or above the
threshold, its session's clearing point (D-608/D-701); never at a start (compaction_pass).

Budget rule: by default pacing.py (the original linear rule evolved into a night gate: a
night runs a FULL session window only if the week is then predicted to end at or below the
reserve threshold (default: one session window left), w + session cost + the user's forecast
use until the weekly reset; re-checked per session window; the final <= 2 session windows
before the weekly reset fill the week to its target (last_stretch_target_pct, D-368); AFClaude yields to an active user by POSTPONING to last
activity + 60 min, except in the last stretch, D-259: there a start only waits while the owner
is typing into the session or holds it, handle_fire's owner check).
The setting usage_model = "linear" (DB settings, afclaude_config.setting) selects the original
linear rule, which is also the fallback if pacing.py fails:
  projected end-of-week usage < projection_threshold (90%)   -> continue
  else weekly reset <= window end + cutoff_after_window_hours
       (2 h: 11:00 Berlin after a 09:00 end)                  -> continue
  else                                                       -> hold back
Forecast (my choice): linear extrapolation of the weekly % over the elapsed
part of the week, with elapsed floored at 24h so an early-week burst doesn't
explode the projection.

Failures (D-234, D-235): any failure or timeout (a usage reading, the budget model, a host call, the
compaction steps, a continue without a reply, ...) is an error the owner sees: fail_stop() (an
ERROR line, an alert, automation_paused set with the reason; failstop.py), and what was going on is
aborted (a start before its continue went out is recorded as start-failed). No fallback to another
rule or older data, no silent retry on the next tick. While automation_paused is set (by a failure
or by hand) nothing starts or continues; the owner clears it: `python3 tasks.py automation resume`.
The task-manager's checks also hold while its own project is paused (D-244: an inbox error pauses
only the project the message was for; `automation resume --project NAME` clears it): every check
here asks failstop.paused(session=sid), the install-wide pause OR the pause of the project sid is
the task-manager of. (--work-on and --window-start --now are retired, 3b S5: `tasks.py run-now`.)

Default is DRY-RUN (decides and logs "WOULD FIRE", never resumes anything).
Pass --arm to actually fire. The watcher loop (run(), started by docker/start_watcher.sh with its
STOP / PAUSED files) is gone since phase 3a S9: the resident runner runs its passes as jobs
(runner_pass below), held by automation_paused like everything else.

All log times are Europe/Berlin.
"""
import argparse
import fcntl
import glob
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import afclaude_config
import datadir  # AFCLAUDE_DATA, no default (D-180): handed on to the at-shim
import identity  # phase 5a A2: the actor of a hand-run path is the calling session, never a runner
import claude_auth  # D-320: an expired login, told apart from other failures
import runner_state  # phase 2d: the state lives in the DB only (D-161); the log is dual-written
import schedule
import usage_stale
import host  # host calls: local subprocess on the host, the SSH bridge inside the container
import txsource  # the reader switch (K4): transcripts and the session registry from the mounts or the bridge
import manager_launch  # D-260: a project's task-manager model / effort
import remote_control  # D-269: Remote Control per session category
import prompts  # phase 4a: the prompt registry (prompts/*.md)
import week_goal  # D-681: the week full by a set date (pure)

BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECTS_DIR = os.environ.get("KEEPALIVE_PROJECTS_DIR", os.path.expanduser("~/.claude/projects"))
# Per-process registry every live claude writes (<pid>.json: pid, sessionId, procStart,
# kind, entrypoint, ...). Both paths are injectable so tests can use a fake /proc.
SESSIONS_DIR = os.environ.get("KEEPALIVE_SESSIONS_DIR", os.path.expanduser("~/.claude/sessions"))
PROC_DIR = os.environ.get("KEEPALIVE_PROC_DIR", "/proc")
CLAUDE_JSON = os.path.expanduser("~/.claude.json")
# The live state dir, data/keepalive next to the DB (the container sets the same path): the names
# below are THE live state, i.e. the DB (runner_state.is_live). A process without
# KEEPALIVE_STATE_DIR (a host shell: usage_report, run_now, --follow-clear) must read the DB too,
# never a side file in the repo dir (D-235); a test gets testenv's temp dir (runner_state.guard_tests).
STATE_DIR = os.environ.get("KEEPALIVE_STATE_DIR") or os.path.dirname(runner_state.live_path("keepalive"))
if not os.environ.get("KEEPALIVE_STATE_DIR"):
    runner_state.guard_tests("keepalive.STATE_DIR")
STATE_FILE = os.path.join(STATE_DIR, "keepalive_state.json")   # names the state; the DB holds it (D-161)
PROGRESS_FILE = os.environ.get("KEEPALIVE_PROGRESS_FILE", os.path.join(host.repo_dir(), "PROGRESS.md"))   # a host path (messages)
KA_RESUME = os.environ.get("KEEPALIVE_KA_RESUME", os.path.join(HERE, "ka_resume.sh"))  # tests use a stub

# Automation windows: schedule.py (the window_days / window_tz / session_hours settings, read on
# every call; default every night 23:00 x 2 = 23:00-09:00 Europe/Berlin). The linear rule's
# projection threshold (90%) and reset cutoff (window end + 2 h = 11:00) are settings too, read
# per decision.
WEEK = timedelta(days=7)
MIN_ELAPSED = timedelta(hours=24)   # forecast floor

POLL_SECONDS = 30
RESET_GRACE = timedelta(seconds=90)       # fire this long after the reset time
USAGE_MAX_AGE = timedelta(minutes=10)     # refresh /usage if cache older than this
REFRESH_OK_AGE = timedelta(minutes=2)     # /usage left the cache this young: OK (claude skips the rewrite < 60 s)
POKE_MIN_INTERVAL = timedelta(minutes=30) # at most one token-refresh request per this (sampler + watcher + cron)
POKE_EXPIRED_INTERVAL = timedelta(minutes=5)   # ... per this while the login is expired (D-320): a re-login shows up soon
POKE_SLACK = timedelta(seconds=30)        # login_probe_tick runs every 5 min too: one a few seconds early still asks
POKE_TIMEOUT_WAIT = timedelta(seconds=180)  # as long as poke_auth's request may take (its timeout; runner_jobs declares it)
POKE_POLL = 2                             # _await_poke: seconds between two looks
LOGIN_PROBE_FAILS = "AFClaude can't tell whether the Claude login works again: its test call fails for another reason"
LOGIN_RECHECK = timedelta(minutes=5)      # a start held for an expired login (D-685) is decided again this much later
USAGE_STATE_FILE = os.path.join(STATE_DIR, "usage_refresh_state.json")
HOLD_RECHECK = timedelta(minutes=15)      # re-evaluate a HOLD decision this often
MAX_FIRES_PER_WINDOW = 4                  # safety cap per night
VERIFY_TIMEOUT = timedelta(minutes=10)
NEW_TRANSCRIPT_WAIT = timedelta(minutes=2)   # create_task_manager: the new session's transcript appears
TAKE_OVER_WAIT = 30                       # seconds for a SIGTERMed holder to exit before a take-over resume

IGNORE_WINDOW = False  # --now: skip the window-start-hour gate (budget rule still applies)
TAKE_OVER_IDLE = False  # opt-in: SIGTERM an idle interactive holder (e.g. an open terminal)
# Core AFClaude sessions run on the newest Opus (model None: launch_for asks models.py, D-408) with high effort
# (user rule, 2026-09-26, D-043); subagents they
# spawn may use other models. A project can give its task-manager another model / effort (D-260,
# manager_launch.py): launch_for() puts that on top of this for the session it manages.
# name: the Remote Control display name; None = the session's tmux name (ka_resume.sh, 3b S2).
LAUNCH = {"model": None, "effort": manager_launch.DEFAULT_EFFORT, "name": None}

SCRUBBED_ENV = {
    "HOME": os.path.expanduser("~"),
    "USER": host.login_name(),
    "LOGNAME": host.login_name(),
    "SHELL": "/bin/bash",
    "PATH": ":".join([os.path.expanduser("~/.local/bin"), os.path.expanduser("~/.cargo/bin"),
                      "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin"]),
    "LANG": "C.UTF-8",
    "TERM": "xterm-256color",
    "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
}


def at_env():
    """The environment of an `at` call (docker/at_shim.py): the scrubbed one, times in UTC, and what the shim needs for
    the database: the data folder, which has no default (D-180), a set AFCLAUDE_DB, and the container's mark, without
    which it counts as a host process and is refused once only the container may write (meta.writers)."""
    more = {k: os.environ[k] for k in ("AFCLAUDE_IN_CONTAINER", "AFCLAUDE_DB") if os.environ.get(k)}
    return dict(SCRUBBED_ENV, TZ="UTC", AFCLAUDE_DATA=datadir.import_dir(), **more)


def load_prompt(name):
    """prompts/<name>.md through the registry (prompts.py): the owner's override if there is one, else
    the default file (D-169, D-193; a DB error is raised: no send with the wrong text, D-235)."""
    return prompts.text(name)


def project_prompt_values(repo=None):
    """The prompt variable values of the project that owns the directory `repo` (default: this
    checkout's, AFClaude), read from prompt_vars (prompts.project_values_at). A DB error or a
    checkout project without its seed values (prompts.NotMigrated) raises: no thinner text
    goes out instead (D-235)."""
    import store
    conn = store.connect()
    try:
        return store.retrying(lambda: prompts.project_values_at(conn, repo), conn)
    finally:
        conn.close()


def session_message(name, repo=None, manager=True, insert=None, hooked=False, **fields):
    """One-line message for a session: name's own bundle (prompts.BUNDLES[name], P2 of the phase 4a
    plan) -- <name>.md, then insert (text that goes right after it, e.g. the hand-off after a
    compaction), then the standing-rule tail.
    hooked=True (a session started in this repo, rules_hooked(cwd)): the standing rules already
    come from the repo's SessionStart hook (D-225), so only the one-line pointer
    (rules_pointer.md) follows. Otherwise guard_respect.md + rules_command.md follow: the command
    that prints the rest (manager.md, manager_project.md filled with the values of the project that
    owns `repo`, default this checkout's, afk_rules.md; project_rules) for the session to run,
    because those ~13 k characters would leave a hand-off or an inbox message no room in the tmux
    line (TMUX_LINE_MAX). The rules are built here too and thrown away, so a project whose rules
    can't be built gets no message instead of a thinner one (D-235). manager=False leaves out all
    but guard_respect.md (the user's own sessions get a neutral message). One line because tmux
    send-keys would submit at the first newline (every bundle `name` names here is `flat`)."""
    if manager and not hooked:
        project_rules(repo)
        fields.setdefault("rules_command", rules_command(repo))
    if name == "last_mile":      # D-368: the week target the slot fills to (a DB failure raises: no thinner text)
        fields.setdefault("last_stretch_target_pct", f"{afclaude_config.last_stretch_target():g}")
        # by when: the weekly reset; before a week goal the slot passes its own words (last_stretch_act, D-681)
        fields = {**week_goal.finish_words(None, BERLIN), **fields}
    return prompts.bundle(name, None, insert=insert, hooked=hooked, manager=manager,
                          session_stop_pct=session_stop_pct(), **prompts.tool_vars(repo), **fields)


def project_rules(repo=None):
    """The standing rules of a task-manager session in the directory `repo` (default this checkout's)
    that has no SessionStart hook: guard_respect, manager, manager_project (the values of the project
    that owns `repo`, its commands typed from the install directory, prompts.tool_vars), afk_rules
    (the project_rules bundle). Newlines kept: the session reads them from a command's output, not a
    tmux line (`keepalive.py --rules-for`)."""
    return prompts.bundle("project_rules", project_prompt_values(repo), session_stop_pct=session_stop_pct(),
                          **prompts.tool_vars(repo))


def rules_command(repo=None):
    """The command a session in `repo` runs to read its standing rules (rules_command.md): see
    prompts.rules_command (the install directory's keepalive.py, the directory as one shell word)."""
    return prompts.rules_command(repo)


def print_project_rules(repo):
    """--rules-for: print project_rules(repo). An unbuildable text (a DB error, an unmigrated checkout
    project) prints the error to stderr and exits 1, nothing partial on stdout: the session sees the
    failure (D-235). No crash handler, alert or pause: this is a read command a project's session runs,
    and the keep-alive already built the same rules at send time and fail-stopped there if it could not."""
    try:
        text = project_rules(os.path.abspath(repo))
    except Exception as e:   # noqa: BLE001 - reported on stderr below
        print(f"keepalive.py --rules-for: the standing rules could not be built: {type(e).__name__}: {e}",
              file=sys.stderr)
        raise SystemExit(1) from None
    print(text)


# The standing rules the repo's SessionStart hook injects (.claude/settings.json, D-225), in two
# parts, one hook each: Claude Code caps every hook's additionalContext at 10,000 characters
# (anything longer is replaced by a file path and a 2,000-character preview).
RULES_PARTS = {"manager": "the task-manager rules",
               "afclaude": "the AFClaude-repo rules, the guard rule and the AFK rules"}
HOOK_CONTEXT_CAP = 10000


def rules_hooked(cwd):
    """True when a session in cwd gets the standing rules from the SessionStart hook: only a
    session started in this checkout's root (where .claude/settings.json is read; `cwd` is a host
    path, so it is compared with the host repo's path, not the container's /app)."""
    try:
        return bool(cwd) and os.path.realpath(cwd) == os.path.realpath(host.repo_dir())
    except (OSError, ValueError):
        return False


STANDING_RULES_BUNDLES = {"manager": "manager_rules", "afclaude": "afclaude_rules"}


def standing_rules(part):
    """One part of the standing rules (RULES_PARTS; its bundle, STANDING_RULES_BUNDLES), with a
    header line; variables filled as in session_message ({session_stop_pct}, and the AFClaude
    project's own values for manager and manager_project). Newlines kept: this is hook context, not tmux (the
    bundle is not `flat`)."""
    kind = STANDING_RULES_BUNDLES.get(part)
    if kind is None:
        raise ValueError(f"unknown standing-rules part {part!r} (one of {', '.join(RULES_PARTS)})")
    return prompts.bundle(kind, project_prompt_values(), part=list(RULES_PARTS).index(part) + 1, what=RULES_PARTS[part],
                          session_stop_pct=session_stop_pct(), **prompts.tool_vars())


def session_rules_hook(part, hook_input, project_dir=None):
    """The SessionStart hook's JSON (D-225) for one part of the standing rules, or None when the
    session did not start in this repo's root (nothing is injected then). hook_input: the hook's
    stdin JSON (its cwd). Never raises: if the rules can't be built, the context says where they
    are instead (a DB error reading the project's values, or a checkout project not yet
    migrated (prompts.NotMigrated), is that case: a hook must not fail a session start, so the
    documented fallback is the "read these files" text, which names the template, not the values;
    phase 4a P3)."""
    cwd = (hook_input or {}).get("cwd") or project_dir or host.caller_dir()
    if not rules_hooked(cwd):
        return None
    try:
        text = standing_rules(part)
    except Exception as e:   # noqa: BLE001 - a hook must never fail the session start
        text = (f"[AFClaude standing rules, part {part}: could not be built ({type(e).__name__}: {e}). "
                f"Read {os.path.join(host.repo_dir(), 'prompts')}/manager.md, manager_project.md ({{session_stop_pct}} = "
                f"the session_stop_pct setting, default 95; the other {{...}} are this project's prompt variables: "
                f"`python3 prompts.py vars --project <its name>`), guard_respect.md and afk_rules.md now and follow them.]")
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def print_session_rules(part):
    """--session-rules: the hook command. Prints the hook JSON (nothing outside this repo's
    root) and always exits 0, so a problem never shows up as a hook error at session start."""
    try:
        raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
        hook_input = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        hook_input = {}
    out = session_rules_hook(part, hook_input if isinstance(hook_input, dict) else {},
                             os.environ.get("CLAUDE_PROJECT_DIR"))
    if out is not None:
        print(json.dumps(out))


def session_stop_pct():
    """The task-manager's clean session stop (the session_stop_pct setting, D-014), e.g. "95"."""
    try:
        return f"{float(afclaude_config.setting('session_stop_pct')):g}"
    except Exception:   # noqa: BLE001 - a message must still go out
        return "95"


LIMIT_TEXT_RE = re.compile(r"hit your (?P<kind>[\w ]*?)\s*limit", re.I)
RESET_RE = re.compile(
    r"resets\s+(?:(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2}),\s*)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)\s*\((?P<tz>[^)]+)\)",
    re.I,
)
MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def berlin(dt):
    if dt is None:
        return "none (no window on any day)"
    return dt.astimezone(BERLIN).strftime("%Y-%m-%d %H:%M:%S %Z")


def log(msg):
    line = f"[{datetime.now(BERLIN).strftime('%Y-%m-%d %H:%M:%S %Z')}] {msg}"
    print(line, flush=True)
    runner_state.tee("keepalive", line)    # stdout IS the live keepalive.log: the line into app_log too


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


# ---------------------------------------------------------------- transcript

def transcript_path(session_id, conn=None):
    """The session's main transcript file, in the Claude config dir its row names (txsource.local_projects).
    AFCLAUDE_READERS=bridge (txsource.py): the local mirror of the host's file, brought up to date by this call;
    a bridge failure raises (D-235). `conn`: the database whose row counts (default: this process's)."""
    if txsource.bridge_on():
        return txsource.session_transcript(session_id, conn)
    hits = txsource.local_mains(session_id, PROJECTS_DIR, conn)
    return hits[0] if hits else None


def transcript_place(session_id):
    """transcript_path for a caller that needs only where the file is, not its content: bridge mode fetches nothing."""
    if txsource.bridge_on():
        rel = txsource.session_main(session_id)
        return txsource.mirror_path(rel) if rel else None
    return transcript_path(session_id)


def subagent_files(path, content=False):
    """The subagent transcripts of the session whose main transcript is `path` (bridge mode: mirror stubs
    with the host's mtime, or full copies for content=True)."""
    if txsource.bridge_on():
        return txsource.subagent_files(path, content)
    return glob.glob(os.path.join(path[:-len(".jsonl")], "subagents", "*.jsonl"))


def file_mtime(path):
    """os.path.getmtime of a transcript, current: a mirrored main transcript is brought up to date first
    (bridge mode; a subagent file's mtime is the one subagent_files() just set)."""
    if txsource.bridge_on():
        path = txsource.refresh_path(path, main_only=True, host_projects=PROJECTS_DIR)
    else:
        path = txsource.local_path(path, PROJECTS_DIR)
    return os.path.getmtime(path)


def refresh(path):
    """A reader of the transcript `path` that opens it itself calls this first and opens the path it returns
    (bridge mode: the mirror is brought up to date and its path returned; `path` may be the host's form, as
    the DB stores it. Otherwise the file itself: txsource.local_path)."""
    if txsource.bridge_on():
        return txsource.refresh_path(path, host_projects=PROJECTS_DIR)
    return txsource.local_path(path, PROJECTS_DIR)


def refresh_listed(path):
    """refresh() for a pass over many transcripts: one listing instead of a bridge call per file, at most a second old
    (txsource.refresh_listed); a file that is gone raises FileNotFoundError."""
    return txsource.refresh_listed(path, host_projects=PROJECTS_DIR) if txsource.bridge_on() else refresh(path)


def file_size(path):
    """os.path.getsize of a transcript, current (a mirrored one is brought up to date first: bridge mode)."""
    return os.path.getsize(refresh(path))


def registry_files():
    """The files (<pid>.json) of the running-session registry: SESSIONS_DIR's and those of the other config dirs that
    session rows name, or (bridge mode) their current local copy."""
    if txsource.bridge_on():
        return glob.glob(os.path.join(txsource.sessions_dir(), "*.json"))
    return txsource.local_registry(SESSIONS_DIR)


def iter_entries(path):
    path = refresh(path)
    with open(path, errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue  # a line still being written


def message_text(entry):
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content
                        if isinstance(c, dict) and c.get("type") == "text")
    return ""


def last_message(path):
    """Last user/assistant entry. Metadata lines (system, last-prompt,
    cost-state, atis-latch, ...) routinely FOLLOW a limit notice, so the
    literal last line is not good enough."""
    last = None
    for e in iter_entries(path):
        if e.get("type") in ("user", "assistant") and not e.get("isSidechain"):
            last = e
    return last


def transcript_only(e):
    """A user entry Claude Code writes to the transcript without starting a turn (queueTranscriptOnly:
    e.g. a background subagent's completion notice after its hand-back was already delivered as a
    peer message; the model reads it in its next turn). It neither starts nor ends a turn."""
    return e.get("type") == "user" and bool(e.get("queueTranscriptOnly"))


def last_turn_message(path):
    """last_message without transcript-only entries (transcript_only): the entry that says whether a
    turn is running. 12.11.: such a notice after the session's last end_turn read as a turn running
    for 14 min, so a mid-run /clear failed as turn-busy and paused automation."""
    last = None
    for e in iter_entries(path):
        if e.get("type") in ("user", "assistant") and not e.get("isSidechain") and not transcript_only(e):
            last = e
    return last


def stall_info(entry):
    """Return a dict if `entry` is a synthetic usage-limit notice, else None."""
    if not entry or entry.get("type") != "assistant":
        return None
    msg = entry.get("message") or {}
    if msg.get("model") != "<synthetic>":
        return None
    text = message_text(entry)
    m = LIMIT_TEXT_RE.search(text)
    if not (entry.get("error") == "rate_limit" or m):
        return None
    kind_word = (m.group("kind") if m else "").lower()
    kind = "weekly" if "week" in kind_word else "session" if "session" in kind_word else kind_word or "unknown"
    ts = parse_ts(entry.get("timestamp"))
    return {
        "uuid": entry.get("uuid"),
        "timestamp": ts,
        "text": text,
        "kind": kind,
        "reset_from_text": parse_reset_text(text, ts or datetime.now(UTC)),
    }


def parse_reset_text(text, ref):
    """'resets 5pm (UTC)', 'resets 9:30am (UTC)', 'resets Oct 1, 4:59pm (UTC)'.
    Without a date: the first such clock time AFTER `ref` (the notice's own
    timestamp, not "now", so a watcher started late still gets it right)."""
    m = RESET_RE.search(text or "")
    if not m:
        return None
    tzname = m.group("tz").strip()
    try:
        tz = UTC if tzname.upper() == "UTC" else ZoneInfo(tzname)
    except Exception:
        return None
    h = int(m.group("h")) % 12 + (12 if m.group("ap").lower() == "pm" else 0)
    mi = int(m.group("m") or 0)
    ref_local = ref.astimezone(tz)
    if m.group("mon"):
        mon = MONTHS.get(m.group("mon").lower())
        if not mon:
            return None
        cand = datetime(ref_local.year, mon, int(m.group("day")), h, mi, tzinfo=tz)
        if cand < ref_local - timedelta(days=180):   # year wrap
            cand = cand.replace(year=cand.year + 1)
        return cand.astimezone(UTC)
    cand = ref_local.replace(hour=h, minute=mi, second=0, microsecond=0)
    if cand <= ref_local:
        cand += timedelta(days=1)
    return cand.astimezone(UTC)


# ---------------------------------------------------------------- window
# All window code is schedule.py (design §6): the per-weekday windows of the window_days setting
# in window_tz, each N whole session windows (also on the DST nights, D-148); the session-window
# starts (D-202/D-203), the start due for a cron run (due_session_start), the postponement deadline
# and the dedup key per start (start_key). It reads the settings on every call.


# ---------------------------------------------------------------- usage

_CACHE_ERROR = None   # why the last read_usage_cache() failed (usage_cache_checked raises it)


def read_usage_cache():
    """Parse ~/.claude.json cachedUsageUtilization -> dict or None (no cache, or the read failed:
    the file, the bridge, a timeout, bad JSON; the read-only views use this). A meter without a percentage reads
    as 0 and says so (percent_missing: the sprint job refuses it)."""
    global _CACHE_ERROR
    _CACHE_ERROR = None
    try:
        if host.in_container():
            c = host.usage_cache()
        else:
            with open(CLAUDE_JSON) as fh:
                c = json.load(fh).get("cachedUsageUtilization") or {}
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:
        _CACHE_ERROR = e
        return None
    if not c.get("fetchedAtMs"):
        return None
    out = {"fetched_at": datetime.fromtimestamp(c["fetchedAtMs"] / 1000, UTC)}
    for lim in (c.get("utilization") or {}).get("limits") or []:
        key = {"session": "session", "weekly_all": "weekly"}.get(lim.get("kind"))
        if key:
            out[key] = {"percent": float(lim.get("percent") or 0),
                        "resets_at": parse_ts(lim.get("resets_at")),
                        **({"percent_missing": True} if lim.get("percent") is None else {})}
    util = (c.get("utilization") or {})
    for key, src in (("session", "five_hour"), ("weekly", "seven_day")):
        if key not in out and util.get(src):
            out[key] = {"percent": float(util[src].get("utilization") or 0),
                        "resets_at": parse_ts(util[src].get("resets_at")),
                        **({"percent_missing": True} if util[src].get("utilization") is None else {})}
    return out


def usage_cache_checked():
    """read_usage_cache() for the runners' decision paths: a read that failed raises (an error
    there, never "no cache", D-234/D-235); no cache at all is still None."""
    u = read_usage_cache()
    if u is None and _CACHE_ERROR is not None:
        raise _CACHE_ERROR
    return u


def refresh_usage(cwd=None):
    """`claude -p /usage` is a local slash command (no model call); it prints
    fresh numbers and rewrites the ~/.claude.json cache. Run it scrubbed, with
    no session persistence so it leaves no transcript behind."""
    try:
        r = host.run_on_host(["claude", "-p", "--no-session-persistence", "--permission-mode", "dontAsk", "/usage"],
                             cwd=cwd or host.repo_dir(), env=SCRUBBED_ENV, timeout=120)
        err = (r.stderr or "").strip()
        return r.returncode, r.stdout + (("\n" + err) if err else "")   # stderr too: a login error is printed there
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


# A minimal real model request (Haiku, no tools, no session file). Its argv must stay one of the
# shapes docker/host_exec.py whitelists for `claude -p --model haiku` (prompt on stdin).
POKE_ARGV = ["claude", "-p", "--model", "haiku", "--no-session-persistence", "--output-format", "json",
             "--tools=", "--strict-mcp-config", "--permission-mode", "dontAsk", "--disable-slash-commands"]
POKE_PROMPT = "Reply with the single word OK."
LAST_REFRESH = {}   # the latest refresh_usage_checked() result (for log lines and alerts)


def _load_usage_state():
    return runner_state.load("keepalive.usage_refresh", USAGE_STATE_FILE)   # the DB (D-161)


def _save_usage_state(d):
    if not runner_state.save("keepalive.usage_refresh", d, USAGE_STATE_FILE):
        log("usage state not saved (recorded in data/ALERTS.fallback.md)")


def auth_expired(source, found, now=None):
    """D-320: the Claude login is expired (claude_auth.detect found `found` in a call of `source`): the state
    the quickview shows until a later call authenticates. In the keepalive's state doc (USAGE_STATE_FILE)."""
    return claude_auth.record_expired(source, found, USAGE_STATE_FILE, now)


def auth_ok(source, now=None):
    """D-320: a Claude call authenticated: clears the "login expired" state, if it was set."""
    if claude_auth.record_ok(source, USAGE_STATE_FILE, now):
        log(f"Claude login works again ({source}): the 'login expired' state is cleared")


def call_usage(kind, at, out):
    """The record of one transcript-less request of AFClaude (`claude -p --output-format json`'s object `out`,
    None when it printed no JSON): its usage and model for the sampler's split (usage_split.call_record, §3.2),
    or an "unlogged" one when the output can't be costed."""
    import usage_split
    return usage_split.call_record(kind, at, out if isinstance(out, dict) else {})


POKES_KEPT = 20


def record_poke(at, out, kind="token_refresh"):
    """A token-refresh request's (or a models.py probe's) call record (call_usage) in the usage state's "pokes" (the last POKES_KEPT),
    read back by auto_calls_pending. The state is re-read first: the throttle write before the request and
    other callers' writes stay."""
    st = _load_usage_state()
    st["pokes"] = ((st.get("pokes") or []) + [call_usage(kind, at, out)])[-POKES_KEPT:]
    _save_usage_state(st)


PING_SENDING_STALE = timedelta(minutes=30)    # a ping still "sending" this long after its start is lost (listed unlogged)


def auto_calls_pending(seen):
    """AFClaude's own requests without a transcript the sampler has not consumed yet: the window-start pings
    and the token-refresh requests, as [(id, usage_split call record)]. By identity, not by time (usage
    split §3.2): `seen` is the set of ids already consumed. A ping still "sending" (its record is stored
    right after the request) waits; one without a call record once finished (a failed request, a timeout,
    one from before this record) or lost (sending for PING_SENDING_STALE) is an "unlogged" record. A state
    that can't be read raises."""
    now = datetime.now(UTC)
    out = []
    for key, rec in (load_state().get("window_pings") or {}).items():
        if not isinstance(rec, dict) or f"ping:{key}" in seen:
            continue
        if rec.get("call"):
            out.append((f"ping:{key}", rec["call"]))
        elif rec.get("status") != "sending" or now - (usage_stale.ts(rec.get("at")) or now) > PING_SENDING_STALE:
            out.append((f"ping:{key}", {"kind": "window_ping", "at": rec.get("at"), "unlogged": True}))
    for rec in _load_usage_state().get("pokes") or []:
        if isinstance(rec, dict) and f"poke:{rec.get('at')}" not in seen:
            out.append((f"poke:{rec.get('at')}", rec))
    return out


def poke_auth(cwd=None, now=None, verdict=None):
    """One minimal real model request, to renew the OAuth access token. `-p /usage` is a local
    command: on 03./04.10.2026 it printed only the cost summary and refreshed nothing for
    34 h, until the first real request renewed the token (see usage_stale.py). Throttled to
    one per POKE_MIN_INTERVAL across all callers (POKE_EXPIRED_INTERVAL while the login is known to be
    expired, so a re-login is noticed soon). A request refused for an expired login is recorded as the
    "login expired" state, one that authenticated clears it (D-320); `verdict` (a dict, optional) gets
    "found": the CLI's login-error message. -> short result text."""
    now = now or datetime.now(UTC)
    st = _load_usage_state()
    last = usage_stale.ts(st.get("poke_at"))
    interval = POKE_EXPIRED_INTERVAL - POKE_SLACK if claude_auth.is_expired(USAGE_STATE_FILE, claude_auth.DEFAULT) else POKE_MIN_INTERVAL
    if last and timedelta(0) <= now - last < interval:
        _await_poke(st)
        return f"skipped (last token-refresh request {berlin(last)})"
    st["poke_at"] = now.isoformat()
    _save_usage_state(st)
    try:
        r = host.run_on_host(POKE_ARGV, input=POKE_PROMPT, cwd=cwd or host.repo_dir(), env=SCRUBBED_ENV, timeout=180)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        record_poke(now, None)      # it may have been sent: the split lists it as unlogged
        res = f"failed: {type(e).__name__}: {e}"[:200]
        login_probe_failed(claude_auth.DEFAULT, res, now)
        _poke_done(now)
        return res
    found = claude_auth.detect(r.returncode, r.stdout or "", r.stderr or "")
    try:
        o = json.loads(r.stdout or "{}")
        res = f"is_error={o.get('is_error')} result={str(o.get('result'))[:120]!r}"
    except ValueError:
        o = None
        res = f"output {(r.stdout or r.stderr or '').strip()[:120]!r}"
    record_poke(now, o)
    if found:
        auth_expired("token-refresh request", found, now)
        if verdict is not None:
            verdict["found"] = found
    elif (claude_auth.succeeded(r.returncode, r.stdout or "")
          or claude_auth.usage_limited(r.returncode, r.stdout or "", r.stderr or "")):     # turned away, but signed in
        auth_ok("token-refresh request", now)
    else:
        login_probe_failed(claude_auth.DEFAULT, f"rc={r.returncode} {res}", now)
    _poke_done(now)
    return f"rc={r.returncode} {res}"


def _poke_done(at):
    """The token-refresh request of `at` has ended and what it says about the login is stored (_await_poke)."""
    st = _load_usage_state()
    st["poke_done"] = at.isoformat()
    _save_usage_state(st)


def _await_poke(st):
    """Another process (the sampler and a window start run in the same second) is making the request `st` names: wait
    until its verdict is stored, at most as long as the request may take. Without it an expired login reads as any
    other failed usage reading and pauses."""
    at = usage_stale.ts(st["poke_at"])
    while st.get("poke_at") != st.get("poke_done") and timedelta(0) <= _now() - at < POKE_TIMEOUT_WAIT:
        time.sleep(POKE_POLL)
        st = _load_usage_state()


def login_probe_failed(place, said, now=None):
    """A call that should show whether `place`'s expired login works again failed for something else (`said`): that holds
    what needs Claude, so after PROBE_FAILS_MAX in a row the owner hears what really fails, once. No pause: the hold is
    one already, and the next probe that works ends it. Nothing while the login is not expired."""
    import failstop
    if claude_auth.note_probed(place, USAGE_STATE_FILE, now) == claude_auth.PROBE_FAILS_MAX:
        failstop.fail("keepalive", LOGIN_PROBE_FAILS, f"{claude_auth.PROBE_FAILS_MAX} test calls in a row failed, and not for "
                      f"the sign-in. The last one: {said}. Until one works, or a session answers, what needs Claude waits.",
                      log=log, alert=alert, pause=False)


def _refreshed(u, before, now):
    """/usage did its job: the cache's fetch time moved on, or it is very young (claude does not
    rewrite a cache younger than 60 s, so 'unchanged' alone is no failure)."""
    if not u:
        return False
    f = u["fetched_at"]
    return (before is not None and f > before) or timedelta(0) <= now - f <= REFRESH_OK_AGE


def refresh_usage_checked(cwd=None, now=None):
    """The ONE usage refresh with retry, used by the sampler and the watcher / window-start paths:
    /usage; if the cache did not refresh, one cheap real request (poke_auth: renews an expired
    OAuth token) and /usage again. This one retry is DELIBERATE (D-235 allows deliberate,
    documented retries; task-manager decision 14.10.): `-p /usage` alone does not renew an expired
    token (the 03./04.10. incident, usage_stale.py). If it still did not refresh, the callers treat
    it as an error (fresh_usage: fail_stop), never a second silent retry. If the failure is an expired
    login (the request or /usage printed the CLI's authentication error), `auth` carries its message
    and the callers fail with claude_auth.SUBJECT (D-320). -> dict rc, out (last /usage output), usage
    (cache after, or None), ok (refreshed), retried, poke (poke_auth result or None), auth (the CLI's
    login-error message or None)."""
    now = now or datetime.now(UTC)
    before = (read_usage_cache() or {}).get("fetched_at")
    rc, out = refresh_usage(cwd)
    u = read_usage_cache()
    res = {"rc": rc, "out": out, "usage": u, "ok": _refreshed(u, before, now), "retried": False, "poke": None,
           "auth": claude_auth.detect(rc, out, local=True)}
    if not res["ok"]:
        log(f"/usage did not refresh the cache (rc={rc}, cache from "
            f"{berlin(u['fetched_at']) if u else 'n/a'}): {out.strip()[:120]!r}; trying a token-refresh request")
        verdict = {}
        res["poke"] = poke_auth(cwd, now, verdict)
        found = verdict.get("found")
        res["retried"] = True
        log(f"token-refresh request: {res['poke']}")
        rc, out = refresh_usage(cwd)
        u = read_usage_cache()
        res.update(rc=rc, out=out, usage=u, ok=_refreshed(u, before, max(now, datetime.now(UTC))))
        res["auth"] = found or claude_auth.detect(rc, out, local=True)   # the latest verdicts only
    if res["ok"]:
        res["auth"] = None
        rec = claude_auth.places(claude_auth.state(USAGE_STATE_FILE)).get(claude_auth.DEFAULT) or {}
        if parse_ts(rec.get("last")) is None or u["fetched_at"] > parse_ts(rec["last"]):
            auth_ok("/usage", now)          # a young cache from before the login expired proves nothing
    elif not res["auth"] and (res["poke"] or "").startswith("skipped"):
        res["auth"] = claude_auth.state(USAGE_STATE_FILE).get("found") if claude_auth.is_expired(USAGE_STATE_FILE, claude_auth.DEFAULT) \
            else None   # the request is throttled: the last one's verdict still stands
    if res["auth"]:
        auth_expired("usage read", res["auth"], now)
    LAST_REFRESH.clear()
    LAST_REFRESH.update(res, at=now)
    return res


USAGE_FAILED = "usage reading failed: /usage did not refresh the usage cache"


def usage_failure_subject(r):
    """The fail-stop subject of a failed usage refresh `r`: the plain login message when the Claude login
    expired (D-320; fail_stop then waits instead of pausing, D-685), else USAGE_FAILED."""
    return claude_auth.SUBJECT if r.get("auth") else USAGE_FAILED


def usage_waits_login():
    """The usage refresh that just failed in this process (fresh_usage: None) failed for an expired login, and that
    is stored: the caller waits for the sign-in (D-685). Any other failed reading is an error as before."""
    return bool(LAST_REFRESH.get("auth")) and claude_auth.is_expired(USAGE_STATE_FILE)


def usage_failure_detail(r):
    """The alert text of a failed usage refresh (refresh_usage_checked's result `r`)."""
    cache = (r.get("usage") or read_usage_cache() or {}).get("fetched_at")
    generic = (f"`claude -p /usage` did not refresh ~/.claude.json (cache from {berlin(cache) if cache else 'n/a'}), "
               f"also not after a token-refresh request ({r.get('poke') or 'not tried'}); rc={r.get('rc')}. Last "
               f"/usage output: {(r.get('out') or '').strip()[:300]!r}.")
    if r.get("auth"):
        return f"{claude_auth.failure_detail(r['auth'])} {generic}"
    return generic + " A real Claude request (or `claude /login`) on the host usually fixes it."


def fresh_usage(now, force=False, display=False):
    """The usage cache, refreshed first if forced or older than USAGE_MAX_AGE. A refresh that
    fails (also after refresh_usage_checked's one token-refresh retry) is an error (D-234/D-235):
    fail_stop (alert, automation paused) and None; the caller starts nothing. display=True (a
    read-only view: --decide, usage_report.py) never pauses: it only logs the error and
    returns None."""
    u = read_usage_cache()
    if force or not u or now - u["fetched_at"] > USAGE_MAX_AGE:
        r = refresh_usage_checked(now=now)
        u = r["usage"]
        if not u or now - u["fetched_at"] > USAGE_MAX_AGE:
            if display:
                log(f"ERROR (display only, not paused): {usage_failure_subject(r)}: {usage_failure_detail(r)}")
            else:
                fail_stop(usage_failure_subject(r), usage_failure_detail(r))
            return None
    return u


# ---------------------------------------------------------------- budget rule

def project_weekly(pct, resets_at, now, until=None):
    """The weekly % at `until` (default the weekly reset) if the week goes on as it did since its start."""
    week_start = resets_at - WEEK
    elapsed = max(now - week_start, MIN_ELAPSED)
    remaining = max((until or resets_at) - now, timedelta(0))
    return pct + pct * (remaining / elapsed)


def _budget_model():
    """pacing.py (forecast-driven pacing) unless the usage_model setting is "linear"."""
    if afclaude_config.usage_model() == "linear":
        return None
    import pacing
    return pacing


def _ratio_text(extra, ratio):
    return f" ≈ {extra / ratio:.0f}% of a session window" if ratio and extra is not None else ""


BUDGET_ADVICE = "; check usage_report.py / keepalive.py --decide and stop before exceeding it"


def budget_eval(usage, now, display=False):
    """THE budget evaluation every caller uses (watcher, window-start, last mile, deferred
    window-start, --decide, --work-on, the dispatcher gate, the quickview), so they all show
    the same number. -> dict(go, reason, headroom, text, postpone, recheck_at, last_mile,
    session_cap). Model: afclaude_config.usage_model(). A failure of pacing.py is an error
    (D-234/D-235): fail_stop (alert, automation paused) and a HOLD (failed_eval, mode "failed"),
    no fallback to another rule. display=True (the quickview, --decide): the same HOLD with the
    error in it, but never a pause (a display path never pauses; the runners that hit the same
    failure do)."""
    try:
        m = _budget_model()
        if m:
            d = m.decide(usage, now)
            pct = ((usage or {}).get("weekly") or {}).get("percent")
            text = m.budget_text(d, pct)
            if d["headroom"] is not None:
                text += BUDGET_ADVICE
            return dict(d, text=text, last_mile=d.get("mode") == "last_mile")
        return linear_eval(usage, now)
    except Exception as e:   # noqa: BLE001 - any model failure: an error, nothing starts
        if not display:
            fail_stop("budget model failed", f"{type(e).__name__}: {e}"[:500])
        return failed_eval(f"{type(e).__name__}: {e}")


def failed_eval(why):
    """The decision after a budget-model failure: HOLD, nothing runs (D-234/D-235)."""
    return {"go": False, "reason": f"HOLD: budget model failed ({why})"[:300], "headroom": None,
            "text": "budget for this run: none (budget model failed)", "postpone": False, "recheck_at": None,
            "last_mile": False, "session_cap": 85.0, "mode": "failed"}


def budget_decision(usage, now):
    """-> (go: bool, reason: str), from budget_eval()."""
    d = budget_eval(usage, now)
    return d["go"], d["reason"]


def budget_headroom(usage, now):
    """How much more weekly % this run may use -> (extra_weekly_pct | None, text), from
    budget_eval(): the same number as in the decision reason."""
    d = budget_eval(usage, now)
    return d["headroom"], d["text"]


def _limit_ratio():
    try:
        import limit_ratio
        r = limit_ratio.compute(limit_ratio.load_samples(limit_ratio.SAMPLES), now=datetime.now(UTC))
        return limit_ratio.preferred_ratio(r).get("value")   # per-window estimate when available
    except Exception:   # noqa: BLE001 - the ratio text is advisory
        return None


def linear_eval(usage, now, reason_suffix=""):
    go, reason = linear_budget_decision(usage, now)
    extra, text = linear_budget_headroom(usage, now)
    if extra is not None:
        reason += f"; budget for this run +{extra:.1f}%"
        text += _ratio_text(extra, _limit_ratio()) + BUDGET_ADVICE
    lm = in_last_mile(now, usage or {"weekly": {}})
    reset = ((usage or {}).get("weekly") or {}).get("resets_at")
    A = week_aim(reset, now) if reset else None
    return {"go": go, "reason": reason + reason_suffix, "headroom": extra, "text": text, "postpone": False,
            "recheck_at": None, "last_mile": lm, "session_cap": 100.0 if lm else 85.0, "mode": "linear",
            **({"top": A.top, "phase": A.phase, "goal": A.goal, "reserve_pct": A.reserve_pct} if A and A.active else {})}


def week_aim(resets_at, now):
    """What the week is paced toward at `now` (week_goal.Aim; D-681): the stored goal's time and top, else the weekly
    reset and the week target. The callers of the last-stretch code below keep passing the weekly reset; what is
    counted back from the end of the week resolves it here."""
    return afclaude_config.week_aim(resets_at, now, _fillup_ratio)


def week_top(u, now):
    """The weekly % the week of the usage `u` is filled to: week_aim's top, without a reset time the week target."""
    reset = ((u or {}).get("weekly") or {}).get("resets_at")
    return week_aim(reset, now).top if reset else afclaude_config.last_stretch_target()


def sprint_aim(row, r, now):
    """What the sprint `row` fills the week to (week_goal.Aim: top, held): the week target, or the top of a stored week
    goal, whose reserve stops a sprint too (D-683). The week is the one of the reading `r` (sprint.Reading, None: not
    read), else the row's; with neither known a stored goal's own, so that the reserve holds."""
    reset = (r.week_reset if r is not None else None) or parse_ts(row["weekly_reset_at"])
    if reset is None:
        g = afclaude_config.week_goal()
        reset = g.cycle_reset if g is not None else now
    return week_aim(reset, now)


def last_mile_hours(weekly_pct, resets_at=None, now=None):
    """Last-stretch length in hours: the last_mile_hours setting, by default "auto" =
    min(ceil(session windows of quota left), 2) x session length (pacing.py); the quota is less a
    stored week goal's reserve (week_aim at `now`, D-682)."""
    setting = afclaude_config.last_mile_setting()
    if setting != "auto":
        return setting
    import pacing
    if weekly_pct is None:
        return pacing.SESSION_H
    ratio, _ = pacing.ratio_info()
    quota = week_aim(resets_at, now).quota if resets_at and now else 100.0
    return pacing.last_mile_hours(weekly_pct, ratio, "auto", quota)


def last_mile_left(resets_at, now, weekly_pct=None):
    """Time left until the weekly reset (a week goal before it: until the goal, week_aim) if `now` is
    inside the last-mile period, else None."""
    if not resets_at:
        return None
    lm = timedelta(hours=last_mile_hours(weekly_pct, resets_at, now))
    if lm <= timedelta(0):
        return None
    left = week_aim(resets_at, now).aim.astimezone(UTC) - now.astimezone(UTC)   # UTC: DST-safe
    return left if timedelta(0) < left <= lm else None


def in_last_mile(now, usage=None):
    """Last-mile check from given usage or the cached usage (no refresh)."""
    w = (usage or read_usage_cache() or {}).get("weekly") or {}
    return last_mile_left(w.get("resets_at"), now, w.get("percent")) is not None


def linear_settings():
    """The linear rule's settings: (projection threshold %, reset cutoff after the window end)."""
    s = afclaude_config.settings("projection_threshold", "cutoff_after_window_hours")
    return s["projection_threshold"], timedelta(hours=s["cutoff_after_window_hours"])


def linear_budget_headroom(usage, now):
    """Linear rule: how much more weekly % can be used before the projection reaches the
    projection_threshold setting (in the last mile: up to the week target, D-368; a stored week goal:
    projected to the goal, less its reserve, D-681). -> (extra | None, text)."""
    w = (usage or {}).get("weekly") or {}
    if w.get("percent") is None or not w.get("resets_at"):
        return None, "budget unknown"
    pct, reset = float(w["percent"]), w["resets_at"]
    A = week_aim(reset, now)
    if last_mile_left(reset, now, pct) is not None:
        T = A.top
        extra, target = max(T - pct, 0.0), f"{T:g}% (last mile, the week target)"
    else:
        elapsed = max(now - (reset - WEEK), MIN_ELAPSED)
        remaining = max(A.aim - now, timedelta(0))
        thr = linear_settings()[0] - A.reserve_pct
        extra = max(min(thr * elapsed / (elapsed + remaining), A.limit) - pct, 0.0)
        target = f"a projected {thr:.0f}%"
    return extra, f"budget for this run: about +{extra:.1f} weekly % (now {pct:.0f}%) before reaching {target}"


def linear_budget_decision(usage, now):
    """The linear rule (projection < projection_threshold, the reset cutoff window end +
    cutoff_after_window_hours, last mile) -> (go, reason)."""
    if not usage or "weekly" not in usage or not usage["weekly"]["resets_at"]:
        return False, "HOLD: weekly usage unknown (fail-safe)"
    w = usage["weekly"]
    if w["percent"] >= 100 and w["resets_at"] > now:
        return False, f"HOLD: weekly limit exhausted until {berlin(w['resets_at'])}"
    A = week_aim(w["resets_at"], now)
    left = last_mile_left(w["resets_at"], now, w["percent"])
    if left is not None:
        T = A.top
        if w["percent"] >= T:       # D-368: the week is filled to its target
            return False, f"HOLD: last mile, week target reached ({w['percent']:.0f}% >= {T:g}%)"
        # last-mile rule (owner, 30.09.): the remaining quota would expire unused
        return True, (f"CONTINUE: last mile, {A.name} in {int(left.total_seconds() // 3600)}h"
                      f"{int(left.total_seconds() % 3600 // 60):02d}m ({w['percent']:.0f}% used): using the remaining quota")
    if A.active and w["percent"] >= A.top:      # filled up to the reserve (D-683): not past it by the cutoff below either
        return False, f"HOLD: week target reached ({w['percent']:.0f}% >= {A.top:g}%, {A.reserve_pct:g}% kept free)"
    proj = project_weekly(w["percent"], w["resets_at"], now, A.aim)
    base = (f"week {w['percent']:.0f}% used, projected {proj:.0f}% at "
            f"{'the goal' if A.phase == 'before' else 'reset'} {berlin(A.aim)}")
    thr, after = linear_settings()
    thr -= A.reserve_pct
    if proj < thr:
        return True, f"CONTINUE: {base} < {thr:.0f}%"
    win = schedule.current_or_next(now)
    cutoff = (win.end if win else now) + after
    if w["resets_at"] <= cutoff:
        return True, f"CONTINUE: {base} >= {thr:.0f}%, but weekly reset <= {berlin(cutoff)}"
    return False, f"HOLD: {base} >= {thr:.0f}% and weekly reset after {berlin(cutoff)}"


# ---------------------------------------------------------------- session / firing

def agent_entries(session_id):
    """All `claude agents` rows for this session (a session can show up twice,
    e.g. a dead bg row plus a live interactive one). A failure (timeout, bridge, exit code,
    bad JSON) raises (OSError / TimeoutExpired / ValueError): an empty list would read as
    "nothing holds the session" and a resume could fork it (D-234/D-235)."""
    r = host.run_on_host(["claude", "agents", "--json", "--all"], timeout=60, env=SCRUBBED_ENV)
    if r.returncode != 0:
        raise OSError(f"`claude agents` failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    return [a for a in json.loads(r.stdout or "[]") if a.get("sessionId") == session_id]


class NoTmuxName(LookupError):
    """A session has no driven_sessions row naming its tmux session (D-235: never a ka- guess)."""


def tmux_name(session_id):
    """The tmux session name stored in the session's driven_sessions row (phase 3b S2, D-147: the
    launchers store it before ka_resume.sh runs, claim_tmux; a task-manager's row comes from 3b
    S1). No row or no name: NoTmuxName, never a name computed from the id."""
    import store
    conn = store.connect()
    try:
        row = store.get_driven_session(conn, session_id)
    finally:
        conn.close()
    if row is None or not row.get("tmux"):
        raise NoTmuxName(f"session {session_id[:8]} has no driven_sessions row with its tmux name "
                         "(a launcher stores it before the launch; a task-manager's comes from its project)")
    return row["tmux"]


def tmux_label(session_id):
    """tmux_name() for a message text only: the stored name, or a note that there is none."""
    try:
        return tmux_name(session_id)
    except NoTmuxName:
        return "no stored tmux name"


def tmux_has(name):
    """True if the tmux session `name` runs on the host. tmux exits 1 when it doesn't (or no tmux
    server runs); anything else (the bridge failed, a denied name) raises (D-235)."""
    r = host.run_on_host(["tmux", "has-session", "-t", "=" + name], timeout=30)
    if r.returncode not in (0, 1):
        raise OSError(f"tmux has-session {name} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    return r.returncode == 0


def tmux_alive(session_id, name=None):
    """True if the session's tmux session (`name`, else its stored name) runs."""
    return tmux_has(name or tmux_name(session_id))


def tmux_pids(session_id, name=None):
    """Pane pids of our own tmux session (`name`, else the session's stored name; empty if none).
    A failed host call raises (preflight() refuses then)."""
    r = host.run_on_host(["tmux", "list-panes", "-s", "-t", "=" + (name or tmux_name(session_id)), "-F",
                          "#{pane_pid}"], timeout=30)
    return {int(x) for x in r.stdout.split() if x.isdigit()} if r.returncode == 0 else set()


def _live_holder(conn, name, session_id):
    """(session_id, kind) of another session's live driven_sessions row named `name`, or None."""
    r = conn.execute("SELECT session_id, kind FROM driven_sessions WHERE tmux=? AND ended_at IS NULL "
                     "AND session_id<>? ORDER BY session_id", (name, session_id)).fetchone()
    return (str(r[0]), str(r[1])) if r else None


def claim_tmux(session_id, kind, project=None, title=None, arm=True, actor=None, conn=None):
    """The tmux name a launcher starts or continues `session_id` under, stored in its
    driven_sessions row before ka_resume.sh runs (phase 3b S2, D-147; names.py). A live row keeps
    its name; a task-manager's row is never made here (3b S1). Otherwise names.tmux_name(kind, ...)
    with a suffix only when the name is taken: by another session's live row, or by a running tmux
    session. A live review / stall / request row of another session whose tmux session is gone is
    ended first (its name is free). arm False (a dry run): the name only, nothing written.
    `conn`: the caller's connection (the dispatcher's), else one of its own.
    -> the name. A tmux or DB failure raises (D-235)."""
    import actions
    import names
    import store
    actor = actor or identity.runner_actor("keepalive")
    own = conn is None
    conn = store.connect() if own else conn
    try:
        row = store.get_driven_session(conn, session_id)
        if row is not None and row["kind"] not in names.KINDS:
            raise ValueError(f"session {session_id[:8]} has a driven_sessions row of kind {row['kind']!r}: "
                             "not one AFClaude launches")
        if row is not None and row.get("tmux") and (row["ended_at"] is None or row["kind"] == "task-manager"):
            name = row["tmux"]
        elif kind == "task-manager" or (row is not None and row["kind"] == "task-manager"):
            raise NoTmuxName(f"task-manager {session_id[:8]} has no stored tmux name (its row comes from "
                             "its project, 3b S1)")
        else:
            name = _free_tmux(conn, session_id, row["kind"] if row else kind, project, title, arm, actor)
        if arm and (row is None or row["tmux"] != name or row["ended_at"] is not None):
            params = {"session_id": session_id, "tmux": name}
            if row is None:
                params["kind"] = kind
            elif row["ended_at"] is not None:
                params["live"] = True
            actions.perform(conn, "driven.set", params, actor=actor, via="runner")
        return name
    finally:
        if own:
            conn.close()


def _free_tmux(conn, session_id, kind, project, title, arm, actor):
    """claim_tmux's new name: the first of names.tmux_name's candidates no other live row holds
    and no running tmux session has."""
    import actions
    import names
    import store
    taken = set()
    while True:
        name = names.tmux_name(kind, project=project, title=title, sid=session_id, taken=taken)
        holder = _live_holder(conn, name, session_id)
        if not tmux_has(name):
            if holder is None:
                return name
            if holder[1] != "task-manager":      # its tmux session is gone: the row ends, the name is free
                if arm:
                    actions.perform(conn, "driven.set", {"session_id": holder[0], "ended_at": store.now_iso()},
                                    actor=actor, via="runner")
                log(f"tmux {name}: the row of {holder[0][:8]} ({holder[1]}) ended, its tmux session is gone")
                return name
        taken.add(name)


def rename_tmux(old, new, actor=None, via="cli"):
    """Rename the live tmux session `old` to `new` and its driven_sessions row with it (D-281: the
    task-manager's ka-<id8> once, after 3b S2; docs/phase3b_plan.md §3.3, rollback §3.4). Only
    at a quiet moment: refused while a terminal is attached to it or a start, compaction or inbox
    delivery holds the session's lock. The row update failing renames the tmux session back.
    -> the session id. Any problem raises."""
    import actions
    import identity
    import names
    import store
    for n in (old, new):
        if not names.TMUX_RE.match(n or ""):
            raise ValueError(f"{n!r} is not a tmux name (afc-<[a-z0-9-], at most 36>)")
    if old == new:
        raise ValueError("the new name is the old one")
    conn = store.connect()
    lock = None
    try:
        actor = actor or identity.cli_identity(conn).actor
        rows = [r for r in store.driven_sessions(conn, include_ended=False) if r["tmux"] == old]
        if len(rows) != 1:
            raise ValueError(f"{len(rows)} live driven_sessions rows are named {old} (need exactly one)")
        sid = rows[0]["session_id"]
        holder = _live_holder(conn, new, sid)
        if holder:
            raise ValueError(f"{new} is the live name of {holder[0][:8]} ({holder[1]})")
        if not tmux_has(old):
            raise ValueError(f"no tmux session {old} runs")
        if tmux_has(new):
            raise ValueError(f"a tmux session {new} already runs")
        r = host.run_on_host(["tmux", "list-clients", "-t", "=" + old, "-F", "#{client_activity}"], timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f"tmux list-clients {old} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
        if r.stdout.split():
            raise ValueError(f"a terminal is attached to {old}: rename it at a quiet moment")
        lock = session_lock(sid)
        if lock is None:
            raise ValueError(f"{sid[:8]} is busy (a start, compaction or inbox delivery holds its lock)")
        r = host.run_on_host(["tmux", "rename-session", "-t", "=" + old, new], timeout=30)
        # tmux can rename successfully and still exit 1 with "no current client" (no terminal
        # attached, e.g. a forced-command / cron run); rc alone lies, so success is decided
        # from tmux's own state (incident 2026-10-22 05:16).
        if not (tmux_has(new) and not tmux_has(old)):
            raise RuntimeError(f"tmux rename-session {old} {new} failed rc={r.returncode}: "
                               f"{(r.stderr or '').strip()[:200]}")
        if r.returncode != 0:
            log(f"tmux rename-session {old} {new}: rc={r.returncode} "
                f"({(r.stderr or '').strip()[:200]!r}) but verified renamed")
        try:
            actions.perform(conn, "driven.set", {"session_id": sid, "tmux": new}, actor=actor, via=via)
        except Exception as e:
            back = host.run_on_host(["tmux", "rename-session", "-t", "=" + new, old], timeout=30)
            if tmux_has(old) and not tmux_has(new):
                raise RuntimeError(f"the row of {sid[:8]} was not renamed ({type(e).__name__}: {e}); tmux "
                                   f"renamed back to {old}: rc={back.returncode}") from e
            raise RuntimeError(f"the row of {sid[:8]} was not renamed ({type(e).__name__}: {e}); tmux "
                               f"rename-back to {old} ALSO failed rc={back.returncode}: "
                               f"{(back.stderr or '').strip()[:200]}") from e
        log(f"tmux {old} renamed to {new} (session {sid[:8]}, row updated)")
        return sid
    finally:
        release_lock(lock)
        conn.close()


def pid_alive(pid):
    if host.in_container():   # the container's /proc is not the host's
        return bool(pid) and host.proc_info(pid) is not None
    return bool(pid) and os.path.exists(os.path.join(PROC_DIR, str(pid)))


ARCHIVED_MARK = "this session was ended or archived from another device"
RC_HELD = "held by a `claude rc` server"
RC_LIVE = f"{RC_HELD} thread"                                  # a live holder (pid): the dispatcher messages it
RC_EXITED = f"{RC_HELD}: rc-server/SDK-hosted thread (idle"    # no live holder: only an app message re-serves it
OTHER_HELD = "held by another live process"


def proc_argv(pid):
    if host.in_container():   # argv of claude / keepalive.py processes only
        return list((host.proc_info(pid) or {}).get("argv") or [])
    try:
        with open(os.path.join(PROC_DIR, str(int(pid)), "cmdline"), "rb") as fh:
            return [a.decode(errors="replace") for a in fh.read().split(b"\0") if a]
    except (OSError, ValueError):
        return []


def _proc_stat(pid):
    """Fields after the `(comm)` of /proc/<pid>/stat: [0]=state, [1]=ppid, [19]=starttime."""
    try:
        with open(os.path.join(PROC_DIR, str(int(pid)), "stat")) as fh:
            return fh.read().rsplit(")", 1)[1].split()
    except (OSError, ValueError, IndexError):
        return []


def proc_ppid(pid):
    if host.in_container():
        return (host.proc_info(pid) or {}).get("ppid")
    try:
        return int(_proc_stat(pid)[1])
    except (ValueError, IndexError):
        return None


def proc_starttime(pid):
    if host.in_container():
        return (host.proc_info(pid) or {}).get("start")
    try:
        return _proc_stat(pid)[19]
    except IndexError:
        return None


def session_entry(pid):
    """The ~/.claude/sessions/<pid>.json registry entry of a process, or {}. A registry that can't be looked up raises."""
    files = {os.path.basename(p): p for p in registry_files()}
    try:
        path = files.get(f"{int(pid)}.json")
        if path is None:
            return {}
        with open(path) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def registry_holders(session_id):
    """Live pids whose ~/.claude/sessions/<pid>.json holds `session_id`. This sees
    holders `claude agents --json` may not list."""
    return {pid for pid, _entry in _registry_entries(session_id)}


def registry_bridge_id(session_id):
    """The Remote Control id (`bridgeSessionId`, the id in the claude.ai/code link) of the live process holding
    `session_id`, from its registry file; None where there is none: not connected (yet), or two holders that
    name different ones. Unchecked: actions.driven_link has the pattern."""
    ids = {d["bridgeSessionId"] for _pid, d in _registry_entries(session_id)
           if isinstance(d.get("bridgeSessionId"), str) and d["bridgeSessionId"]}
    return ids.pop() if len(ids) == 1 else None


def _registry_entries(session_id):
    """(pid, content) of the registry files of `session_id` whose process lives. An entry whose procStart does
    not match the live process's start time is a stale file of a reused pid."""
    for path in registry_files():
        try:
            with open(path) as fh:
                d = json.load(fh)
            pid = int(d.get("pid") or os.path.basename(path)[:-5])
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if d.get("sessionId") != session_id or not pid_alive(pid):
            continue
        start = d.get("procStart")
        if start is not None and proc_starttime(pid) not in (None, str(start)):
            continue
        yield pid, d


def is_ours(pid, ours, depth=32):
    """True if `pid` is one of the pane pids `ours` (our tmux session) or runs under one."""
    while pid and depth > 0:
        if pid in ours:
            return True
        pid, depth = proc_ppid(pid), depth - 1
    return False


def is_rc_server(argv):
    """`claude rc` / `claude remote-control`: the server whose per-thread children
    (`--print --sdk-url ...`) hold the user's Remote Control threads."""
    args = argv[1:]
    return bool(args) and args[0] in ("rc", "remote-control") and "--print" not in args


def is_sdk_child(argv):
    """An rc-server thread child: `.../versions/<v> --print --sdk-url https://.../code/sessions/cse_...`."""
    return any(a == "--sdk-url" or a.startswith("--sdk-url=") for a in argv[1:])


def rc_held(pid):
    """True if `pid` is a `claude rc` server or one of its per-thread children:
    the server itself, anything with `--sdk-url` in its argv, anything whose
    registry entry says entrypoint "sdk-cli", or a child of an rc server.
    Taking such a holder over + resuming does NOT move the thread: killing the
    child does not free it either (the rc server re-serves the thread on the next
    app message and rebuilds the local transcript), so any take-over + resume
    makes a second RC thread with the same uuid (two writers on one transcript;
    live tests 29.09.). So never take it over."""
    argv = proc_argv(pid)
    if is_rc_server(argv) or is_sdk_child(argv) or session_entry(pid).get("entrypoint") == "sdk-cli":
        return True
    ppid = proc_ppid(pid)
    return bool(ppid and is_rc_server(proc_argv(ppid)))


def latest_entrypoint(path):
    """`entrypoint` of the session's latest user/assistant entry: "sdk-cli" for
    turns written by an rc-server thread child (or another SDK host), "cli" for
    terminal / tmux turns. Only the LATEST counts: a session can carry old
    "sdk-cli" entries (e.g. from a former --bg start) and be a terminal one now."""
    if not path:
        return None
    return (last_message(path) or {}).get("entrypoint")


def archived_since_last_message(path):
    """True if an RC 'ended or archived from another device' notice is newer than
    the session's last user/assistant entry."""
    if not path:
        return False
    archived = False
    for e in iter_entries(path):
        t = e.get("type")
        if t in ("user", "assistant") and not e.get("isSidechain"):
            archived = False
        elif t == "system" and ARCHIVED_MARK in str(e.get("content", "")):
            archived = True
    return archived


def preflight(session_id, tmux=None):
    """_preflight(), failing safe (refuse) if the host's process info is unavailable
    (inside the container it comes over the SSH bridge) or the session has no stored tmux name.
    `tmux`: the name its launcher chose (claim_tmux) when it isn't stored yet (a dry run). A
    session cleared into another id is refused (cleared_refusal, D-328)."""
    why = cleared_refusal(session_id)
    if why:
        return False, [why], None
    try:
        return _preflight(session_id, tmux)
    except NoTmuxName as e:
        return False, [f"{e}; not touching the session"], None
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return False, [f"host process info unavailable ({type(e).__name__}: {str(e)[:200]}); not touching the session"], None


def _preflight(session_id, tmux):
    """-> (ok, problems[], plan). No --bg anymore: the session is continued in
    its tmux session (send-keys) or resumed into a new one. A live process
    elsewhere would make a fresh resume FORK a copy, so (rc / registry checks first):
      - live in our tmux            -> plan 'send-keys'
      - live interactive elsewhere  -> refuse (someone's terminal), unless archived
                                       or --take-over-idle: SIGTERM it, then resume
      - held by a `claude rc` server -> always refuse (a take-over would fork the
                                       user's RC thread): the server, a child of it,
                                       argv with --sdk-url, or registry entrypoint sdk-cli
      - any other live pid in ~/.claude/sessions/*.json on this uuid that is not our
        tmux session's process (`tmux`, else its stored name) and not a `claude agents` row
        -> refuse (OTHER_HELD)
      - live bg worker              -> plan 'stop-bg-then-resume'
      - nothing alive, latest user/assistant entry has entrypoint "sdk-cli"
                                    -> refuse (RC_HELD: an idle rc-server/SDK thread)
      - nothing alive               -> plan 'resume'"""
    in_tmux = tmux_alive(session_id, tmux)
    ours = tmux_pids(session_id, tmux) if in_tmux else set()
    # Every live process the session registry says holds this uuid, except our own
    # tmux session's process (and its children).
    reg = sorted(p for p in registry_holders(session_id) if not is_ours(p, ours))
    rows = [] if in_tmux else [a for a in agent_entries(session_id)
                               if pid_alive(a.get("pid")) and not is_ours(a.get("pid"), ours)]
    row_pids = [a["pid"] for a in rows]
    held = sorted({p for p in row_pids + reg if rc_held(p)})
    if held:
        return False, [f"{RC_LIVE} (pid {held}); a take-over would fork the user's Remote Control "
                       "thread, so it is left alone"], None
    extra = [p for p in reg if p not in row_pids]
    if extra:
        return False, [f"{OTHER_HELD} {extra} (~/.claude/sessions" + (", outside our tmux" if in_tmux else
                       ", not listed by `claude agents`") + "); a send or resume would make two writers "
                       "on one transcript, so it is left alone"], None
    if in_tmux:
        return True, [], "send-keys"
    if any(a.get("state") == "working" or a.get("status") == "busy" for a in rows):
        return False, ["session is busy in another process (someone is using it)"], None
    inter = [a for a in rows if a.get("kind") == "interactive"]
    if inter and archived_since_last_message(transcript_path(session_id)):
        # The user archived it in the RC/web UI: that ends Remote Control but leaves the
        # local process idle. Archiving counts as closing (user rule, 29.09.), so take it over.
        return True, [], "take-over:" + ",".join(str(a["pid"]) for a in inter)
    if inter and not TAKE_OVER_IDLE:
        return False, [f"held by an idle interactive process {[a['pid'] for a in inter]} outside tmux; "
                       "a resume would FORK a copy (pass --take-over-idle to SIGTERM it first)"], None
    if inter:
        # An IDLE interactive holder (e.g. a terminal left open) would make a
        # fresh resume fork. Take it over: SIGTERM it, then resume into tmux.
        return True, [], "take-over:" + ",".join(str(a["pid"]) for a in inter)
    if any(a.get("kind") == "background" for a in rows):
        return True, [], "stop-bg-then-resume"
    if latest_entrypoint(transcript_path(session_id)) == "sdk-cli":
        # Nothing alive, but the last turn came from an rc-server/SDK host: the rc
        # server re-serves the thread on the next app message, so a resume now would
        # FORK the user's Remote Control thread once it's used again.
        return False, [f"{RC_EXITED}; latest transcript entry has "
                       "entrypoint sdk-cli); a resume would fork the user's Remote Control thread, "
                       "so it is left alone"], None
    return True, [], "resume"


def launch_for(session_id, name=None, model=None):
    """The ka_resume.sh launch (--model/--effort/--name, plus --opus-model/--sonnet-model, models.aliases) for
    session_id: LAUNCH, then the caller's name / model, then the model / effort of the project(s) the session is the task-manager of
    (D-260, manager_launch.for_session: the owner's per-project choice wins over a caller's model).
    ka_resume.sh uses it only when it starts or resumes the session; a live tmux session just gets
    the message and keeps its model. An unreadable DB or an invalid stored value raises (D-235):
    the caller aborts the start, it is never launched on the default instead."""
    import models
    import store
    conn = store.connect()
    try:
        project = manager_launch.for_session(conn, session_id)
        aliases = models.aliases(conn)
        default = {} if LAUNCH.get("model") else {"model": manager_launch.default_model(conn)}
    finally:
        conn.close()
    return {**LAUNCH, **default, **({"name": name} if name else {}), **({"model": model} if model else {}), **project,
            **aliases}


def adopted_hint(session_id):
    """For the alert about a start without a reply (D-408): the model it runs on when AFClaude adopted that one by
    itself, and the way back; "" for a built-in one. Never raises: the alert goes out without it."""
    try:
        import models
        import store
        model = launch_for(session_id)["model"]
        conn = store.connect()
        try:
            family = models.adopted(conn, model)
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - logged; the failure itself is what the alert is about
        log(f"the model of {session_id[:8]} could not be read for the alert: {type(e).__name__}: {e}")
        return ""
    return (f"; it runs on {model}, which AFClaude adopted by itself: if the model is the cause, "
            f"`python3 models.py forget {family}` goes back to the version before it") if family else ""


TYPED_DRIVERS = ("auto", "owner")    # fire(driver=): who the text is from (usage split S2, §3.1)


def record_typed(session_id, message, driver, category, prompt, actor):
    """The typed_messages row of a message fire() is about to send (goal 12 usage split S2,
    docs/usage_split_plan.md §3.1): its driver, launch category, prompt name and the hash of its text
    (usage_split.text_hash, what the sampler matches transcript prompts against), through actions.py's
    typed.record (audited, actor = the sending component). A failure raises (D-235): the caller
    sends nothing, no untracked message. -> the row."""
    import actions
    import store
    import usage_split
    conn = store.connect()
    try:
        return actions.perform(conn, "typed.record", {"session_id": session_id, "driver": driver,
                                                      "category": category, "prompt": prompt,
                                                      "text_sha256": usage_split.text_hash(message)},
                               actor=actor, via="runner")
    finally:
        conn.close()


def launch_place(session_id, cwd):
    """Where the launch of `session_id` in `cwd` runs (phase 5d X1, actions.launch_plan): the working root, the
    Claude config dir (a resumed session keeps the one its row names) and the cwd. WorkingRootUnset while no working
    root is chosen, WorkingRootError for a launch that does not add up (D-235): nothing is started."""
    import actions
    import store
    conn = store.connect()
    try:
        row = store.get_driven_session(conn, session_id)
        return actions.launch_plan(conn, row["kind"] if row else None, os.path.normpath(cwd),
                                   row_config_dir=row.get("config_dir") if row else None,
                                   bridge_readers=txsource.bridge_on())
    finally:
        conn.close()


def record_launch_place(session_id, place, actor):
    """The config dir and cwd of this launch onto the session's row (actions driven.launched), before ka_resume.sh
    runs: every launch writes both, so the readers and the export know which dir holds the session."""
    import actions
    import store
    conn = store.connect()
    try:
        actions.perform(conn, "driven.launched", {"session_id": session_id, "config_dir": place.config_dir,
                                                  "cwd": place.cwd}, actor=actor, via="runner")
    finally:
        conn.close()


def fire(session_id, cwd, message, plan, new=False, name=None, model=None, category=remote_control.TASK_MANAGER,
         *, driver, prompt, actor=None):
    """The one state-changing action: hand over to ka_resume.sh (tmux, no --bg) under the
    session's stored tmux name (tmux_name: its launcher stored it first, claim_tmux; none is an
    error). name (the Remote Control display name, default the tmux name) / model override
    LAUNCH's for this launch; a project's task-manager launch overrides both (launch_for, D-260);
    `category` picks the Remote Control setting (D-269). `driver` (required, no default: auto =
    AFClaude's own text, owner = the owner's inbox message it delivers), `prompt` (the text's name)
    and `actor` (the sending component) go into the typed_messages row recorded before the send
    (record_typed, usage split S2). All are resolved first, so a failure there (the record
    included: D-235, no untracked message) changes nothing. A session cleared into another id
    raises (cleared_refusal, D-328)."""
    actor = actor or identity.runner_actor("keepalive")
    if driver not in TYPED_DRIVERS:
        raise ValueError(f"fire: driver must be one of {'|'.join(TYPED_DRIVERS)}, got {driver!r}")
    why = cleared_refusal(session_id)
    if why:
        raise RuntimeError(why)
    tmux = tmux_name(session_id)
    launch = launch_for(session_id, name, model)
    remote = remote_control.launch_flags(category)
    place = launch_place(session_id, cwd)                 # phase 5d X1: no working root, no start; the config dir
    record_launch_place(session_id, place, actor)         # first: a failing write must not leave a typed message behind
    record_typed(session_id, message, driver, category, prompt, actor)
    if plan.startswith("take-over:"):
        pids = [int(x) for x in plan.split(":", 1)[1].split(",")]
        for pid in pids:
            try:
                host.kill_claude(pid)
            except ProcessLookupError:
                pass
        for _ in range(TAKE_OVER_WAIT):
            if not any(pid_alive(p) for p in pids):
                break
            time.sleep(1)
        else:   # still alive: a resume now would make a second writer on the transcript (a fork)
            raise RuntimeError(f"take-over: pid(s) {[p for p in pids if pid_alive(p)]} still alive "
                               f"{TAKE_OVER_WAIT} s after SIGTERM; not resumed")
    if plan == "stop-bg-then-resume":
        r = host.run_on_host(["claude", "stop", session_id[:8]], env=SCRUBBED_ENV, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"`claude stop {session_id[:8]}` failed rc={r.returncode}: "
                               f"{(r.stderr or r.stdout or '').strip()[:200]}; not resumed")
        time.sleep(5)
    cmd = [KA_RESUME, "--session", session_id, "--tmux", tmux, "--message", message,
           "--cwd", cwd]
    for k, v in launch.items():
        if v:
            cmd += [f"--{k}", v]
    if place.config_arg:                                  # none = the default dir, as before 5d
        cmd += ["--config-dir", place.config_arg]
    if new:
        cmd.append("--new")
    cmd += remote
    r = host.run_on_host(cmd, env=SCRUBBED_ENV, timeout=120)
    return r.returncode, r.stdout, r.stderr


def is_real_reply(e):
    """A transcript entry that is a real model reply: an assistant entry with a model, neither the
    synthetic notice (<synthetic>: limit, interrupt) nor an API error message."""
    m = e.get("message") or {}
    return (e.get("type") == "assistant" and m.get("model") not in (None, "<synthetic>")
            and not e.get("isApiErrorMessage"))


def verify_reply(path, since, timeout=VERIFY_TIMEOUT):
    """Wait for a real (non-synthetic) assistant message newer than `since`."""
    deadline = time.time() + timeout.total_seconds()
    while time.time() < deadline:
        for e in iter_entries(path):
            ts = parse_ts(e.get("timestamp"))
            if is_real_reply(e) and ts and ts > since:
                return e
        if login_refusal(path, since):       # an expired login answers at once: no reply will come
            return None
        time.sleep(10)
    return None


def login_refusal(path, since):
    """The CLI's own words when the last turn of the session at `path` ended after `since` because its login has
    expired (D-685), else None: also when anything else, or a reply, came after it."""
    try:
        last = last_turn_message(path) if path else None
    except FileNotFoundError:        # no turn was written yet
        last = None
    ts = parse_ts((last or {}).get("timestamp"))
    if not last or (last.get("message") or {}).get("model") != "<synthetic>" or ts is None or ts <= since:
        return None
    return claude_auth.detect(1, json.dumps({"is_error": True, "result": message_text(last), "error": last.get("error")}))


def real_reply_since(path, since):
    """The time of the newest real model reply in the transcript `path` after `since`, or None."""
    times = [parse_ts(e.get("timestamp")) for e in iter_entries(path) if is_real_reply(e)] if path else []
    return max((t for t in times if t and t > since), default=None)


def session_login_expired(source, found, session, path, who=None, place=None):
    """A session of AFClaude's was refused for an expired login (`found`, the last turn of its transcript `path`): stored
    for the folder they sign in with, and the owner told once (fail_stop: no pause, D-685; a state that can't be stored
    pauses as any failure). -> True: the caller waits for the sign-in. False: the sign-in works, but this session (`who`:
    what it stands for when each try is a new one; `place`: its folder when it is none of AFClaude's own) was refused in REFUSED_ROUNDS expiries in a row: an ordinary failure,
    reported here once per refusal, so the caller must not wait and reports nothing more."""
    place, at = place or claude_auth.sessions_place(), parse_ts(last_turn_message(path)["timestamp"])
    n, new = claude_auth.note_refused(who or session, at, lambda t: real_reply_since(path, t) is not None, USAGE_STATE_FILE, place)
    if n >= claude_auth.REFUSED_ROUNDS:
        if new:
            fail_stop(f"session {session[:8]} is refused for its Claude login, although the sign-in works",
                      f"{source}: refused {n} times, each time after a sign-in that worked for other calls ({found!r}). It probably "
                      "still holds the old sign-in: end it and start it again, then resume the automation.", session=session)
        return False
    claude_auth.record_expired(source, found, USAGE_STATE_FILE, place=place, again=n > 1)
    fail_stop(claude_auth.SUBJECT, claude_auth.failure_detail(found), session=session)
    return True


def process_env_flags(pid):
    env = host.claude_env(pid)
    if env is None:
        return None
    wanted = ("CLAUDE_GUARD_DISABLE=", "CLAUDE_EFFORT=", "CLAUDECODE=", "CLAUDE_CODE_CHILD_SESSION=",
              "CLAUDE_CODE_MESSAGING_SOCKET=")
    return [x for x in env if x.startswith(wanted)]


# ---------------------------------------------------------------- state

def load_state(path=None):
    """The keepalive state: the DB (D-161) for the live path (None = STATE_FILE), a side file
    (tests) otherwise."""
    return runner_state.load("keepalive", path or STATE_FILE, {"handled": {}, "fires": {}})


def save_state(st, path=None):
    """-> stored (False: a DB failure, the save went to the fallback file, §7.8)."""
    return runner_state.save("keepalive", st, path or STATE_FILE)   # one transaction, merged per entry (phase 2d)


RUN_IDLE = timedelta(minutes=15)      # run_active(): the run's transcripts were written this recently
RUN_RESULTS = ("continued-in-place", "no-reply-within-timeout")   # fires that started a run
RUN_READING_EVERY = timedelta(minutes=5)  # = run_metrics.RUN_SAMPLE_EVERY: extra usage readings during a run
RUN_STOPS_KEPT = 20                   # st["run_stops"]: the task-manager's last clean stops (--run-stopped)


def run_marks(chain, st):
    """The starts and ends of the runs of a session (`chain`: session_chain) as the state records them:
    -> (starts: the RUN_RESULTS records' times, the clean stops, the limit hits, the compactions that
    ended a run: all but the mid-run ones), each a list of times. run_active() and note_chat_run()."""
    fired = [parse_ts(v.get("at")) for v in (st.get("handled") or {}).values()     # this session's (3b S4)
             if isinstance(v, dict) and v.get("result") in RUN_RESULTS and v.get("session") in chain]
    stops = [usage_stale.ts(t) for t, sid in (st.get("run_stops") or {}).items() if sid is None or sid in chain]
    hits = [usage_stale.ts(t) for t in (st.get("limit_hits") or {}).values()]
    comps = [usage_stale.ts(v.get("at")) for v in (st.get("compactions") or {}).values()
             if isinstance(v, dict) and (v.get("session") is None or v.get("session") in chain)
             and v.get("status") in COMPACT_STARTED and v.get("trigger") != "mid-run"]
    return tuple([t for t in ts if t] for ts in (fired, stops, hits, comps))


def waiting_clears(chain, st):
    """The /clears of run_marks' last list that hit a chat waiting for work the owner had ordered (chat_waits;
    _compact_now marks the record): what that work starts later needs no new message of the owner (chat_run.last)."""
    return [usage_stale.ts(v["at"]) for v in (st.get("compactions") or {}).values()
            if isinstance(v, dict) and v.get("waiting") and v.get("session") in chain]


def newest_write(files):
    """The last write to any of these transcripts, None without one. A subagent's file can vanish at any moment
    (Claude Code's cleanup): it counts as not there; any other error raises."""
    out = []
    for f in files:
        try:
            if os.path.exists(f):
                out.append(datetime.fromtimestamp(file_mtime(f), UTC))
        except FileNotFoundError:
            continue
    return max(out, default=None)


def run_active(session_id, now, st=None):
    """A keep-alive run is going right now (read-only; the quickview's next run, D-202): a real
    fire for this session (a window-start, postponed start, last-stretch slot or fill-up; not a
    dry-run or a refused preflight) less than one session length ago (the session window's end),
    and since the latest such fire none of the run's other ends (D-224, the earliest wins): the
    task-manager's clean stop (--run-stopped), a limit hit (D-204: the transcript's last entry is
    a limit notice, or the watcher noted one), or RUN_IDLE without a write to the session's
    transcript or one of its subagents'. After a stop the owner chatting with the session no
    longer keeps the run going; a later fire starts a new run. A compaction started after the fire
    (D-238: a run-end or idle one, only ever when the run was over) counts as an end too, so its
    own transcript writes never revive the run; a mid-run one (D-307) does not: the run goes on
    after it, in the session the /clear made (D-328: the fires, stops and compactions of the ids
    this one was cleared from count, session_chain). A run started in chat counts the same (D-417):
    note_chat_run writes its record. A session that drives an open sprint is in a run whatever these
    ends say (sprint_run, D-403). -> the fire time or None."""
    st = st if st is not None else load_state()
    going = sprint_run(session_id, now, st)
    if going is not None:
        return going
    chain = session_chain(session_id, st)   # D-328: a run fired into the id this one was cleared from
    fired, stops, hits, comps = run_marks(chain, st)
    fired = [t for t in fired if now - afclaude_config.SESSION_LENGTH <= t <= now]
    if not fired:
        return None
    fire = max(fired)
    if any(fire <= t <= now for t in stops + hits + comps):
        return None
    path = transcript_path(session_id)
    if not path or stall_info(last_turn_message(path)):
        return None
    files = [path] + chain_subagent_files(path, chain)
    last = newest_write(files)
    return fire if last is not None and now - last <= RUN_IDLE else None


def sprint_run(session_id, now, st):
    """D-403: the run of the open sprint `session_id` drives, from its answered start message until the sprint ends:
    also older than a session length, idle at its stop or at a limit until the reset, or waiting for the extra reset.
    -> the sprint's latest start or resume (its start time if none is on record), None: no such sprint (no DB read
    while sprint mode is off), or it is paused (D-422: the usual ends decide then)."""
    row = sprint_of(session_id)
    if row is None or not _sprint_parts(row["id"]).get("started") or _sprint_paused(row):
        return None
    begun = parse_ts(row["started_at"])
    fire = latest_run_fire(session_id, st, now)
    return max(begun, fire) if fire else begun


def mark_run_stopped(session_id, now, path=None):
    """--run-stopped (D-224): the task-manager stopped cleanly, so its run is over at `now`, even
    while the owner keeps chatting with the session (an owner prompt never ends a run). Merged
    into the state as it is in the DB (one row per stop; the watcher's in-memory state may be
    days old, as in note_limit_hit, and its saves never drop the stop); run_active() and
    run_metrics ignore a stop older than the run's fire. `path`: a side file (tests). -> `now`,
    None if it couldn't be stored (a DB failure: it is in data/ALERTS.fallback.md, §7.8)."""
    disk = load_state(path)
    stops = disk.setdefault("run_stops", {})
    stops[now.isoformat()] = session_id
    for k in sorted(stops)[:-RUN_STOPS_KEPT]:     # keep the last RUN_STOPS_KEPT
        stops.pop(k, None)
    for part in ("pace_notes", "pace_lines", "pace_watch"):   # the run is over before its pace was told (note_chat_run,
        (disk.get(part) or {}).pop(session_id, None)          # pace_watch_tick)
    return now if save_state(disk, path) else None


def progress_note(line, repo=None):
    """A note in the progress doc of the project whose directory is `repo` (default: the one that
    holds PROGRESS_FILE; 3c S1: a compaction's notes go to the compacted session's project), in the
    DB (doc.append, actor runner:keepalive; design §7.7): the file gets it at the next export. Never
    raises (a DB failure: data/ALERTS.fallback.md, §7.8)."""
    import project_docs
    project_docs.append_note("progress", f"- {datetime.now(BERLIN).strftime('%H:%M')} [keepalive.py] {line}\n",
                             "runner:keepalive", repo=repo or os.path.dirname(os.path.abspath(PROGRESS_FILE)))


def session_progress(sid):
    """The project the task-manager `sid` belongs to (store.session_project, 3c S1), for the
    compaction's texts and notes: -> {"name", "repo" (its directory), "progress" (its PROGRESS.md;
    this checkout's project keeps PROGRESS_FILE, as a start's continue does)}. No project, or the DB
    could not be read: raises failstop.Failed (D-235: never AFClaude's doc instead)."""
    import failstop
    import store
    try:
        conn = store.connect()
        try:
            p = store.retrying(lambda: store.session_project(conn, sid), conn)
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - an error (D-235): no texts without the project
        raise failstop.Failed("the session's project could not be read", f"{type(e).__name__}: {e}"[:300]) from None
    if p is None or not p.get("path"):
        raise failstop.Failed("the session belongs to no project",
                              f"{sid[:8]} is no project's task-manager" + (f" ({p['name']} has no path)" if p else ""))
    repo = os.path.abspath(p["path"])
    return {"name": p["name"], "repo": repo,
            "progress": PROGRESS_FILE if rules_hooked(repo) else os.path.join(repo, "PROGRESS.md")}


# ---------------------------------------------------------------- main loop

def stall_status(session_id, now):
    """Limit detection only (no window, no budget, no usage fetch). -> (action, detail, stall),
    action one of NO_TRANSCRIPT, OTHER_ERROR, NO_STALL, WAIT_RESET (the limit has not reset +
    RESET_GRACE yet), RESET_PASSED; stall["reset"] = the reset time."""
    path = transcript_path(session_id)
    if not path:
        return "NO_TRANSCRIPT", "transcript not found", None
    last = last_turn_message(path)   # a transcript-only notice after the limit notice is no new turn
    stall = stall_info(last)
    if not stall:
        if last and (last.get("message") or {}).get("model") == "<synthetic>" and last.get("isApiErrorMessage"):
            return "OTHER_ERROR", f"stopped on a non-limit API error (not handled): {message_text(last)[:120]!r}", None
        return "NO_STALL", "last message is not a limit notice", None
    # The notice text comes from the server and is authoritative. The usage
    # cache is only a fallback: it was a day stale when the rc_poc watcher
    # trusted it and fired 80 min early.
    reset = stall["reset_from_text"]
    if reset is None:
        u = (usage_cache_checked() or {}).get(stall["kind"]) or {}
        reset = u.get("resets_at") if u.get("resets_at") and u["resets_at"] > stall["timestamp"] \
            else stall["timestamp"] + timedelta(hours=5)
    stall["reset"] = reset
    not_before = reset + RESET_GRACE
    if now < not_before:
        return "WAIT_RESET", f"{stall['kind']} limit resets {berlin(reset)}; not before {berlin(not_before)}", stall
    return "RESET_PASSED", f"{stall['kind']} limit reset {berlin(reset)} has passed", stall


def evaluate(session_id, now, usage_getter=fresh_usage):
    """Continue decision for an APPROVED stalled session (the owner's own, D-206; the
    dispatcher's 10-min duty): right at its limit reset + RESET_GRACE, any time of day, with no
    window and no AFClaude budget/pacing gate; only a live session limit still at 100% waits.
    The AFClaude task-manager and every other AFClaude run never get this (D-204: a limit hit
    ends the run; the watcher only logs it). -> (action, detail, stall), action one of
    NO_TRANSCRIPT, OTHER_ERROR, NO_STALL, WAIT_RESET, USAGE_FAILED, FIRE."""
    action, detail, stall = stall_status(session_id, now)
    if action != "RESET_PASSED":
        return action, detail, stall
    usage = usage_getter(now)   # only fetched when a fire is actually on the table
    if usage is None:           # the reading failed (fresh_usage: alert + pause): never continue blind
        return "USAGE_FAILED", f"{detail}; the usage reading failed, not continued (D-234/D-235)", stall
    s = (usage or {}).get("session") or {}
    if s.get("percent", 0) >= 100 and s.get("resets_at") and s["resets_at"] > now:
        return "WAIT_RESET", f"live usage still shows session limit 100% until {berlin(s['resets_at'])}", stall
    w = (usage or {}).get("weekly") or {}
    if w.get("percent", 0) >= 100 and w.get("resets_at") and w["resets_at"] > now:
        return "WAIT_RESET", f"live usage still shows weekly limit 100% until {berlin(w['resets_at'])}", stall
    return "FIRE", f"{detail}; approved stall, continued at its reset (D-206)", stall


LIMIT_HIT_NOTE = ("the run is over: no continue at the limit reset (D-204); the next session-window start or "
                  "last-stretch slot start decides by its own check")


def note_limit_hit(sid, stall, st, now):
    """Once per stall of the watched (task-manager) session: log + PROGRESS note that the run
    ended at the limit (D-204: if the session is full, that is the job done for the run)."""
    key = stall.get("uuid") or str(stall.get("timestamp"))
    if key in st.setdefault("limit_hits", {}):
        return False
    # merge into the file as it is now: the cron --window-start process writes it too, and the
    # watcher's in-memory state may be days old (never overwrite its handled keys)
    disk = load_state()
    hits = disk.setdefault("limit_hits", {})
    hits.update(st["limit_hits"])
    hits[key] = now.isoformat()
    for k in sorted(hits, key=lambda k: hits[k])[:-20]:     # keep the last 20
        hits.pop(k, None)
    save_state(disk)
    st["limit_hits"] = dict(hits)
    nxt = schedule.next_session_start(now)
    progress_note(f"{sid[:8]} hit its {stall.get('kind')} limit at {berlin(stall['timestamp']) if stall.get('timestamp') else '?'}"
                  f" (resets {berlin(stall['reset']) if stall.get('reset') else '?'}): {LIMIT_HIT_NOTE}; "
                  f"next session-window start {berlin(nxt)}")
    return True


LOGIN_REFUSAL_FRESH = timedelta(minutes=30)    # an older refusal in a transcript says nothing about the login now


def note_login_refusal(sid, now, fresh=LOGIN_REFUSAL_FRESH, who=None):
    """D-685: the login expired during a run: the session's last turn was refused for it. Once per expiry, and never
    for a refusal from before the last sign-in. -> False: that is an ordinary failure by now (session_login_expired), no wait."""
    place = claude_auth.sessions_place()
    if claude_auth.is_expired(USAGE_STATE_FILE, place):
        return True
    since = max(now - fresh, claude_auth.cleared_at(USAGE_STATE_FILE, place) or now - fresh)
    path = transcript_path(sid)
    found = login_refusal(path, since)
    return not found or session_login_expired("a running session", found, sid, path, who)


# What an expired login cut off and nothing else repeats (D-685): the turn of a run (also one started in chat, D-417),
# the work a message of the owner began, the message with the hand-off after a /clear. One record per session in the
# keepalive state's "login_cut": at (the refusal), kind (CUT_OPEN; any other: done with, or its sender repeats it itself),
# until (the end of its session window: the next regular start takes over, D-202). The compaction check plans the message
# that makes it go on once the sign-in works, its act sends it (login_cut_due, login_cut_act): once per cut-off.
CUT_OPEN = ("run", "message", "clear")
LOGIN_CUT_KEPT = 10
CUT_TRIGGER = "login"                           # the trigger of the compaction check's decision that carries it
CUT_LIMIT_RECHECK = timedelta(minutes=15)
INBOX_MARK = "[AFClaude inbox #"                # inbox.marker's beginning


def login_cut(sid, st=None):
    """The open record of `sid`'s cut-off turn, or None."""
    cut = ((st if st is not None else load_state()).get("login_cut") or {}).get(sid)
    return cut if isinstance(cut, dict) and cut.get("kind") in CUT_OPEN else None


def store_login_cut(sid, kind, at, **fields):
    """Write the record (or close it: a kind not in CUT_OPEN). A DB failure raises: the turn would be lost (D-235)."""
    st = load_state()
    cuts = st.setdefault("login_cut", {})
    cuts[sid] = _jsonable(dict(fields, kind=kind, at=at))
    for k in sorted(cuts, key=lambda k: str(cuts[k].get("at")))[:-LOGIN_CUT_KEPT]:
        cuts.pop(k)
    if not save_state(st):
        raise RuntimeError(f"what the expired login cut off in {sid[:8]} could not be stored")


def login_cut_mine(sid, path):
    """The refused turn was a message its sender repeats after the sign-in (a start, a sprint's message): it is not
    made to go on a second time. An open record of an earlier turn stays."""
    if login_cut(sid) is None:
        store_login_cut(sid, "repeated", last_turn_message(path)["timestamp"])


def turn_work(path, mark, last=False):
    """What followed the last entry with `mark` (a prompt, or a message handed to a running turn) in the transcript:
    True a real reply or tool call, False none, None: no such entry. last: only when no other prompt came after it."""
    out = None
    for e in iter_entries(path):
        if e.get("isSidechain") or transcript_only(e):
            continue
        a = e.get("attachment")
        text = (message_text(e) if e.get("type") == "user" else
                message_text({"message": {"content": a.get("prompt")}}) if isinstance(a, dict) else "")
        if mark in text:
            out = False
        elif last and text and e.get("type") == "user":
            out = None
        elif out is False and is_real_reply(e):
            out = True
    return out


def note_login_cut(sid, now):
    """The session's last turn was refused for the login: store what has to go on after the sign-in (see above): its run,
    or the message of the owner it had begun to work on. Nothing for a chat the owner is in, they see it themselves."""
    path = transcript_path(sid)
    if not login_refusal(path, now - LOGIN_REFUSAL_FRESH):
        return
    st = load_state()
    at = parse_ts(last_turn_message(path)["timestamp"])
    old = (st.get("login_cut") or {}).get(sid)
    if login_cut(sid, st) or (old and parse_ts(old["at"]) >= at):
        return
    going = run_active(sid, now, st) is not None
    if not going and not turn_work(path, INBOX_MARK, last=True):
        return
    end = parse_ts((latest_run_record(sid, st, now)[1] or {}).get("run_end")) if going else None
    if not end or end <= now:
        end = ((usage_cache_checked() or {}).get("session") or {}).get("resets_at")
    if not end or end <= now:
        end = at + afclaude_config.SESSION_LENGTH
    store_login_cut(sid, "run" if going else "message", at, until=end)
    log(f"{sid[:8]}: its turn was cut off by the expired login; it goes on after the sign-in, until {berlin(end)} (D-685)")


def _went_on(sid, path, at):
    """Somebody else made the session go on since the refusal `at`, or stopped it: its run was stopped cleanly, or it
    answered a prompt that is neither an inbox message (that says nothing about the work cut off) nor a worker's notice."""
    if any(t > at for t in run_marks(session_chain(sid), load_state())[1]):
        return True
    other = False
    for e in iter_entries(path):
        ts = parse_ts(e.get("timestamp"))
        if ts is None or ts <= at or e.get("isSidechain") or transcript_only(e):
            continue
        text = message_text(e) if e.get("type") == "user" else ""
        if text:
            other = INBOX_MARK not in text and not text.lstrip().startswith("<task-notification>")
        elif other and is_real_reply(e):
            return True
    return False


def login_cut_due(sid, now):
    """The record of what the login cut off in `sid`, when it can go on now; one that is over is closed here (its window
    has ended, or _went_on). None too while a start is due soon: that one takes over. -> the record or None."""
    cut = login_cut(sid)
    if cut is None:
        return None
    at, until = parse_ts(cut["at"]), parse_ts(cut.get("until"))
    if until is not None and now >= until:
        store_login_cut(sid, "over", at)
        progress_note(f"{sid[:8]}: the run the expired login cut off does not go on, its session window ended "
                      f"{berlin(until)}; the next start decides (D-202, D-685)", repo=session_progress(sid)["repo"])
        return None
    path = transcript_path(sid)
    if _went_on(sid, path, at):
        if cut["kind"] == "clear":          # the refused message is in the transcript, so that answer had the hand-off
            _after_clear_answered(sid, path, cut)
        store_login_cut(sid, "went on", at)
        return None
    soon = start_soon(sid, now)             # a message right before it would leave the start a busy session
    if soon:
        _compact_log(f"login: what was cut off in {sid[:8]} is left to the start: {soon}")
        return None
    return cut


def cut_text(sid, cut, now):
    """The message that makes a cut-off turn go on. A run also gets its pace, as after a /clear."""
    text = ("[keep-alive] Your last turn was refused because the Claude login had expired; the sign-in works again. Go on with "
            "what that turn was doing (D-685). It may have done a part of it already: look first at what is there (files, "
            "commits, messages), and do nothing twice. Workers and timers of yours may have been refused too: look at each "
            "and start again what is missing.")
    if cut["kind"] == "run":
        text += " " + run_pace_text(sid, {"run_end": parse_ts(cut["until"])}, now, usage_cache_checked())
    return " ".join(text.split())


def login_cut_act(sid, now, cut):
    """The act: send it into the idle session (send_to_idle), once; a session refused again waits for the next sign-in."""
    import failstop

    def send(plan, check):
        u = fresh_usage(now, force=True)
        if u is None:
            raise NotNow("the usage could not be read", now + LOGIN_RECHECK)       # reported, or the login again
        full = [k for k in ("session", "weekly") if ((u.get(k) or {}).get("percent") or 0) >= 100
                and ((u.get(k) or {}).get("resets_at") or now + LOGIN_RECHECK) > now]
        if full:                            # nothing would answer; a run is over at its limit (D-204)
            if cut["kind"] != "clear":
                store_login_cut(sid, "over", cut["at"])
            raise NotNow(f"the {full[0]} limit is reached", now + CUT_LIMIT_RECHECK)
        path = transcript_path(sid)
        cwd = launch_cwd(None, sid, path)
        msg = cut["msg"] if cut["kind"] == "clear" else cut_text(sid, cut, now)
        if plan != "send-keys" and not rules_hooked(cwd):      # a resumed process of another project: its rules' command
            rules = load_prompt("guard_respect") + " " + load_prompt("rules_command").format(rules_command=rules_command(cwd))
            msg += " " + " ".join(rules.split()) if cut["kind"] != "clear" else ""       # that one has them
        check(again=True)
        sent_at = datetime.now(UTC)
        rc, out, err = fire(sid, cwd, msg, plan, driver="auto", prompt=cut.get("prompt") or "continue")
        log(f"login: {sid[:8]} goes on ({cut['kind']}) plan={plan} rc={rc} stderr={err.strip()[:300]!r}")
        path = path or transcript_path(sid)
        if rc == 0 and verify_reply(path, sent_at):
            if cut["kind"] == "clear":
                _after_clear_answered(sid, path, cut)
            store_login_cut(sid, "went on", sent_at)
            progress_note(f"{sid[:8]} goes on after the sign-in ({'its hand-off was sent again' if cut['kind'] == 'clear' else 'it was cut off by the expired login'}"
                          ", D-685)", repo=session_progress(sid)["repo"])
            return "sent"
        found = login_refusal(path, sent_at) if rc == 0 else None
        if found and session_login_expired("the message after the sign-in", found, sid, path):
            return claude_auth.WAITS          # the record stays open
        store_login_cut(sid, "failed", sent_at)
        if cut["kind"] == "clear":
            progress_note(f"{sid[:8]}: hand-off #{cut['handoff']} is still unread: type into the session \"Read your hand-off: "
                          f"python3 tasks.py handoff show --session {sid}\"", repo=session_progress(sid)["repo"])
        if rc == 0 and stall_info(last_turn_message(path)):
            return "the usage limit was hit: the run is over (D-204)"
        if not found:
            raise failstop.Failed(f"{sid[:8]} did not go on after the sign-in",
                                  f"rc={rc} (no reply within {VERIFY_TIMEOUT} if rc=0) {out.strip()[:200]} {err.strip()[:300]}".strip())
        return "refused again: reported"
    try:
        why, done = send_to_idle(sid, now, send)
    except failstop.Failed as e:
        fail_stop(e.why, e.detail, session=sid)
        return
    log(f"login: {sid[:8]}: {done if why is None else f'not now, {why}'}")


_WATCH_LINE = None   # watch_pass: the detection line last logged (logged when it changes)


def watch_pass(sid, now, st):
    """The watch pass: limit detection and logging only. A limit hit ends the run; nothing
    continues the session at its reset (D-204): runs begin only at starts (the session-window
    starts, a postponed or planned one, the last-stretch slot starts, a fill-up). The line is
    logged when it changes; a stall is noted once (note_limit_hit). A failure raises."""
    global _WATCH_LINE
    action, detail, stall = stall_status(sid, now)
    if stall:
        action, detail = "LIMIT_HIT", f"{detail}; {LIMIT_HIT_NOTE}"
        note_limit_hit(sid, stall, st, now)
    elif action == "OTHER_ERROR" and note_login_refusal(sid, now):
        note_login_cut(sid, now)
    line = f"{action}: {detail}"
    if line != _WATCH_LINE:
        log(line)
        _WATCH_LINE = line
    if not stall:
        note_chat_run(sid, now, st)


def note_chat_run(sid, now, st):
    """D-417: the task-manager works by itself and no run is recorded (the owner ordered the work in
    chat, or a run went on past its 5 h cap or a limit): chat_run.detect decides, and the run gets the
    `handled` record a start would have written, kind "chat". From then on it is a run for every
    reader (run_active: the mid-run /clear, the dashboard, run-now, chaining, the usage readings). Nothing
    is typed: the pace and the window's end (run_pace_text) wait in "pace_notes" for the session's next
    prompt, whose hook tells them once (hooks/delegation_reminder.py pace_notice). No fire is counted
    (st["fires"]: the night's cap; usage_model's and pacing's fire_times leave the kind out); run_metrics
    books it as a run, kind "chat". While a sprint runs (from its answered start message on) none is
    written: its work is the sprint's, whose start and resume write records of their own. Decided from the
    state as it is in the DB, and checked again right before the write (a start or a stop may have come
    meanwhile; a later start is newer and wins anyway); the key comes from the transcript, so a second look
    writes nothing new. An idle chat costs no transcript read. A failure raises (watch_tick: fail_stop). -> the record's
    key, None: no new run."""
    import chat_run
    import inbox_worker
    import run_metrics
    disk = load_state()
    length = afclaude_config.SESSION_LENGTH

    def before(state):
        chain = session_chain(sid, state)
        fired, stops, hits, comps = run_marks(chain, state)
        return chat_run.last(fired, stops + comps, hits, now, length, waiting_clears(chain, state))
    known = before(disk)
    if known.open:
        renew_pace_note(sid, disk, now)
    path = transcript_path(sid)
    if known.open or not path or stall_info(last_turn_message(path)):
        return None
    flow = inbox_worker.compaction_flow(sid, disk, now)
    if flow and flow[1] is None:                         # the hand-off's own turns are no run
        return None
    files = [path] + chain_subagent_files(path, session_chain(sid, disk))
    newest = newest_write(files)
    if newest is None or now - newest > RUN_IDLE:
        return None
    row = sprint_of(sid)
    if row is not None and _sprint_parts(row["id"]).get("started"):   # D-403: the work is the sprint's (plan step 4)
        return None
    work = run_metrics.main_work(iter_entries(path), datetime.min.replace(tzinfo=UTC), now)
    run = chat_run.detect(work, now, known, newest, RUN_IDLE, length)
    if run is None:
        return None
    key = chat_run.key_of(run.at, sid)
    disk = load_state()
    handled = disk.setdefault("handled", {})
    if key in handled or before(disk) != known:          # the next pass decides again
        return None
    usage = usage_cache_checked()
    reset = ((usage or {}).get("session") or {}).get("resets_at")
    handled[key] = {"at": run.at.isoformat(), "result": RUN_RESULTS[0], "kind": chat_run.KIND, "prompt": chat_run.KIND,
                    "session": sid, "reason": run.reason, "noted_at": now.isoformat(), "usage": _fire_usage(),
                    "run_end": (reset if reset and reset > now else run.at + length).isoformat()}
    notes = {s: n for s, n in (disk.get("pace_notes") or {}).items() if parse_ts(n["until"]) > now}
    disk["pace_notes"] = dict(notes, **{sid: _pace_note(sid, run.at, run.reason, parse_ts(handled[key]["run_end"]),
                                                        now, usage)})
    if not save_state(disk):
        return None                                      # alerted (§7.8); the next pass writes it
    st.setdefault("handled", {})[key] = handled[key]
    log(f"{sid[:8]} is in a run since {berlin(run.at)}: {run.reason} (D-417)")
    progress_note(f"{sid[:8]} is in a run since {berlin(run.at)}: {run.reason} (no start of the keep-alive's; it "
                  "counts as one from here on, D-417)", repo=session_progress(sid)["repo"])
    return key


def _pace_note(sid, at, reason, run_end, now, usage):
    """The "pace_notes" row of a run started in chat: what the prompt hook tells the session, void from run_end on."""
    return {"text": load_prompt("chat_run_pace").format(
        started=_day_hm(at, now), reason=reason, pace=run_pace_text(sid, {"run_end": run_end}, now, usage)),
        "until": run_end.isoformat()}


def renew_pace_note(sid, disk, now):
    """The session window ended before the session's next prompt told the pace of its open chat run (a worker
    worked on over the reset): the note becomes the live window's, as soon as the usage cache knows its end."""
    import chat_run
    note = (disk.get("pace_notes") or {}).get(sid)
    if note is None or parse_ts(note["until"]) > now:
        return
    at, rec = latest_run_record(sid, disk, now)
    usage = usage_cache_checked()
    reset = ((usage or {}).get("session") or {}).get("resets_at")
    if chat_run.is_chat(rec) and reset and reset > now:
        disk["pace_notes"][sid] = _pace_note(sid, at, rec["reason"], reset, now, usage)
        save_state(disk)                                 # a failed write is alerted (§7.8); the next pass tries again


WAKE_SLACK = timedelta(seconds=1)     # wake this long after a due time (resets_at jitters by ms)


def _now():
    return datetime.now(UTC)


_sleep = time.sleep   # tests replace it


def last_mile_next_start(now, usage=None):
    """The next time after `now` at which the last stretch opens or a new last-stretch slot
    starts (weekly reset - k x session length, last_mile_slot), or None. From the usage cache. Before a
    week goal: counted back from the goal, then (none left) the ones of the reset once it has passed."""
    w = ((usage if usage is not None else usage_cache_checked()) or {}).get("weekly") or {}
    reset = w.get("resets_at")
    if not reset:
        return None
    lm = timedelta(hours=last_mile_hours(w.get("percent"), reset, now))
    if lm <= timedelta(0):
        return None
    sl = afclaude_config.SESSION_LENGTH
    A = week_aim(reset, now)
    for end, floor in ((A.aim, None), (reset, A.aim)) if A.phase == "before" else ((reset, None),):
        cands = [end - lm] + [end - k * sl for k in range(1, int(lm / sl) + 1) if k * sl < lm]
        future = [c if floor is None else max(c, floor) for c in cands if c > now or floor is not None]
        if future:
            return min(future)
    return None


LAST_MILE_RECHECK = timedelta(minutes=15)


def _round_reset(resets_at):
    """resets_at jitters by milliseconds between usage fetches (16:59:59.557 vs
    17:00:00.320): round to the nearest minute, like usage_sampler.track_cycle."""
    r = resets_at.astimezone(UTC) + timedelta(seconds=30)
    return r.replace(second=0, microsecond=0)


def last_mile_slot(left):
    """Session slot of the last mile, counted back from the weekly reset: 1 = the final
    session length before it, 2 = the one before, ... (the "auto" last mile is a whole
    number of slots, so each slot is one session window that ends on a slot boundary)."""
    return max(1, -int(-left.total_seconds() // afclaude_config.SESSION_LENGTH.total_seconds()))


def last_mile_key(resets_at, slot=None):
    k = f"last-mile-{_round_reset(resets_at).isoformat()}"
    return k if slot is None else f"{k}-s{slot}"


def last_mile_handled(key, handled):
    """True if this slot of this weekly cycle's last mile was already handled, also under
    an older raw (un-rounded) reset time such as last-mile-2026-10-01T16:59:59.557562+00:00-s1."""
    if key in handled:
        return True
    want = re.fullmatch(r"last-mile-(.+?)(-s\d+)?", key)
    for k in handled:
        m = re.fullmatch(r"last-mile-(.+?)(-s\d+)?", k)
        if not (m and want) or m.group(2) != want.group(2):
            continue
        try:
            t = parse_ts(m.group(1))
        except ValueError:
            continue
        if t and t.tzinfo and last_mile_key(t) + (m.group(2) or "") == key:
            return True
    return False


def last_mile_next_slot(now, st=None):
    """Read-only (the quickview's next run, D-204): inside the last stretch, None while the
    current slot's start is still due (not handled yet), else the next slot start, or False if
    the final slot was handled (no more run before the weekly reset, or a week goal before it: nothing
    continues at a limit reset in between). Outside the last stretch: None."""
    w = (read_usage_cache() or {}).get("weekly") or {}
    left = last_mile_left(w.get("resets_at"), now, w.get("percent"))
    if left is None:
        return None
    slot = last_mile_slot(left)
    st = st if st is not None else load_state()
    end = week_aim(w["resets_at"], now).aim
    if not last_mile_handled(last_mile_key(end, slot), st.get("handled") or {}):
        return None
    return _round_reset(end) - (slot - 1) * afclaude_config.SESSION_LENGTH if slot > 1 else False


def last_mile_pass(sid, now, st, args):
    """Once per last-mile slot (one session length, counted back from the weekly reset):
    continue the session when the last mile opens and again at each later slot start, even
    outside the night window, so the remaining quota gets used (D-020). A slot start is a
    start like a session-window start (D-204): it decides by its own check whether or not the
    previous slot's run ended at a limit, and nothing continues at a limit reset in between
    (a slot already handled waits for the next slot; only a slot whose run stopped below the week
    target gets a top-up start, refire_plan, D-368). A limit that has not reset yet makes the
    slot's start wait for that reset. Paused automation (D-234/D-235) holds it like a HOLD.
    Returns the next re-check time after a HOLD, else None. The plan step (last_stretch_plan:
    which slot is due) and the act step (last_stretch_act: the check and the start), as the
    resident runner calls them apart (phase 3a S6)."""
    p = last_stretch_plan(sid, now, st)
    return None if p is None else last_stretch_act(sid, now, st, args, p)


def last_stretch_plan(sid, now, st):
    """The plan step of the last stretch: the slot whose start is due now (in the last stretch,
    not handled yet) -> {key, slot, resets_at}, or a top-up of a handled slot (refire_plan,
    D-368), else None. resets_at: what the slots are counted back from, the weekly reset or a week goal
    before it (week_aim). Reads only (the usage cache)."""
    w = (usage_cache_checked() or {}).get("weekly") or {}
    left = last_mile_left(w.get("resets_at"), now, w.get("percent"))
    if left is None:
        return None
    slot = last_mile_slot(left)
    end = week_aim(w["resets_at"], now).aim
    key = last_mile_key(end, slot)
    if last_mile_handled(key, st["handled"]):
        return refire_plan(now, st, key, slot, w)
    return {"key": key, "slot": slot, "resets_at": end}


# D-368 (owner: "go to 99%, but like really try to hit that and not stop early"): a slot whose run
# stopped while the week is still below the target gets a top-up start in the same slot (key
# <slot key>-r<n>), at most LAST_STRETCH_REFIRES per slot, LAST_STRETCH_REFIRE_GAP after the slot's
# previous start and not in its last LAST_STRETCH_REFIRE_TAIL. Never after a limit hit in the slot
# (D-204: a full session ends the run; only the next slot start decides). The plan step checks the
# state and the cached usage; the act step checks the fresh usage (week < T - 1%, session < 100%).
LAST_STRETCH_REFIRES = 3
LAST_STRETCH_REFIRE_GAP = timedelta(minutes=30)
LAST_STRETCH_REFIRE_TAIL = timedelta(minutes=15)


def refire_when(now, st, key, slot, w):
    """What refire_plan checks before it looks at the run itself (the part shared with the
    quickview's pending top-up, D-224): -> (n, session, earliest) for the slot `key` (start
    handled) when a top-up n can still follow, `earliest` = the first time it could start (the
    previous start + LAST_STRETCH_REFIRE_GAP, or now when that has passed), else None. Not None
    needs: fewer than LAST_STRETCH_REFIRES top-ups so far, the slot's latest start started a run
    (RUN_RESULTS), the cached weekly % below the target - 1, no limit hit since the slot's first
    start, and the slot ends more than LAST_STRETCH_REFIRE_TAIL after `earliest`. Reads only."""
    handled = st.get("handled") or {}
    n = 1
    while f"{key}-r{n}" in handled:
        n += 1
    if n > LAST_STRETCH_REFIRES:
        return None
    first, prev = handled.get(key), handled.get(key if n == 1 else f"{key}-r{n - 1}")
    if not (isinstance(first, dict) and isinstance(prev, dict)) or prev.get("result") not in RUN_RESULTS:
        return None
    t0, at = parse_ts(first.get("at")), parse_ts(prev.get("at"))
    if t0 is None or at is None:
        return None
    earliest = max(now, at + LAST_STRETCH_REFIRE_GAP)
    A = week_aim(w["resets_at"], now)
    end = _round_reset(A.aim) - (slot - 1) * afclaude_config.SESSION_LENGTH
    if end - earliest <= LAST_STRETCH_REFIRE_TAIL:
        return None
    if w.get("percent") is None or float(w["percent"]) >= A.top - 1:
        return None
    if any(t and t >= t0 for t in (usage_stale.ts(x) for x in (st.get("limit_hits") or {}).values())):
        return None
    sess = prev.get("session")
    return (n, sess, earliest) if sess else None


def refire_plan(now, st, key, slot, w):
    """The plan step of a last-stretch top-up (D-368) for the slot `key` whose start was handled:
    -> {key: <key>-r<n>, slot, resets_at, refire: n, session} when one is due now, else None. Due:
    refire_when (gap since the slot's latest start, cap, week below the target, no limit hit, not
    in the slot's last LAST_STRETCH_REFIRE_TAIL) and that run is over (run_active of the id it
    goes on as after a mid-run /clear, D-328: stopped, idle; the transcript doesn't end on a limit
    notice; no turn running in it, a long tool call). Reads only."""
    c = refire_when(now, st, key, slot, w)
    if c is None or c[2] > now:
        return None
    n, sess, _ = c
    cur = current_session(sess, st)     # D-328: after a mid-run /clear the run goes on in the new id
    if run_active(cur, now, st) is not None:
        return None
    path = transcript_path(cur)
    if path and stall_info(last_turn_message(path)):      # the run ended on a limit notice (D-204)
        return None
    if compaction_busy_reason(path, now, subagents=False, sid=cur, st=st):    # a turn still running
        return None
    return {"key": f"{key}-r{n}", "slot": slot, "resets_at": week_aim(w["resets_at"], now).aim, "refire": n,
            "session": sess}


def last_stretch_topup_at(now, st=None):
    """Read-only (the quickview's pending top-up, D-224): inside the last stretch, in a slot whose
    start was handled, the first time a top-up (refire_plan, D-368) could still start, else None
    (no top-up can follow: not in the last stretch, slot start still due, cap / target / limit /
    tail, or the run ended on a limit notice). Whether the run has stopped is not asked here: a
    going run shows as running (run_active). The time is `now` when the gap has passed."""
    w = (read_usage_cache() or {}).get("weekly") or {}
    left = last_mile_left(w.get("resets_at"), now, w.get("percent"))
    if left is None:
        return None
    slot = last_mile_slot(left)
    key = last_mile_key(week_aim(w["resets_at"], now).aim, slot)
    st = st if st is not None else load_state()
    if not last_mile_handled(key, st.get("handled") or {}):
        return None
    c = refire_when(now, st, key, slot, w)
    if c is None:
        return None
    path = transcript_path(current_session(c[1], st))
    if path and stall_info(last_turn_message(path)):      # the run ended on a limit notice (D-204)
        return None
    return c[2]


def refire_blocked(u, now):
    """The act step's check of a top-up (D-368) on the fresh usage: -> why it doesn't start, or None."""
    w, s = (u or {}).get("weekly") or {}, (u or {}).get("session") or {}
    if w.get("percent") is None:
        return "weekly usage unknown"
    t = week_top(u, now)
    if float(w["percent"]) >= t - 1:
        return f"week {float(w['percent']):.0f}% is at the target {t:g}% - 1"
    if s.get("percent") is not None and float(s["percent"]) >= 100:
        return "the session window is at its limit (D-204)"
    return None


def last_stretch_act(sid, now, st, args, p):
    """The act step of the last stretch (the plan `p`, last_stretch_plan): the slot start's own
    check, then the start (handle_fire). -> the next re-check time after a HOLD, else None."""
    key, slot, w = p["key"], p["slot"], {"resets_at": p["resets_at"]}
    if automation_paused(f"the last-stretch slot {key}", sid) or login_waits(f"the last-stretch slot {key}"):
        return now + LAST_MILE_RECHECK
    arm = getattr(args, "arm", False)
    held = skip_for_sprint(sid, key, now, st, arm, "last-stretch slot", pick=True)
    if held:
        return now + SPRINT_ENDING_RECHECK if held == SPRINT_ENDING else None
    head = f"last-stretch slot {key}: "
    action, detail, stall = stall_status(sid, now)
    if action == "WAIT_RESET" and p.get("refire"):     # D-204: a top-up never continues after a limit
        log(f"last-mile: top-up {key} not started: {detail}")
        decided(arm, "HOLD", f"{head}top-up not started, {detail}", sid, head + "top-up not started")
        return now + LAST_MILE_RECHECK
    if action == "WAIT_RESET":
        log(f"last-mile: slot start waits for the limit reset, {detail}")
        decided(arm, "HOLD", f"{head}waits for the limit reset, {detail}", sid, head + "waits for the limit reset")
        return stall["reset"] + RESET_GRACE
    u = fresh_usage(now, force=True)
    why = refire_blocked(u, now) if p.get("refire") else None
    if why:
        log(f"last-mile: top-up {key} not started: {why}")
        decided(arm, "HOLD", f"{head}top-up not started, {why}", sid, head + "top-up not started")
        return now + LAST_MILE_RECHECK
    d = budget_eval(u, now)     # "top": a week goal's (week_goal.Aim)
    log(f"last-mile: {d['reason']}")
    # one row per slot and decision: the slot is re-decided at each recheck until it has started
    dec = "GO" if d["go"] else "POSTPONE" if d.get("postpone") else "HOLD"
    if not decided(arm, dec, head + d["reason"], sid, head):
        return now + LAST_MILE_RECHECK     # fail_stop paused automation: the next pass is held
    if not d["go"]:
        return max(d.get("recheck_at") or now + LAST_MILE_RECHECK, now + timedelta(seconds=POLL_SECONDS)) \
            if d.get("postpone") else now + LAST_MILE_RECHECK
    words = week_goal.finish_words(d["goal"] if d.get("phase") == "before" else None, BERLIN)
    fired = handle_fire(sid, {"uuid": key, "timestamp": now, "prompt": "last_mile", "budget": d["text"],
                              "headroom": d.get("headroom"), "owner_check": True,
                              "refire": p.get("refire"),   # D-368: a top-up (its own cap, not the night's)
                              "pick": True,       # the project: pick_start (3b S4)
                              **({"fields": {"last_stretch_target_pct": f"{d['top']:g}", **words}} if d.get("top") else {}),  # D-681
                              "start_at": _round_reset(w["resets_at"]) - slot * afclaude_config.SESSION_LENGTH,
                              "run_end": _round_reset(w["resets_at"]) - (slot - 1) * afclaude_config.SESSION_LENGTH},
                        d["reason"], st, args)
    return now + start_retry(fired) if fired in (OWNER_BUSY, SPRINT_ENDING, LOGIN_WAITS) else None


# ---------------------------------------------------------------- window start

DB_PAUSE_RECHECK = timedelta(minutes=5)   # a DB pause at a window start: recheck this soon,
                                           # but never past schedule.postpone_deadline (D-202)
HOST_CHECKS_DB = "db_paused"              # host_checks_before_start: the database failed, postpone like a DB pause
HOST_CHECKS_LOGIN = "login"               # ... only the Claude login has expired: wait for the sign-in (D-685)


def host_checks_before_start(now, sid):
    """Phase 5b K6 (docs/phase5b_plan.md §3.6): the blocking host checks (hostcheck.pre_start) right before a
    session-window start's decision. A failing one has paused automation and alerted (failstop) and holds the
    start: -> the HOLD reason. None = go on (all passed). A crash of the check itself is an error too (D-235): fail_stop and hold.
    A database failure (recording the results; the DB error path has retried, reported and alerted it, §7.8) is
    a DB pause like handle_fire's: -> HOST_CHECKS_DB, the caller postpones the start and rechecks (D-202). Nothing but
    an expired login: -> HOST_CHECKS_LOGIN, postponed the same way (D-685)."""
    import sqlite3
    import hostcheck
    import store
    try:
        conn = store.connect()
        try:
            why = hostcheck.pre_start(conn)
        finally:
            conn.close()
    except (store.DBError, sqlite3.Error) as e:
        log(f"window-start {berlin(now)}: the host checks hit a database problem ({type(e).__name__}: {e}); "
            "the start is postponed like a DB pause (D-202)")
        return HOST_CHECKS_DB
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): the start is aborted
        fail_stop("host check failed to run at a session-window start", f"{type(e).__name__}: {e}")
        return f"HOLD: the host check could not run ({type(e).__name__}); automation paused (D-234/D-235)"
    if why is None:
        return None
    if why == claude_auth.WAITS:
        return HOST_CHECKS_LOGIN
    if hostcheck.UNRECORDED in why:      # the database failed too: failstop could not store the pause either
        return (f"HOLD: a host check failed ({why}); the database failed too, so automation may not be paused (the "
                "alert says): this start is held, and the hourly host check pauses once the database is healthy, "
                "if the host still fails (D-235/D-202)")
    return f"HOLD: a host check failed ({why}); automation paused, clear it once the host is fixed (D-257/D-283)"


def window_start_waits(sid, now, key, args):
    """D-685: the session-window start `key` is held for an expired login: postponed like a DB pause (the watcher
    decides it again every LOGIN_RECHECK, host checks, usage, week and timing included, and before the night's next
    session-window start only, D-202/D-203). -> the decision dict."""
    d = {"go": False, "reason": f"HOLD: {claude_auth.WAITS}", "postpone": True}
    deadline, recheck_at = schedule.postpone_deadline(now), now + LOGIN_RECHECK
    decided(getattr(args, "arm", False), "HOLD", f"window start {key}: {d['reason']}", sid)
    if args.now or recheck_at >= deadline:
        progress_note(f"window-start {berlin(now)}: not resumed, {claude_auth.WAITS} "
                      + ("(a run-now start is not retried)" if args.now else
                         "at the night's last session-window start, not retried before the window ends (D-202)"))
        return dict(d, postpone=False)
    defer_window_start(key, sid, recheck_at, d["reason"], deadline, host_checks=True)
    progress_note(f"window-start {berlin(now)}: {claude_auth.WAITS}, decided again every "
                  f"{LOGIN_RECHECK.total_seconds() / 60:g} min until {berlin(deadline)} (D-685)")
    return dict(d, recheck_at=recheck_at)


def window_start_pass(sid, now, args):
    """The session-window-start continue (no stall needed), one decision per session-window start
    of the night (D-202: 23:00 and 04:00): FIRE, a final HOLD, or a POSTPONE (e.g. the user was
    active) that the watcher re-decides at its recheck time (deferred_window_start_pass), but only
    while that is before the night's next session-window start: a later recheck (also any at the
    last start, the run would end after the window end) is skipped; the next session-window start
    decides again. A FIRE dropped for a DB pause (handle_fire -> db_paused) is postponed the same
    way (db_paused's docstring): nothing else makes this start due again before then. Paused
    automation (D-234/D-235) skips the start (a progress note says so); a failed usage reading
    is an error (fresh_usage: alert + pause). A start whose run begins later (planned late,
    postponed) or not at all (held) then pings Claude once so its session window opens on the
    schedule (D-277, window_ping_after). -> the decision dict."""
    arm = getattr(args, "arm", False)
    key = f"manual-now-{now.isoformat()}" if args.now else schedule.start_key(now)
    if automation_paused(f"the session-window start {berlin(now)}", sid):
        d = {"go": False, "reason": f"PAUSED: automation is paused ({paused_reason(sid)})", "postpone": False}
        decided(arm, "HOLD", f"window start {key}: {d['reason']}", sid)
        progress_note(f"window-start {berlin(now)}: not resumed, {d['reason']}; clear it with "
                      f"`{resume_hint(sid)}` once the error is fixed (D-234/D-235)")
        return d
    held = skip_for_sprint(sid, key, now, load_state(), arm, "window start", pick=True)
    if held == SPRINT_SKIP:      # no window ping either: the sprint's own messages open the session windows
        return {"go": False, "reason": "HOLD: a sprint drives the session (D-405)", "postpone": False}
    if held:
        d = {"go": False, "reason": "POSTPONE: a sprint has just ended, its end message comes first", "postpone": True}
        deadline, recheck_at = schedule.postpone_deadline(now), now + SPRINT_ENDING_RECHECK
        if args.now or recheck_at >= deadline:
            progress_note(f"window-start {berlin(now)}: not resumed, a sprint has just ended and its end message is "
                          "still to come " + ("(a run-now start is not retried)" if args.now else
                          "at the night's last session-window start, not retried before the window ends (D-202)"))
            return dict(d, postpone=False)
        defer_window_start(key, sid, recheck_at, d["reason"], deadline, host_checks=True)
        return dict(d, recheck_at=recheck_at)
    if login_waits(f"the session-window start {berlin(now)}"):
        return window_start_waits(sid, now, key, args)
    blocked = host_checks_before_start(now, sid)
    if blocked == HOST_CHECKS_LOGIN:
        return window_start_waits(sid, now, key, args)
    if blocked == HOST_CHECKS_DB:
        d = {"go": False, "reason": "POSTPONE: the host checks hit a database problem (D-202)", "postpone": True}
        deadline = schedule.postpone_deadline(now)
        recheck_at = now + DB_PAUSE_RECHECK
        # no run_log row (decided): the database is what failed; like handle_fire's db_paused, the note says it
        if args.now or recheck_at >= deadline:
            progress_note(f"window-start {berlin(now)}: not resumed, the host checks hit a database problem "
                          + ("(a run-now start is not retried)" if args.now else
                             "at the night's last session-window start, not retried before the window ends (D-202)"))
            return dict(d, postpone=False)
        defer_window_start(key, sid, recheck_at, d["reason"], deadline, host_checks=True)
        progress_note(f"window-start {berlin(now)}: the host checks hit a database problem, postponed to "
                      f"{berlin(recheck_at)} to retry (D-202)")
        return dict(d, recheck_at=recheck_at)
    if blocked is not None:
        d = {"go": False, "reason": blocked, "postpone": False}
        decided(arm, "HOLD", f"window start {key}: {d['reason']}", sid)
        progress_note(f"window-start {berlin(now)}: not resumed, {d['reason']}")
        return d
    u = fresh_usage(now, force=True)
    if u is None and usage_waits_login():
        return window_start_waits(sid, now, key, args)
    if u is None:      # fresh_usage raised the error (alert + pause): no decision on unknown numbers
        d = {"go": False, "reason": "HOLD: usage reading failed (automation paused, D-234/D-235)",
             "postpone": False}
        decided(arm, "HOLD", f"window start {key}: {d['reason']}", sid)
        progress_note(f"window-start {berlin(now)}: not resumed, {d['reason']}")
        return d
    d = budget_eval(u, now)
    log(f"window-start: {d['reason']}")
    deadline = schedule.postpone_deadline(now)
    defer = bool(d.get("postpone") and d.get("recheck_at") and not args.now and d["recheck_at"] < deadline)
    if not args.now and arm:
        try:                                  # score the forecast later (pacing.forecast_errors)
            import pacing
            pacing.record_forecast(d, ((u or {}).get("weekly") or {}).get("resets_at"))
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): the start is aborted
            fail_stop("forecast log failed at a session-window start", f"{type(e).__name__}: {e}")
            progress_note(f"window-start {berlin(now)}: not resumed, the forecast log failed (automation paused)")
            return dict(d, go=False, reason=f"HOLD: forecast log failed ({type(e).__name__})")
    if not decided(arm, *_gate_row(d, defer, args.now, "window start", key, sid)):
        return dict(d, go=False, reason="HOLD: the run_log write failed (automation paused)")
    if d["go"]:
        try:     # D-274: the gate decided WHETHER; the timing decides WHEN (late in the window)
            timing = None if args.now else run_timing(sid, now, u, d)
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): the start is aborted
            fail_stop("run timing failed at a session-window start", f"{type(e).__name__}: {e}")
            progress_note(f"window-start {berlin(now)}: not resumed, the run timing failed (automation paused)")
            return dict(d, go=False, reason=f"HOLD: run timing failed ({type(e).__name__})")
        if not decided(arm, *_timing_row(timing, now, key, sid)):
            return dict(d, go=False, reason="HOLD: the run_log write failed (automation paused)")
        if timing and timing["start"] > now + TIMING_SLACK:
            defer_window_start(key, sid, timing["start"], d["reason"], timing["end"], planned=True)
            progress_note(f"window-start {berlin(now)}: the gate passed, the run starts at {berlin(timing['start'])} "
                          f"(D-274: {timing['reason']} {berlin(timing['end'])}); {d['reason']}")
            window_ping_after(sid, now, key, u, f"the run starts at {_hm(timing['start'])}", args)
            return dict(d, planned=timing["start"])
        stall = {"uuid": key, "timestamp": now, "budget": d["text"], "headroom": d.get("headroom"),
                 "pick": True, "chained": (timing or {}).get("session"),     # the project: pick_start (3b S4)
                 "start_at": schedule.latest_session_start(now) or now, "run_end": session_window_end(now),
                 "owner_check": bool(d.get("last_mile")) and not args.now}   # D-259
        fired = handle_fire(sid, stall, "window start, " + _timing_why(timing) + d["reason"], load_state(), args)
        if fired in START_RETRY_WHY and not args.now:
            why = START_RETRY_WHY[fired]
            recheck_at = now + start_retry(fired)
            if recheck_at < deadline:
                defer_window_start(key, sid, recheck_at, d["reason"], deadline)
                progress_note(f"window-start {berlin(now)}: {why}, postponed to "
                              f"{berlin(recheck_at)} to retry (D-202)")
            else:
                progress_note(f"window-start {berlin(now)}: {why} at the night's last "
                              "session-window start, not retried before the window ends (D-202)")
    elif defer:
        defer_window_start(key, sid, d["recheck_at"], d["reason"], deadline)
        progress_note(f"window-start {berlin(now)}: postponed to {berlin(d['recheck_at'])}, {d['reason']}")
        window_ping_after(sid, now, key, u, f"the start is postponed to {_hm(d['recheck_at'])}", args)
    elif d.get("postpone") and d.get("recheck_at") and not args.now:
        progress_note(f"window-start {berlin(now)}: not resumed, postponed past the night's next session-window "
                      f"start ({berlin(d['recheck_at'])} >= {berlin(deadline)}), skipped to the next "
                      f"session-window start {berlin(schedule.next_session_start(now))} (D-202); {d['reason']}")
        window_ping_after(sid, now, key, u, "the start is held (postponed past the next start)", args)
    else:
        progress_note(f"window-start {berlin(now)}: not resumed, {d['reason']}")
        window_ping_after(sid, now, key, u, "the gate held", args)
    return d


# ---------------------------------------------------------------- --window-start: who starts it, once per start
# Phase 3a S5 (docs/phase3a_plan.md): the resident runner's window_start job starts --window-start
# at the session-window start itself (`--start-key`: the start it planned, which must still be the
# current one; the runner keeps the timing and the 30-min catch-up, runner_start_catchup). Without
# --start-key (by hand; the legacy mode's */30 cron line until phase 3a S9) it acts only when a start
# is due (schedule.due_session_start). Either way a start is decided once: the first caller claims
# its key in the keepalive state's "window_starts" before window_start_pass, and a later caller
# for the same start only logs it. The runner reads the same claims (runner._settled).

WINDOW_STARTS_KEPT = 60                  # st["window_starts"]: about a month of nights


def claim_window_start(key, now, by):
    """Claim the session-window start `key` for this caller (`by`: "runner" or "cron"). -> None
    (claimed: decide it now) or the earlier claim's record (decided already)."""
    disk = load_state()
    starts = disk.setdefault("window_starts", {})
    prev = starts.get(key)
    if prev is not None:
        return prev if isinstance(prev, dict) else {"at": str(prev)}
    starts[key] = {"at": now.astimezone(UTC).isoformat(), "by": by}
    for k in sorted(starts, key=lambda k: str((starts[k] or {}).get("at")))[:-WINDOW_STARTS_KEPT]:
        starts.pop(k, None)
    if not save_state(disk):
        log(f"window-start {key}: its claim was not stored in the DB (kept in data/ALERTS.fallback.md)")
    return None


def window_start_cli(sid, now, args):
    """`keepalive.py --window-start` (module doc; "--window-start" section above). With --start-key
    (the runner): the latest session-window start must be that start, else SystemExit (an error the
    runner reports: alert + pause, D-234/D-257). Without it (cron, legacy mode): nothing unless a
    start is due in this cron slot. --now: a manual start, no claim. -> window_start_pass's
    decision, or None (nothing due, or decided already)."""
    if args.now:
        return window_start_pass(sid, now, args)
    want = getattr(args, "start_key", None)
    if want:
        s = schedule.latest_session_start(now)
        key = schedule.start_key(s) if s is not None else None
        if key != want:
            raise SystemExit(f"--window-start --start-key {want}: at {berlin(now)} the current session-window start "
                             f"is {key or 'none (outside a window)'}; not started (D-257)")
    else:
        if schedule.due_session_start(now) is None:
            return None                  # no session-window start due in this cron slot
        key = schedule.start_key(now)
    prev = claim_window_start(key, now, "runner" if want else "cron")
    if prev is not None:
        log(f"window-start {key}: decided already at {prev.get('at')} (by the {prev.get('by', '?')}); not again")
        return None
    d = window_start_pass(sid, now, args)
    if want:      # the runner: a start planned late or postponed is its deferred_start act (S6), at once
        plan_deferred_act(sid, now)
    return d


# ---------------------------------------------------------------- run timing (D-274, D-275)
# D-274 (owner): "Change it so normal windows alao start at about windowend-filluptim*1.5 or similar
# and make it explicit to not stop until an hour of next window, if immediately after, so no context
# reread if 2 runs in same night". D-275: "Work at a pace to fillup each session, but finish less than
# 1hour before session end to avoid cache rereads." A session-window start whose gate passed fires at
# window end - remaining / rate x run_start_factor (fillup.run_start; the watcher fires it from the
# postponed-start entry, the gate re-checked then), or at once when the run before is still going
# (chained). Every start's continue says to pace the work to the window's end (run_pace.md) and, when
# the next start follows right after, to keep going about an hour into it (run_chain.md).

TIMING_SLACK = timedelta(minutes=1)    # a planned start this close is due now


def session_window_end(t):
    """The end of the session window (schedule.py) a start at t belongs to: its session-window
    start + session_hours; None outside a window."""
    c = schedule.load()
    s = schedule.latest_session_start(t, c)
    return s + c.session if s is not None else None


def _timing_end(end, now, u):
    """The end of the session window `end` as a start's timing at `now` counts it: before a week goal in it, the
    goal's target time (fillup.PACE_AIM_BEFORE before it), else a start planned late would run after the goal (D-681)."""
    import fillup
    reset = ((u or {}).get("weekly") or {}).get("resets_at")
    A = week_aim(reset, now) if reset else None
    return min(end, A.aim - fillup.PACE_AIM_BEFORE) if A is not None and A.phase == "before" else end


def run_timing(sid, now, u, d):
    """D-274: when the session-window start whose gate passed (`d`, on the usage `u`) fires. ->
    fillup.run_start's plan for its session window (start = the window's end - remaining / rate x
    run_start_factor), with chained=True and start=now when a run of this session is still going
    and the session window it uses lasts the whole window (the warm cache: D-274's "2 runs in same
    night"; the run of any task-manager of the registry, running_session, whose project the start
    then keeps, D-281: plan["session"]); None when the start fires at once without a plan (run_start_factor 0; the last
    stretch, which fills the week, D-020/D-259; outside a window). A failure raises."""
    import fillup
    factor = float(afclaude_config.setting("run_start_factor"))
    end = session_window_end(now)
    if factor <= 0 or d.get("last_mile") or end is None:
        return None
    sess = (u or {}).get("session") or {}
    p = fillup.run_start(now=now, window_start=schedule.latest_session_start(now) or now, window_end=_timing_end(end, now, u),
                         session_pct=sess.get("percent"), session_reset=sess.get("resets_at"),
                         rows=_fillup_rows(), factor=factor, ratio=_fillup_ratio(), headroom=d.get("headroom"))
    running = None if p["resets_inside"] else running_session(now)
    if running is not None:
        p.update(start=now, chained=True, session=running, reason="the run before is still going: chained onto it at once")
    return p


def running_session(now, st=None):
    """The task-manager of the registry (rank order) whose run is going right now (run_active), or
    None. A start then is chained onto that run and keeps its project (D-274, D-281); so not one of a paused
    sprint, though its last turn may still go on: the start is another project's then (D-422)."""
    st = st if st is not None else load_state()
    return next((t["session"] for t in registry_sessions() if run_active(t["session"], now, st) is not None
                 and not _sprint_paused(sprint_of(t["session"]))), None)


def _gate_row(d, defer, now_flag, what, key, sid):
    """The run_log row of the budget gate's decision `d` (budget_eval) at the start `key` (S9b):
    (decision, line, session, once). GO / HOLD, or POSTPONE: the start is re-decided later
    (`defer`) or skipped to the next start. Only GO repeats on a retry (a db / owner wait), so only
    it is written once."""
    head = f"{what} {key}: "
    if d["go"]:
        return "GO", head + d["reason"], sid, head
    if defer:
        return "POSTPONE", f"{head}postponed to {berlin(d['recheck_at'])}, {d['reason']}", sid, None
    if d.get("postpone") and d.get("recheck_at") and not now_flag:
        return "POSTPONE", f"{head}postponed past the night's next start, skipped to it, {d['reason']}", sid, None
    return "HOLD", head + d["reason"], sid, None


def _timing_row(timing, now, key, sid):
    """The run_log row of the D-274 timing of a start whose gate passed (S9b): DEFER (the run starts
    later; each re-plan is a new decision) or FIRE (now; once per start, a retry repeats it)."""
    head = f"window start {key}: "
    if timing and timing["start"] > now + TIMING_SLACK:
        return "DEFER", f"{head}the run starts at {berlin(timing['start'])} (D-274: {timing['reason']})", sid, None
    return "FIRE", head + (_timing_why(timing) or "no timing plan, ") + "starts now", sid, head


def _timing_why(timing):
    if not timing:
        return ""
    return "chained onto the running run (D-274), " if timing.get("chained") else \
        f"planned late (D-274: {timing['reason']}), "


def next_start_after(sid, now, u=None):
    """The next start that types into this session after `now`: a planned or postponed
    session-window start (pending_deferral), the next session-window start, the next last-stretch
    slot start; or None."""
    cands = [pending_deferral(sid, now), schedule.next_session_start(now), last_mile_next_start(now, u)]
    later = [t for t in cands if t is not None and t > now + TIMING_SLACK]
    return min(later) if later else None


def planned_next_start(sid, now, u, rows, ratio):
    """D-274: when the next session-window start is expected to fire (the fill-up's "a start
    continues this window anyway"): a planned / postponed one's recheck, else the next
    session-window start's planned start on today's usage (run_start_factor 0: the start)."""
    import fillup
    p = pending_deferral(sid, now)
    if p is not None and p > now:
        return p
    s = schedule.next_session_start(now)
    factor = float(afclaude_config.setting("run_start_factor"))
    end = session_window_end(s) if s is not None else None
    if s is None or end is None or factor <= 0:
        return s
    sess = (u or {}).get("session") or {}
    return fillup.run_start(now=s, window_start=s, window_end=_timing_end(end, s, u), session_pct=sess.get("percent"),
                            session_reset=sess.get("resets_at"), rows=rows, factor=factor, ratio=ratio,
                            headroom=None)["start"]


def _hm(t):
    return t.astimezone(BERLIN).strftime("%H:%M %Z")


def _day_hm(t, now):
    """_hm with the date before it when that isn't today's."""
    t = t.astimezone(BERLIN)
    return (f"{t:%d.%m.} " if t.date() != now.astimezone(BERLIN).date() else "") + _hm(t)


def needed_pace_text(now, end, u):
    """D-477: the session %/h from now to the session stop (session_stop_pct) at the window's end, one short
    sentence after run_pace.md; "" when the session meter can't say (no reading, or a live session window
    that resets elsewhere than at `end`), at the stop already, or in the last quarter of an hour."""
    import fillup
    s = (u or {}).get("session") or {}
    pct, reset, stop, hours = s.get("percent"), s.get("resets_at"), float(session_stop_pct()), (end - now).total_seconds() / 3600
    if reset is not None and reset > now and abs(end - reset) > fillup.CHAIN_GAP:
        return ""
    if reset is not None and reset <= now:
        pct = 0                                 # the window the reading belonged to is over
    if pct is None or pct >= stop or hours < 0.25:
        return ""
    import pace_watch
    return f"From {pct:.0f}% now, {stop:g}% by the window's end takes ~{pace_watch.needed(pct, stop, hours):.0f} session %/h."


def run_pace_text(sid, stall, now, u):
    """D-274/D-275: the pacing lines of a start's continue: fill the session window and finish
    only in its last hour (run_pace.md; the window's end: stall["run_end"], else the end of the
    live session window or now + one session length), and when the next start follows this run
    right away (fillup.chained), keep going about an hour into it (run_chain.md); between the two the
    pace that takes (needed_pace_text). In the last
    stretch (any start in it: a slot, its top-up, a window start, a fill-up, the message after a
    mid-run compaction) run_last_stretch.md takes run_pace.md's place (D-368, D-389): fill the week
    to the target T just before the weekly reset, the session stop doesn't apply, and the week pace
    (last_stretch_pace_text) throttles the load instead of filling the session window."""
    import fillup
    reset = ((u or {}).get("session") or {}).get("resets_at")
    claude_reset = reset if reset and reset > now else now + afclaude_config.SESSION_LENGTH
    end = stall.get("run_end") or claude_reset
    if in_last_mile(now, u or {"weekly": {}}):     # D-389: the week pace, instead of filling the window
        t, week_reset = week_top(u, now), ((u or {}).get("weekly") or {}).get("resets_at")
        A = week_aim(week_reset, now) if week_reset else None
        body = load_prompt("run_last_stretch")
        text = body.format(
            target=f"{t:g}", pace=last_stretch_pace_text(now, u, named="finish" in (prompts.placeholders(body) or ())),
            aim_min=f"{fillup.PACE_AIM_BEFORE.total_seconds() / 60:.0f}",
            **week_goal.finish_words(A.goal if A and A.phase == "before" else None, BERLIN))
    else:
        text = load_prompt("run_pace").format(end=_hm(end), last_hour=_hm(end - fillup.CACHE_HOUR))
        need = needed_pace_text(now, end, u)
        text += f" {need}" if need else ""
    nxt = next_start_after(sid, now, u)
    if fillup.chained(run_end=end, claude_reset=claude_reset, next_start=nxt):
        text += " " + load_prompt("run_chain").format(next=_hm(nxt), until=_hm(nxt + fillup.CACHE_HOUR))
    return text


def _load_advice(load):
    """What a pace of `load` x a typical past run's speed means for the worker load (D-389)."""
    if load is None:
        return "no run rate to compare"
    if load < 0.5:
        return "one worker at a time, Sonnet, keep-warm turns"
    if load < 1.5:
        return "a normal run's load"
    return "more parallel workers than a normal run"


# after the pace before a week goal (D-681), when the text around it doesn't name the goal: an owner's edit of
# prompts/run_last_stretch.md from before its {finish}, and --decide
GOAL_PACE = " The date set for a full week ({at}) counts here, not the weekly reset."


def last_stretch_pace_text(now, u, detail=False, named=False):
    """D-389: the last stretch's pace in one sentence (fillup.last_stretch_pace): the weekly % still
    to fill, by when (the reset, or a week goal before it (week_aim), - fillup.PACE_AIM_BEFORE), the
    resulting weekly %/h and what that
    means for the worker load, measured against a typical past run (the median session-%/h of the
    recent runs x the session-to-week ratio; a failure to read either raises, D-235). The continue
    message of a last-stretch start carries it, --decide with detail=True (how the typical run's
    rate is made up; the continue message leaves that out for the tmux line, TMUX_LINE_MAX).
    named: the text around it says what the week is filled for (GOAL_PACE is then left out)."""
    import fillup
    w, s = (u or {}).get("weekly") or {}, (u or {}).get("session") or {}
    A = week_aim(w["resets_at"], now) if w.get("resets_at") else None
    t, goal = A.top if A else afclaude_config.last_stretch_target(), bool(A) and A.phase == "before"
    p = fillup.last_stretch_pace(now=now, weekly_pct=w.get("percent"), weekly_reset=A and A.aim,
                                 target=t, ratio=_fillup_ratio(), rows=_fillup_rows(),
                                 session_pct=s.get("percent"), session_reset=s.get("resets_at"))
    if p["state"] == "unknown":
        return "Pace: unknown (no weekly usage reading); check `keepalive.py --decide`."
    if p["state"] == "reached":
        return (f"Pace: the week is at {p['weekly_pct']:.0f}%, the target {t:g}% is reached: "
                f"no new work, stop cleanly.")
    if p["state"] == "late":
        return (f"Pace: behind, the target time {_hm(p['aim'])} has passed with +{p['fill']:.0f}% left "
                f"before the {'goal' if goal else 'reset'} at {_hm(p['reset'])}: full load until {t:g}% or a session limit.")
    mins = round(p["hours"] * 60)
    how = (f" ({p['run_weekly']:.1f} weekly %/h = {p['run_rate']:.0f} session %/h, {p['rate_src']}, x ratio "
           f"{p['ratio']:.3g})" if detail else "")
    load = f" ~{p['load']:.1f}x a typical run{how}" if p["load"] is not None else ""
    short = (f" Session ({float(s['percent']):.0f}%, resets {_hm(s['resets_at'])}) too small: full load short of "
             f"its limit." if p["session_short"] else "")
    return (f"Pace: +{p['fill']:.0f}% ({p['weekly_pct']:.0f}% to {t:g}%) by {_hm(p['aim'])} "
            f"({mins // 60}h{mins % 60:02d}m) = {p['pace']:.1f} weekly %/h{load}: {_load_advice(p['load'])}.{short}"
            + (GOAL_PACE.format(at=_hm(A.aim)) if goal and not named else ""))


# ---------------------------------------------------------------- the pace watch (D-698, docs/pace_watch_plan.md)
# The task-manager no longer looks at the usage itself every 30 minutes: after each reading of a run (run_readings_tick)
# pace_watch_tick compares the needed pace with the real one and leaves the run's session ONE line when something is
# to do (pace_watch.step). The state "pace_lines" holds it until the session's next hook takes it (pace_watch.take: the
# next prompt, or the next tool call), which costs the line alone; an idle session is woken for it (the act `pace`) only
# where waiting loses usage, and only while its prompt cache is warm. "pace_watch" is what a session was told.

def pace_goal(now, u):
    """What the run fills right now (pace_watch.Goal), None without a live session window in the usage `u`: the session
    stop at the window's end, fillup's 99% from the fill-up's start on (D-412), less when the week's top comes first; in
    the last stretch or before a week goal the week's pace (last_stretch_pace_text's numbers) in session %."""
    import fillup
    import pace_watch as pw
    s, w = (u or {}).get("session") or {}, (u or {}).get("weekly") or {}
    pct, reset, week = s.get("percent"), s.get("resets_at"), w.get("percent")
    if pct is None or s.get("percent_missing") or reset is None or reset <= now:
        return None
    ratio, rows, top = _fillup_ratio(), _fillup_rows(), week_top(u, now)
    room = max(top - week, 0.0) / ratio if week is not None and not w.get("percent_missing") and ratio > 0 else None
    if room is not None and in_last_mile(now, u):
        p = fillup.last_stretch_pace(now=now, weekly_pct=week, weekly_reset=week_aim(w["resets_at"], now).aim, target=top,
                                     ratio=ratio, rows=rows, session_pct=pct, session_reset=reset)
        limit = min(pct + room, pw.FINAL)
        end = min(reset, p["aim"] if p["aim"] > now else p["reset"])
        share = pct + p["pace"] / ratio * ((end - now).total_seconds() / 3600) if p["state"] == "pace" else limit
        return pw.Goal(min(share, limit), limit, end, (week, top), ratio)
    s = afclaude_config.settings("fillup_enabled", "fillup_factor")
    stop = float(session_stop_pct())
    start = pw.fill_from(reset, pct, fillup.fill_rate(rows)[0], float(s["fillup_factor"])) \
        if s["fillup_enabled"] and stop < pw.FINAL else None
    limit = pw.FINAL if start is not None and now >= start else stop
    if room is not None and pct + room < limit:
        return pw.Goal(pct + room, pct + room, reset, (week, top), ratio)
    return pw.Goal(limit, limit, reset, None, ratio, start)


def running_workers(sid, now, st):
    """The run's subagents at work: agent_runs has them open (a cut-off one stays open for good) and their transcript
    was written within RUN_IDLE."""
    import store
    conn = store.connect()
    try:
        going = {r["agent_id"] for r in store.retrying(lambda: store.list_agent_runs(conn, open_only=True), conn) if r["agent_id"]}
    finally:
        conn.close()
    path = transcript_path(sid)
    files = chain_subagent_files(path, session_chain(sid, st)) if path and going else []
    return sum(1 for f in files if os.path.basename(f)[len("agent-"):-len(".jsonl")] in going
               and now - datetime.fromtimestamp(file_mtime(f), UTC) <= RUN_IDLE)


PACE_LOOKBACK = timedelta(days=14)     # the workers and readings pace_watch.carry_per_worker measures on


def pace_now(sid, now, u, st=None):
    """The pace of the session's run at `now` (pace_watch.Pace): what the watch, --decide and usage_report.py show. None:
    no live session window, or no reading younger than pace_watch.FRESH."""
    import pace_watch as pw
    import run_metrics
    import store
    st = st if st is not None else load_state()
    goal = None if usage_stale.is_stale((u or {}).get("fetched_at"), now, pw.FRESH) else pace_goal(now, u)
    if goal is None:
        return None
    s = u["session"]
    lo = now - PACE_LOOKBACK
    readings = [pw.Reading(r["t"], r["session"], r["session_resets_at"]) for r in run_metrics.load_readings(lo, now)
                if not r["stale"] and r["session"] is not None and r["session_resets_at"] is not None and r["t"] < u["fetched_at"]]
    readings.append(pw.Reading(u["fetched_at"], float(s["percent"]), s["resets_at"]))
    conn = store.connect()
    try:
        workers = [(parse_ts(a), parse_ts(b)) for a, b in store.retrying(lambda: store.subagent_spans(conn, lo), conn)]
    finally:
        conn.close()
    return pw.assess(now=now, readings=readings, goal=goal, workers=running_workers(sid, now, st),
                     per_worker=pw.carry_per_worker(workers, readings)[0], since=latest_run_fire(sid, st, now))


def pace_report(sid, now, u):
    """The pace as --decide and usage_report.py print it: the numbers of the line a run gets, and the state."""
    import pace_watch as pw
    p = pace_now(sid, now, u)
    return "pace: no usage reading young enough, or no session window open" if p is None else \
        f"pace (D-698): {pw.numbers(p, BERLIN)} -> {pw.STATE_WORDS[p.state]}"


def _pace_told(sid, st):
    """What the session, or the one it was cleared from, was told last in this window."""
    told = st.get("pace_watch") or {}
    return next((told[s] for s in session_chain(sid, st) if s in told), None)


def pace_watch_tick(sid, now):
    """One reading further for the session's run: its state, the line to leave it, and the act that wakes it. A run that
    only waits for a timer of its own counts (run_waits); none: what was kept of it goes. Nothing in a sprint (its own
    messages steer it) nor in a fill-up run (its message says all). -> a note."""
    import pace_watch as pw
    st = load_state()
    fire, rec = latest_run_record(sid, st, now)
    path = transcript_path(sid)
    active = sprint_of(sid) is None and (rec or {}).get("prompt") != "fillup" and run_active(sid, now, st) is not None
    going = active or (sprint_of(sid) is None and fire is not None and (rec or {}).get("prompt") != "fillup" and bool(path)
                       and now - fire <= afclaude_config.SESSION_LENGTH and run_waits(sid, path, st, now))
    p = pace_now(sid, now, usage_cache_checked(), st) if going else None
    old = (st.get("pace_lines") or {}).get(sid)
    line = old if old and going and parse_ts(old["until"]) > now else None
    if p is not None:
        told, kind = pw.step(_pace_told(sid, st), p, now)
        if line and p.state not in ("unknown", line["kind"]):
            line = None                                  # over before the session heard of it
        if kind:
            text = pw.PREFIX + " ".join(load_prompt(f"pace_{kind}").format(**pw.fields(p, BERLIN)).split())
            line = {"text": text, "kind": kind, "at": now.isoformat(), "until": p.goal.end.isoformat(), "workers": p.workers}
            log(f"pace: {sid[:8]}: {text}")
        st["pace_watch"] = {**{k: v for k, v in (st.get("pace_watch") or {}).items() if k not in session_chain(sid, st)}, sid: told}
    lines = {k: v for k, v in (st.get("pace_lines") or {}).items() if k != sid and parse_ts(v["until"]) > now}
    st["pace_lines"] = {**lines, sid: line} if line else lines
    if not save_state(st):
        return "the pace could not be stored"            # alerted (§7.8)
    wake = line is not None and _pace_wakes(sid, line, active, now)
    store_act("pace", sid, f"pace-{line['at']}" if wake else None, now if wake else None, now, hold=True)
    return f"pace: {p.state}" if p is not None else ""


def _pace_wakes(sid, line, active, now):
    """The line is worth waking an idle session for: the fill-up's start at once (not when the keep-alive's own fill-up
    run does it), on track not to fill and the target reached with workers running once no hook took it until now."""
    import pace_watch as pw
    if line["kind"] == "fill":
        return active or ((load_fillup().get("plans") or {}).get(sid) or {}).get("status") not in ("wait", "fire", "hold")
    return now - parse_ts(line["at"]) >= pw.WAKE_AFTER and (line["kind"] == "short" or line["kind"] == "reached" and line["workers"] > 0)


def _act_pace(sid, now, args, key):
    """The act: the line typed into the idle session (send_to_idle: never over the owner, never in a turn), unless a hook
    took it meanwhile, the session is closed or its prompt cache has expired."""
    import compact_timing
    import failstop
    import sprint

    def waiting():
        line = (load_state().get("pace_lines") or {}).get(sid)
        return line if line and f"pace-{line['at']}" == key and parse_ts(line["until"]) > _now() else None
    if waiting() is None:
        return None, f"pace {sid[:8]}: told meanwhile, or over"

    def send(plan, check):
        path = transcript_path(sid)
        reqs = compact_timing.scan_cached(path).requests if path else []
        if plan != "send-keys" or not reqs or _now() - reqs[-1].ts > sprint.CACHE_LIFE:
            return "not woken (closed, or its prompt cache has expired)"
        check(again=True)
        line = waiting()
        if line is None:
            return "told meanwhile"
        at = datetime.now(UTC)
        rc, out, err = fire(sid, launch_cwd(None, sid, path), f"[keep-alive] {line['text']}", plan, driver="auto", prompt="pace")
        if rc == 0 and verify_reply(path, at):
            st = load_state()
            if (st.get("pace_lines") or {}).pop(sid, None) is not None:
                save_state(st)
            return "woken"
        found = login_refusal(path, at) if rc == 0 else None
        if found and session_login_expired("the pace message", found, sid, path):
            return claude_auth.WAITS
        if rc == 0 and stall_info(last_turn_message(path)):
            return "the usage limit was hit"
        raise failstop.Failed(f"{sid[:8]} did not answer the pace message",
                              f"rc={rc} (no reply within {VERIFY_TIMEOUT} if rc=0) {out.strip()[:200]} {err.strip()[:300]}".strip())
    why, done = send_to_idle(sid, now, send)
    if why is not None:
        return done, f"pace {sid[:8]}: waits, {why}"     # waiting() ends it once the line is taken or void
    return None, f"pace {sid[:8]}: {done}"


# ---------------------------------------------------------------- window-start ping (D-277)
# D-277 (owner): "The ping can just be a separate session with no context. But check that that
# little usage actually starts window." A session-window start whose run begins later (planned late,
# D-274; postponed) or not at all (the gate held) would leave the Claude session window closed until
# the run or the owner opens one at some other time, so it no longer lines up with the schedule's
# starts (and chained runs, D-274, miss their fresh window). One tiny context-free request (POKE_ARGV:
# Haiku, no tools, no session file) right in the start's cron pass opens it: checked from the
# sampler's data (21.10.), a request while no session window is open opens one at the request time
# floored to 10 min + 5 h, /usage reads alone don't; so it must go out within the start's first
# 10 min. Not sent while a session window is open (no effect), when the run fires at once (it opens
# the window itself), for --now, while paused (the start returns before), with the setting
# window_ping off, or a second time for the same session-window start (the keepalive state's
# "window_pings", keyed by schedule.start_key). Each ping is recorded there with the session reset
# read WINDOW_PING_VERIFY_AFTER later and whether it is the request time floored to 10 min + 5 h,
# and a progress note says so. A ping that fails or doesn't open the window as expected is only
# logged (an ERROR line in the app log + its record; no alert, no pause: D-280, the owner's named
# exception to D-235); the start's own decision is already made and stored.

WINDOW_PING_TIMEOUT = 120                        # seconds for the request
WINDOW_PING_VERIFY_AFTER = timedelta(seconds=90)  # then read the session reset again
WINDOW_PING_SLACK = timedelta(minutes=1)         # reset times jitter by milliseconds
WINDOW_PINGS_KEPT = 30                           # st["window_pings"]: the last pings


def floor_ping(t):
    """The start Claude gives a session window opened by a request at t: t floored to 10 min."""
    return t - timedelta(minutes=t.minute % 10, seconds=t.second, microseconds=t.microsecond)


def window_ping_skip(now, u, args):
    """Why the window-start ping is not sent at `now` on the usage reading `u` (None: send it)."""
    if getattr(args, "now", False):
        return "a manual start (--now)"
    if not afclaude_config.setting("window_ping"):
        return "the setting window_ping is off"
    reset = ((u or {}).get("session") or {}).get("resets_at")
    if reset is not None and reset > now:
        return f"a session window is open until {_hm(reset)}"
    return None


def record_window_ping(key, rec):
    """The ping of the session-window start `key` in the keepalive state's "window_pings" (merged
    into the DB's state; the last WINDOW_PINGS_KEPT). -> stored."""
    disk = load_state()
    pings = disk.setdefault("window_pings", {})
    pings[key] = _jsonable(rec)
    for k in sorted(pings, key=lambda k: str((pings[k] or {}).get("at")))[:-WINDOW_PINGS_KEPT]:
        pings.pop(k, None)
    ok = save_state(disk)
    if not ok:
        log(f"window-ping record {key} not stored in the DB (kept in data/ALERTS.fallback.md)")
    return ok


def _ping_problem(subject, detail):
    """A ping that failed or didn't open the window as expected: an ERROR line in the app log
    only, no alert, no pause (D-280)."""
    log(f"ERROR: {subject}: {detail}")


def window_ping(sid, now, key, u, why, args):
    """D-277: at the session-window start `key` (decided at `now` on the usage reading `u`; `why`:
    the start's outcome), send the context-free ping if no session window is open, then read the
    session reset WINDOW_PING_VERIFY_AFTER later. Dry-run logs only. -> the record, or None when
    nothing was sent."""
    skip = window_ping_skip(now, u, args)
    if skip:
        log(f"window-ping {key}: not sent, {skip}")
        return None
    if key in (load_state().get("window_pings") or {}):
        log(f"window-ping {key}: not sent, already sent for this session-window start")
        return None
    if not getattr(args, "arm", False):
        log(f"WOULD PING (dry-run) {key}: no session window open, {why}")
        return None
    start = schedule.latest_session_start(now) or now
    at = _now()
    rec = {"session": sid, "at": at, "why": why, "window_start": start, "status": "sending"}
    record_window_ping(key, rec)    # claimed before the request: this start never pings twice
    log(f"window-ping {key}: no session window open, {why}: sending the ping")
    try:
        r = host.run_on_host(POKE_ARGV, input=POKE_PROMPT, cwd=host.repo_dir(), env=SCRUBBED_ENV, timeout=WINDOW_PING_TIMEOUT)
        o = json.loads(r.stdout or "{}")
        rec["call"] = call_usage("window_ping", at, o)     # its usage for the sampler's split (usage split §3.2)
        record_window_ping(key, rec)                       # stored at once, not after the verify wait: the sampler may read in between
        problem = None if r.returncode == 0 and not o.get("is_error") else \
            f"rc={r.returncode} is_error={o.get('is_error')} result={str(o.get('result'))[:80]!r} " \
            f"stderr={(r.stderr or '').strip()[:200]!r}"
        found = claude_auth.detect(r.returncode, r.stdout or "", r.stderr or "")
        if found:   # D-320: the dashboard shows it; the ping itself stays unalerted (D-280)
            auth_expired("window-start ping", found)
            problem = f"{claude_auth.SHORT}: {found!r} ({problem})"
        elif problem is None:
            auth_ok("window-start ping")
        rec["cost_usd"] = o.get("total_cost_usd")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:   # ValueError: no JSON, no bridge shape
        problem = f"{type(e).__name__}: {e}"
    if problem:
        rec.update(status="request-failed", error=problem[:300])
        record_window_ping(key, rec)
        _ping_problem("window-start ping failed", f"{key} at {berlin(at)}: {problem[:300]}")
        progress_note(f"window-ping {berlin(at)}: the request failed ({problem[:120]}); the session window may "
                      f"open off the schedule (D-277)")
        return rec
    _sleep(WINDOW_PING_VERIFY_AFTER.total_seconds())
    res = refresh_usage_checked(now=_now())
    if not res.get("ok") or not res.get("usage"):
        rec.update(status="verify-failed", error=(claude_auth.SHORT + ": " if res.get("auth") else "")
                   + usage_failure_detail(res)[:300])
        record_window_ping(key, rec)
        _ping_problem("window-start ping: the usage reading after it failed", f"{key}: {rec['error']}")
        progress_note(f"window-ping {berlin(at)}: sent, but the usage reading after it failed (D-277)")
        return rec
    reset = ((res["usage"] or {}).get("session") or {}).get("resets_at")
    expected = floor_ping(at) + afclaude_config.SESSION_LENGTH
    rec.update(resets_at=reset, expected=expected,
               matched=reset is not None and abs(reset - expected) <= WINDOW_PING_SLACK,
               on_schedule=reset is not None and abs(reset - (start + afclaude_config.SESSION_LENGTH)) <= WINDOW_PING_SLACK)
    rec["status"] = "ok" if rec["matched"] else "unmatched"
    record_window_ping(key, rec)
    line = (f"window-ping {berlin(at)} ({why}): {'opened' if rec['matched'] else 'did NOT open'} the session "
            f"window as expected: it resets {_hm(reset) if reset else 'n/a'}, expected {_hm(expected)}"
            + ("" if rec["on_schedule"] else f", not the schedule's {_hm(start + afclaude_config.SESSION_LENGTH)}")
            + " (D-277)")
    log(line)
    progress_note(line)
    if not rec["matched"]:
        _ping_problem("window-start ping did not open the session window as expected", line)
    return rec


def window_ping_after(sid, now, key, u, why, args):
    """window_ping at the end of a session-window start pass. Never raises: the start's own
    decision is already stored, so an unexpected error in the ping is logged only (D-280: no
    alert, no pause) and the start goes on. -> window_ping's result, or None."""
    try:
        return window_ping(sid, now, key, u, why, args)
    except Exception as e:   # noqa: BLE001 - logged (ERROR line, D-280), never blocks the start
        _ping_problem("window-start ping failed", f"{key}: {type(e).__name__}: {e}"[:500])
        return None


# ---------------------------------------------------------------- postponed window start

DEFER_FILE = os.path.join(STATE_DIR, "keepalive_deferred.json")


def load_deferred():
    return runner_state.load("keepalive.deferred", DEFER_FILE)   # the DB (D-161)


def save_deferred(d):
    runner_state.save("keepalive.deferred", d, DEFER_FILE)


def defer_window_start(key, sid, recheck_at, reason, deadline=None, planned=False, host_checks=False):
    """The session-window-start decision was a POSTPONE (the user was active, ...) or the gate
    passed and the run starts late in its session window (planned=True, D-274): the watcher
    re-decides at recheck_at, still once per session-window start (same dedup key), and only
    before `deadline` (the night's next session-window start, D-202; for a planned start the
    session window's end). host_checks=True: the host checks did not get through (a database
    problem), the recheck runs them first (deferred_act)."""
    d = {k: v for k, v in load_deferred().items() if k == key}   # older starts are over
    d[key] = {"session": sid, "recheck_at": recheck_at.astimezone(UTC).isoformat(), "reason": reason,
              "deferred_at": datetime.now(UTC).isoformat()}
    if deadline is not None:
        d[key]["deadline"] = deadline.astimezone(UTC).isoformat()
    if planned:
        d[key]["planned"] = True
    if host_checks:
        d[key]["host_checks"] = True
    save_deferred(d)


def pending_deferral(sid, now):
    """The recheck time of the postponed session-window start the watcher will still re-decide
    for this session (deferred_window_start_pass), or None. Read-only (the quickview's next run)."""
    if not schedule.in_window(now):
        return None
    key = schedule.start_key(now)
    ent = load_deferred().get(key)
    st = load_state()
    if not ent or not deferral_of(ent, sid, st) or key in st.get("handled", {}):
        return None
    return parse_ts(ent.get("recheck_at"))


def deferral_of(ent, sid, st=None):
    """Review S3 (D-328): the postponed / planned start `ent` is the session `sid`'s when it names
    `sid` or an id `sid` was cleared from (session_chain): an entry stored before a /clear keeps
    its session, the task-manager goes on under the new id and still owns it."""
    return isinstance(ent, dict) and ent.get("session") in session_chain(sid, st)


def deferred_window_start_pass(sid, now, st, args):
    """Watcher side of a postponed session-window start: at its recheck time, decide again and
    fire under the same window-start key, postpone again, or drop it (a final HOLD, or the
    recheck would reach the night's next session-window start or the window end: that start
    decides itself, D-202). A FIRE dropped for a DB pause (handle_fire -> db_paused) is
    postponed again the same way, instead of being dropped with the entry already removed.
    -> the next recheck time or None. The plan step (deferred_plan: which entry, when) and the
    act step (deferred_act: decide again, fire), as the resident runner calls them apart (S6)."""
    p = deferred_plan(sid, now, st)
    if p is None:
        return None
    key, ent, defs = p
    due = parse_ts(ent.get("recheck_at")) or now
    if now < due:
        return due
    return deferred_act(sid, now, st, args, key, ent, defs)


def deferred_plan(sid, now, st):
    """The plan step of a postponed / planned session-window start: drops the entries that are
    over (an older start's, a handled one's) -> (key, entry, all entries) of the current start's
    entry (its recheck_at: when the act step decides again), else None. Another session's entry is
    left alone (each task-manager of the registry plans its own, 3b S3/S4: not this one's to drop);
    one stored under an id this session was cleared from is this one's (deferral_of)."""
    defs = load_deferred()
    if not defs:
        return None
    # the key changes at each session-window start, so an entry is stale from the next start on
    key = schedule.start_key(now) if schedule.in_window(now) else None
    ent = defs.get(key) if key else None
    stale = [k for k in defs if k != key]
    if ent and not deferral_of(ent, sid, st):
        ent = None
    if ent and (key in st["handled"] or key in load_state().get("handled", {})):
        stale.append(key)
        ent = None
    if stale:
        for k in stale:
            defs.pop(k, None)
        save_deferred(defs)
    if not ent:
        return None
    return key, ent, defs


def deferred_waits(sid, now, arm, key, ent, defs):
    """The postponed / planned start `key` is due, but a login has expired (D-685): decided again LOGIN_RECHECK later,
    host checks included, while that is before its deadline; else dropped (D-202). -> the next recheck time or None."""
    recheck_at = now + LOGIN_RECHECK
    if recheck_at < (parse_ts(ent.get("deadline")) or schedule.postpone_deadline(now)):
        ent.update(recheck_at=recheck_at.astimezone(UTC).isoformat(), host_checks=True)
        save_deferred(defs)
        return recheck_at
    defs.pop(key, None)
    save_deferred(defs)
    decided(arm, "HOLD", f"window start {key}: HOLD: {claude_auth.WAITS}, its time is over", sid)
    progress_note(f"window-start (postponed) {berlin(now)}: not resumed, {claude_auth.WAITS} until its time was over "
                  "(D-202); the next session-window start decides again")
    return None


def deferred_act(sid, now, st, args, key, ent, defs):
    """The act step of the postponed / planned start `key` (its entry `ent` of `defs`, due): decide
    again, then fire, postpone again or drop it. -> the next recheck time or None."""
    arm = getattr(args, "arm", False)
    paused = automation_paused(f"the postponed session-window start {key}", sid)
    held = None if paused else skip_for_sprint(sid, key, now, st, arm, "window start (postponed)", pick=True)
    if held:
        recheck_at = now + SPRINT_ENDING_RECHECK
        if held == SPRINT_ENDING and recheck_at < (parse_ts(ent.get("deadline")) or schedule.postpone_deadline(now)):
            ent["recheck_at"] = recheck_at.astimezone(UTC).isoformat()
            save_deferred(defs)
            return recheck_at
        defs.pop(key, None)
        save_deferred(defs)
        if held == SPRINT_ENDING:
            progress_note(f"window-start (postponed) {berlin(now)}: {START_RETRY_WHY[held]} at the night's last "
                          "session-window start, not retried before the window ends (D-202)")
        return None
    if not paused and login_waits(f"the postponed session-window start {key}"):
        return deferred_waits(sid, now, arm, key, ent, defs)
    if not paused and ent.get("host_checks"):   # the start's host checks hit a database problem: run them now
        blocked = host_checks_before_start(now, sid)
        if blocked == HOST_CHECKS_LOGIN:
            return deferred_waits(sid, now, arm, key, ent, defs)
        if blocked == HOST_CHECKS_DB:
            deadline = parse_ts(ent.get("deadline")) or schedule.postpone_deadline(now)
            recheck_at = now + DB_PAUSE_RECHECK
            if recheck_at < deadline:
                ent["recheck_at"] = recheck_at.astimezone(UTC).isoformat()
                save_deferred(defs)
                return recheck_at
            defs.pop(key, None)
            save_deferred(defs)
            progress_note(f"window-start (postponed) {berlin(now)}: the host checks hit a database problem at the "
                          "night's last session-window start, not retried before the window ends (D-202)")
            return None
        if blocked is not None:
            decided(arm, "HOLD", f"window start {key}: {blocked}", sid)
            defs.pop(key, None)
            save_deferred(defs)
            progress_note(f"window-start (postponed) {berlin(now)}: not resumed, {blocked}")
            return None
        ent.pop("host_checks", None)
        save_deferred(defs)
    u = None if paused else fresh_usage(now, force=True)
    if u is None and not paused and usage_waits_login():
        return deferred_waits(sid, now, arm, key, ent, defs)
    if u is None:   # paused, or the usage reading failed (fresh_usage: alert + pause): dropped
        decided(arm, "HOLD", f"window start {key}: the postponed start is dropped, "
                + ("automation is paused" if paused else "the usage reading failed"), sid)
        defs.pop(key, None)
        save_deferred(defs)
        progress_note(f"window-start (postponed) {berlin(now)}: not resumed, "
                      + (f"automation is paused ({paused_reason(sid)})" if paused else
                         "the usage reading failed (automation paused)") + " (D-234/D-235)")
        return None
    d = budget_eval(u, now)
    log(f"window-start (postponed): {d['reason']}")
    # the deadline stored with the entry: the night's next session-window start, or for a start
    # planned late in its session window (D-274) that window's end
    deadline = parse_ts(ent.get("deadline")) or schedule.postpone_deadline(now)
    again = bool(d.get("postpone") and d.get("recheck_at") and d["recheck_at"] < deadline)
    if not decided(arm, *_gate_row(d, again, False, "window start", key, sid)):
        defs.pop(key, None)
        save_deferred(defs)
        return None
    if d["go"]:
        try:     # D-274: still WHEN, on the numbers of now (the owner may have used the session)
            timing = run_timing(sid, now, u, d)
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): the start is aborted
            defs.pop(key, None)
            save_deferred(defs)
            fail_stop("run timing failed at a postponed session-window start", f"{type(e).__name__}: {e}")
            progress_note(f"window-start (postponed) {berlin(now)}: not resumed, the run timing failed "
                          "(automation paused)")
            return None
        if not decided(arm, *_timing_row(timing, now, key, sid)):
            defs.pop(key, None)
            save_deferred(defs)
            return None
        if timing and timing["start"] > now + TIMING_SLACK:
            ent.update(recheck_at=timing["start"].astimezone(UTC).isoformat(), reason=d["reason"], planned=True,
                       deadline=timing["end"].astimezone(UTC).isoformat())
            save_deferred(defs)
            return timing["start"]
        fired = handle_fire(sid, {"uuid": key, "timestamp": now, "budget": d["text"], "headroom": d.get("headroom"),
                                  "pick": True, "chained": (timing or {}).get("session"),   # 3b S4
                                  "start_at": schedule.latest_session_start(now) or now,
                                  "run_end": session_window_end(now),
                                  "owner_check": bool(d.get("last_mile"))},   # D-259
                            "window start (" + ("planned" if ent.get("planned") else "postponed") + "), "
                            + _timing_why(timing) + d["reason"], st, args)
        if fired in START_RETRY_WHY:
            recheck_at = now + start_retry(fired)
            if recheck_at < deadline:
                ent["recheck_at"] = recheck_at.astimezone(UTC).isoformat()
                ent["reason"] = d["reason"]
                save_deferred(defs)
                return recheck_at
            defs.pop(key, None)
            save_deferred(defs)
            progress_note(f"window-start (postponed) {berlin(now)}: "
                          + START_RETRY_WHY[fired] + " at the night's last session-window start, not retried before "
                          "the window ends (D-202)")
            return None
        defs.pop(key, None)
        save_deferred(defs)
        return None
    if again:
        ent["recheck_at"] = d["recheck_at"].astimezone(UTC).isoformat()
        ent["reason"] = d["reason"]
        save_deferred(defs)
        return d["recheck_at"]
    defs.pop(key, None)
    save_deferred(defs)
    if d.get("postpone") and d.get("recheck_at"):
        progress_note(f"window-start (postponed) {berlin(now)}: not resumed, postponed past the night's next "
                      f"session-window start ({berlin(d['recheck_at'])} >= {berlin(deadline)}), skipped to the "
                      f"next session-window start {berlin(schedule.next_session_start(now))} (D-202); {d['reason']}")
    else:
        progress_note(f"window-start (postponed) {berlin(now)}: not resumed, {d['reason']}")
    return None


def _fire_usage():
    """The usage cache at a fire (session/weekly %, reset times, fetch time; the start decision
    just refreshed it), JSON-safe, or None. A failure raises (handle_fire aborts the start)."""
    import run_metrics
    return run_metrics.fire_usage(usage_cache_checked())


def watch_run_usage(sid, now):
    """While a run is going: one extra usage reading per run_metrics.RUN_SAMPLE_EVERY into
    the run readings in the DB (D-207, the fill-time measurement). A failure is an error
    (D-234/D-235: alert + automation paused); the watcher itself goes on."""
    try:
        import run_metrics
        run_metrics.watch_sample(sid, now)
    except Exception as e:   # noqa: BLE001 - reported, never takes the watcher down
        import failstop
        if isinstance(e, failstop.Failed):
            fail_stop(e.why, e.detail)
        else:
            fail_stop("run usage reading failed", f"{type(e).__name__}: {e}")


_PAUSE_LOGGED = {}     # {session or None: the pause reason last logged for its checks} (once per reason)


def automation_paused(what, sid=None):
    """The pause switch (automation_paused, D-234/D-235; failstop.paused(): a DB that can't be
    read counts as paused): the install-wide pause, or (D-244) the pause of the project `sid` is
    the task-manager of. True = don't start `what`; logged once per pause reason. Set by any
    runner's failure (fail_stop) or by hand; the owner clears it (`tasks.py automation resume`,
    a project's with `--project NAME`)."""
    import failstop
    p = failstop.paused(session=sid)
    if not p["paused"]:
        if _PAUSE_LOGGED.pop(sid, None) is not None:
            log("automation_paused cleared" + (f" for {sid[:8]}" if sid else "") + ": autonomous starts resume")
        return False
    reason = p.get("reason") or "no reason given"
    if reason != _PAUSE_LOGGED.get(sid):
        scope = f"the project {p['project']}" if p.get("scope") == "project" else "automation_paused"
        log(f"PAUSED ({scope}), not starting {what}: {reason}; the owner clears it with "
            f"`{_resume_of(p)}`")
        _PAUSE_LOGGED[sid] = reason
    return True


_LOGIN_LOGGED = False     # login_waits: the wait is in the log (once per expiry and process memory, MEMO)


def login_waits(what):
    """D-685: a Claude login has expired (any place: a start needs the usage reading and the session): don't start
    `what`. A normal hold, no failure: the state ends with the sign-in (login_probe_tick). Logged once."""
    global _LOGIN_LOGGED
    if not claude_auth.is_expired(USAGE_STATE_FILE):
        if _LOGIN_LOGGED:
            log("the Claude login works again: starts go on")
            _LOGIN_LOGGED = False
        return False
    if not _LOGIN_LOGGED:
        log(f"HOLD, not starting {what}: {claude_auth.WAITS}")
        _LOGIN_LOGGED = True
    return True


def _resume_of(p):
    import failstop
    return failstop.resume_cmd(p.get("project") if p.get("scope") == "project" else None)


def paused_reason(sid=None):
    """The pause reason for a log line or a note (the strict read; with `sid`, its project's too)."""
    import failstop
    p = failstop.paused(session=sid)
    reason = p.get("reason") or "no reason given"
    return f"project {p['project']}: {reason}" if p.get("scope") == "project" else reason


def resume_hint(sid=None):
    """The command that clears what pauses `sid` now (the install-wide one, else its project's)."""
    import failstop
    return _resume_of(failstop.paused(session=sid))


_DB_PAUSE = None   # the database problem the starts are paused for (logged once per problem)


def db_paused(what):
    """A broken AFClaude database pauses every autonomous start (docs/dashboard_design/07_data_model.md §7.8,
    D-171): store.db_gate checks it (alerting the owner once per episode) and handle_fire does
    not mark the start handled. A stall or last-mile-slot continue is decided again every
    watcher tick, so that alone is enough for it to retry once the database is healthy again.
    A session-window start is different: window_start_pass only runs once, when the cron's
    --window-start call finds it due (schedule.due_session_start, within CRON_STEP of the
    start) -- nothing else makes it due again, so handle_fire reports "db_paused" and its
    caller (window_start_pass, deferred_window_start_pass) must postpone it explicitly
    (defer_window_start) for the watcher to retry it. -> True = don't start."""
    global _DB_PAUSE
    import store
    problem = store.db_gate("keepalive")
    why = runner_state.load_failed()
    if problem is None and why:   # its state couldn't be read (health passed): never start on a default
        problem = store.DBUnavailable(f"the runner state could not be read ({why})", "error")
        problem.escalation = "retried on the next check"
    if problem is None:
        if _DB_PAUSE is not None:
            log("database healthy again: autonomous starts resume")
            _DB_PAUSE = None
        return False
    msg = f"{problem.kind}: {problem}"
    if msg != _DB_PAUSE:
        log(f"PAUSED, not starting {what}: database problem ({msg}); {problem.escalation}")
        progress_note(f"keep-alive paused, not starting {what}: AFClaude database problem ({problem.kind})")
        _DB_PAUSE = msg
    return True


def handle_fire(sid, stall, reason, st, args):
    """One start (a session-window start, a postponed one, a last-stretch slot, a fill-up).
    stall["owner_check"] (a last-stretch start, which doesn't yield to the owner's activity,
    D-259): while the owner holds the session or is typing into its tmux pane (owner_typing) the
    start is not handled and returns OWNER_BUSY, so the caller retries it later.
    -> None (already handled, skipped for an open sprint (D-405), fire cap reached, or it fired / was handled
    below), OWNER_BUSY, SPRINT_ENDING (a sprint just ended: the caller retries it like OWNER_BUSY), LOGIN_WAITS (a Claude
    login has expired, D-685: not handled, retried the same way), "db_paused"
    (dropped without marking handled; a window-start caller must postpone it itself, see
    db_paused's docstring), "paused" (automation_paused: dropped, not handled) or "failed" (the
    start was aborted on an error, D-234/D-235: recorded as start-failed, alerted, automation
    paused; abort_start)."""
    key = stall["uuid"] or str(stall["timestamp"])
    if key in st["handled"]:
        return None
    if getattr(st, "unavailable", False):   # the state is only a default (DB unreadable): decide again later
        log(f"PAUSED, not starting {sid[:8]} ({reason}): the keepalive state could not be read from the database")
        return "db_paused"
    if automation_paused(f"{sid[:8]} ({reason})", sid):
        return "paused"
    if login_waits(f"{sid[:8]} ({reason})"):
        return LOGIN_WAITS
    night = schedule.night(datetime.now(UTC))
    if not stall.get("refire") and st["fires"].get(night, 0) >= MAX_FIRES_PER_WINDOW:   # top-ups: LAST_STRETCH_REFIRES
        log(f"fire cap reached for window ending {night}; not firing")
        return None
    if db_paused(f"{sid[:8]} ({reason})"):
        return "db_paused"
    held = skip_for_sprint(sid, key, _now(), st, getattr(args, "arm", False), "start",    # its caller asked before
                           pick=bool(stall.get("pick")))                                  # its checks: opened since
    if held:
        return SPRINT_ENDING if held == SPRINT_ENDING else None
    pre = None
    if stall.get("pick"):    # 3b S4: the project this start continues, after the gate and the timing
        try:
            pick = pick_start(stall, key, datetime.now(UTC), st, getattr(args, "arm", False))
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): the start is aborted
            abort_start(sid, key, st, reason, "pick", "project pick failed", f"{type(e).__name__}: {e}")
            return "failed"
        if pick is None:
            return None          # HOLD: no project to run (recorded)
        stall["project"] = {k: pick[k] for k in ("project_id", "name", "why")}
        if pick["session"] is None:
            r = _first_start(pick, stall, reason, st, args, key, night)
        else:
            r = _start_session(pick["session"], pick.get("preflight"), stall, reason, st, args, key, night)
        if r not in (OWNER_BUSY, SPRINT_ENDING, LOGIN_WAITS) and args.arm:   # decided (fired, skipped, failed): one run_log row per start
            _pick_logged(key, pick)
        return r
    r = _start_session(sid, None, stall, reason, st, args, key, night)
    if r not in (OWNER_BUSY, SPRINT_ENDING, LOGIN_WAITS) and args.arm and stall.get("prompt") == "fillup":   # no pick: the fill-up's own row
        _fillup_logged(key, sid, reason, st)
    return r


def _start_session(sid, pre, stall, reason, st, args, key, night):
    """handle_fire's start of the session `sid` after the pick (`pre`: its preflight when the pick
    ran it): the preflight, the compaction lock, the owner check, the fire. -> as handle_fire."""
    import failstop
    ok, problems, plan = pre or preflight(sid)
    log(f"preflight: {'ok, plan=' + plan if ok else 'PROBLEMS: ' + '; '.join(problems)}")
    if not ok:
        held = owner_holds(problems)
        if held and stall.get("owner_check"):   # D-259: wait for the owner, don't drop the slot
            log(f"start {key} of {sid[:8]} waits: the owner holds the session ({problems[0]})")
            return OWNER_BUSY
        st["handled"][key] = {"at": datetime.now(UTC).isoformat(), "result": "preflight-failed", "problems": problems,
                              "held": held, **_picked(stall)}
        save_state(st)
        if held:   # the owner has the session (Remote Control, a terminal, mid-turn): a skip, not a failure
            progress_note(f"start {key} of {sid[:8]} skipped: the owner holds the session ({problems[0]}); "
                          "no pause, the next start decides again")
            return None
        progress_note(f"did NOT fire for stall {key}: preflight failed: {problems}")
        fail_stop(f"keep-alive did NOT continue {sid[:8]}: preflight failed", "; ".join(problems))
        return None
    lock = None
    try:
        # a compaction (the watcher's, D-238) may be typing into the session: wait for it (the cron's
        # window-start runs in its own process); the watcher's own starts never overlap one
        lock = session_lock(sid, COMPACT_LOCK_WAIT)
        if lock is None:
            raise failstop.Failed("the session is still busy with a compaction",
                                  f"its lock was held for {COMPACT_LOCK_WAIT} (keepalive_session_{sid[:8]}.lock)")
        # a flow we waited for whose /clear timed out may have landed since (late_clear): the
        # earlier preflight's plan would drive the old id (a run-now ignores the pause, D-282)
        late = note_late_clear(sid, datetime.now(UTC))     # one alert: abort_start's (fix round 3)
        if late:
            raise failstop.Failed(f"{sid[:8]}'s timed-out /clear landed late; not started",
                                  "; ".join([d for _, d in late] + [cleared_refusal(sid) or "the old id is not driven"]))
        # the compaction we waited for may have cleared the session (D-328): start its new id
        # instead (preflight, lock and all), and a failure it paused automation on holds the start
        cur = current_session(sid)
        if cur != sid:
            log(f"start {key}: {sid[:8]} was cleared into {cur[:8]} meanwhile; starting {cur[:8]}")
            release_lock(lock)
            lock = None
            return _start_session(cur, None, stall, reason, st, args, key, night)
        # (run-now runs while automation is paused, D-282: it never checked the pause before the lock either)
        if not stall.get("run_now") and automation_paused(f"{sid[:8]} ({reason}, after the compaction lock)", sid):
            return "paused"
        # a sprint may have been opened while this start waited for the lock (a run-now is the owner's own start;
        # an agent's proposal wake is a run-now too, but waits for the sprint, D-405/D-422: run_now maps "sprint")
        wake = stall.get("proposal_wake")
        if wake and (hold := sprint_hold(_now(), sid)):
            st["handled"][key] = {"at": _now().isoformat(), "result": SPRINT_SKIP, "session": sid, "why": hold[0]}
            save_state(st)
            log(f"start {key}: {hold[0]}")
            return None
        held = None if stall.get("run_now") else skip_for_sprint(sid, key, _now(), st,
                                                                 getattr(args, "arm", False), "start")
        if held:
            return SPRINT_ENDING if held == SPRINT_ENDING else None
        if stall.get("owner_check") and plan == "send-keys":   # D-259: never type into the owner's typing
            why = owner_typing(sid, datetime.now(UTC))           # (a failed tmux read raises: aborted)
            if why:
                log(f"start {key} of {sid[:8]} waits: {why}")
                return OWNER_BUSY
        return _fire_start(sid, stall, reason, st, args, key, night, plan)
    except failstop.Failed as e:
        abort_start(sid, key, st, reason, plan, e.why, e.detail, e.record, stall)
    except Exception as e:   # noqa: BLE001 - any other failure before the continue went out
        abort_start(sid, key, st, reason, plan, "start failed", f"{type(e).__name__}: {e}", stall=stall)
    finally:
        release_lock(lock)
    return "failed"


OWNER_HOLDS = (RC_HELD, OTHER_HELD, "session is busy in another process", "held by an idle interactive process")
OWNER_BUSY = "owner_busy"                    # handle_fire: an owner_check start waits for the owner (D-259)
OWNER_BUSY_RECHECK = timedelta(minutes=5)    # ... and is retried this much later
SPRINT_ENDING = "sprint_ending"              # handle_fire: a sprint just ended, its end message comes first (D-405)
SPRINT_ENDING_RECHECK = timedelta(minutes=2)
LOGIN_WAITS = "login_waits"                  # handle_fire: a Claude login has expired, the start waits for it (D-685)
SPRINT_ENDING_OTHERS = timedelta(minutes=20)  # ... for at most this long in the other projects (sprint_hold)
# handle_fire's answers that make its caller try the start again (start_retry: how much later), and why (the progress note)
START_RETRY_WHY = {"db_paused": "database problem", OWNER_BUSY: "the owner is typing into or holds the session",
                   SPRINT_ENDING: "a sprint has just ended and its end message is still to come",
                   LOGIN_WAITS: claude_auth.WAITS}


def start_retry(fired):
    """How much later a start that handle_fire answered with `fired` (one of START_RETRY_WHY) is tried again."""
    return {"db_paused": DB_PAUSE_RECHECK, OWNER_BUSY: OWNER_BUSY_RECHECK, SPRINT_ENDING: SPRINT_ENDING_RECHECK,
            LOGIN_WAITS: LOGIN_RECHECK}[fired]


PICK_MAX_PASS_OVER = 3   # pick_start passes over at most this many owner-held projects (runner_jobs' budget)


def owner_holds(problems):
    """A preflight refusal because the session is in use (a Remote Control thread, an attached
    terminal or another live process holding it, a busy turn): a normal skip like the
    dispatcher's (task-manager decision 14.10. on D-234/D-235), not a failure. Anything else (the
    host process info unavailable, ...) is a failure."""
    return bool(problems) and all(any(m in p for m in OWNER_HOLDS) for p in problems)


def abort_start(sid, key, st, reason, plan, why, detail="", record=None, stall=None):
    """A start that failed before its continue went out (D-234/D-235): recorded as start-failed
    (handled: not retried), a progress note, and fail_stop (alert, automation paused: no run until
    the owner has looked at it). Nothing more is sent to the session."""
    rec = {"at": datetime.now(UTC).isoformat(), "result": "start-failed", "plan": plan, "reason": reason,
           "session": sid, "error": f"{why}: {detail}"[:500] if detail else why, **_picked(stall or {})}
    if record:
        rec["compaction"] = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in record.items()}
    st["handled"][key] = rec
    save_state(st)
    progress_note(f"start {key} of {sid[:8]} ABORTED ({reason}): {why}; automation paused until the owner "
                  "clears it (D-234/D-235)")
    fail_stop(f"start of {sid[:8]} aborted: {why}", detail + (adopted_hint(sid) if record else ""))


# ---------------------------------------------------------------- project selection at a start (3b S4)
# docs/phase3b_plan.md §2: a session-window start, a postponed / planned one and a last-stretch slot
# (stall["pick"]) continue the project store.pick_project ranks first, decided in handle_fire after
# the gate and the timing; the fill-up continues the session of the run it fills (D-212). The start
# keeps its anchor session (the registry's first unpaused task-manager: its --session, the deferred
# entry, the pause check); only the fire goes to the picked one.

def project_of(sid):
    """The registry row of the project whose task-manager `sid` is, or None. A DB failure raises."""
    import store
    conn = store.connect()
    try:
        return next((t for t in store.retrying(lambda: store.task_managers(conn), conn) if t["session"] == sid), None)
    finally:
        conn.close()


def _picked(stall):
    """The pick's fields for a start's `handled` record: project, why (none for a fill-up)."""
    p = stall.get("project")
    return {"project": p["name"], "why": p["why"]} if p else {}


def _run_log(decision, reason, sid=None, once=None, component="keepalive", actor=None):
    import actions
    import store
    actor = actor or identity.runner_actor("keepalive")
    conn = store.connect()
    try:
        return actions.run_log_add(conn, component, decision, reason, session_id=sid, actor=actor, via="runner",
                                   once=once)
    finally:
        conn.close()


def decided(arm, decision, reason, sid=None, once=None):
    """The run_log row of a decision (S9b; armed only: a dry run writes none), written before the
    decision is acted on. `once`: the identity prefix of a decision a retry repeats (GO, FIRE,
    last-stretch rows). -> True, or False after fail_stop (D-234/D-235: a row that cannot be written
    is an error, never skipped): the caller aborts what it was about to do."""
    if not arm:
        return True
    try:
        _run_log(decision, " ".join(reason.split()), sid, once)
    except Exception as e:   # noqa: BLE001 - reported below
        fail_stop(f"the {decision} row of a start decision could not be written to run_log",
                  f"{reason[:200]}: {type(e).__name__}: {e}")
        return False
    return True


def pick_start(stall, key, now, st, arm):
    """The project the start `key` continues (store.pick_project): the first candidate, but one the
    owner holds (preflight, D-239.1) is passed over while a later candidate exists (at most
    PICK_MAX_PASS_OVER: their preflights are in the start's timeout budget); the last one goes to
    handle_fire's own checks as before (the preflight's skip, the last stretch's wait for the owner).
    A project at a limit is not passed over: limits are account-wide, so another project would hit
    the same one, and the gate has decided on the usage already (D-204: a start right at a reset
    continues). Chained (D-274: a run of the registry is still going, stall["chained"] or
    running_session): that run's project first (D-281).
    -> the candidate (+ "preflight" when it was run here, "line" for the log), or None: HOLD, no
    project to run, recorded as handled (a decision, not an error; the next start decides again; its
    run_log row (armed) is written here). The pick's run_log row is handle_fire's, once the start is
    decided (_pick_logged). A failure raises (the caller aborts the start)."""
    sel = _pick_candidates(stall.get("chained") or running_session(now, st))
    pick, passed = _pass_over(sel["candidates"])
    others = [f"{n}: {w}" for n, w in sel["skipped"]] + passed
    if pick is None:
        why = "no project to run" + (f" ({'; '.join(others)})" if others else " (no project)")
        log(f"start {key}: HOLD, {why}")
        if arm:
            _run_log("HOLD", f"start {key}: {why}")
        st["handled"][key] = {"at": now.isoformat(), "result": "no-project", "why": why}
        save_state(st)
        progress_note(f"start {key}: not started, HOLD: {why} (3b S4)")
        return None
    if passed:
        pick["why"] += "; passed over: " + "; ".join(passed)
    pick["line"] = (f"start {key}: project {pick['name']} "
                    + (f"(task-manager {pick['session'][:8]})" if pick["session"]
                       else "(no task-manager yet: created now, D-281)")
                    + f": {pick['why']}")
    log(pick["line"])
    return pick


def _pick_candidates(chained_sid):
    """store.pick_project with the project of the run `chained_sid` (D-274/D-281) first, read-only.
    A failure raises."""
    import store
    conn = store.connect()
    try:
        tms = store.retrying(lambda: store.task_managers(conn), conn)
        chained = next((t["project_id"] for t in tms if chained_sid and t["session"] == chained_sid), None)
        return store.retrying(lambda: store.pick_project(conn, chained), conn)
    finally:
        conn.close()


def _pass_over(cands):
    """pick_start's choice among the candidates: the first, but one the owner holds (preflight), or
    whose sprint has just ended and waits for its end message, is passed over while a later one
    exists (at most PICK_MAX_PASS_OVER). -> (the candidate, + its "preflight" when it was run, or
    None; the passed-over lines)."""
    passed = []
    for i, c in enumerate(cands):
        if c["session"] is None or i == len(cands) - 1 or len(passed) >= PICK_MAX_PASS_OVER:
            return c, passed
        ending = sprint_hold(_now(), c["session"])
        if ending and ending[1] == "ending":
            passed.append(f"{c['name']}: {ending[0]}")
            continue
        pre = preflight(c["session"])
        if not pre[0] and owner_holds(pre[1]):
            passed.append(f"{c['name']}: the owner holds its session ({pre[1][0]})")
            continue
        return dict(c, preflight=pre), passed
    return None, passed


def start_continues(now, st=None):
    """The task-manager session the next start (a session-window start, a last-stretch slot) would
    continue: pick_start's choice evaluated now, read-only (3c S1; a running run keeps its session,
    D-281). -> the session, or None (no project to run, or the pick's project has no session yet).
    The pick at the start itself may differ (tasks change in between): the start then waits for the
    compaction's session lock. A failure raises."""
    pick, _ = _pass_over(_pick_candidates(running_session(now, st))["candidates"])
    return pick["session"] if pick else None


def _pick_logged(key, pick):
    """The pick's run_log row (PICK), once handle_fire has decided the start (fired, skipped,
    failed; not an OWNER_BUSY wait, retried later: one row per start). The start is handled
    already, so a failed write is not raised (the caller would not re-decide it) but alerted and
    paused (fail_stop, D-235)."""
    try:
        _run_log("PICK", pick["line"], pick["session"])
    except Exception as e:   # noqa: BLE001 - reported below
        fail_stop(f"start {key}: its PICK row could not be written to run_log", f"{type(e).__name__}: {e}")


def _fillup_logged(key, sid, reason, st):
    """The fill-up start's run_log row (FILLUP), once handle_fire has decided it (fired, skipped,
    failed: the outcome is the handled record's result). Not raised, like _pick_logged: alerted and
    paused (D-235)."""
    line = " ".join(f"start {key}: {reason}: {(st['handled'].get(key) or {}).get('result', 'not handled')}".split())
    try:
        _run_log("FILLUP", line, sid)
    except Exception as e:   # noqa: BLE001 - reported below
        fail_stop(f"start {key}: its FILLUP row could not be written to run_log", f"{type(e).__name__}: {e}")


# One tmux send-keys line carries a whole message. The limit is tmux's: the client sends the command's
# arguments to the server in one 16 KiB IPC message, and a longer one is refused ("command too long", seen at
# 16,3xx bytes). So a message stays under this, whatever it is made of; a part that is long and stable goes by
# reference instead (the standing rules: rules_command.md, a long description: D-374), never trimmed.
# (A new session's first message is passed as the claude argument, not typed, but keeps the same bound.)
TMUX_LINE_MAX = 15000
# The message after a /clear (hand-off + notes): bytes kept free for what is only known after the /clear (the
# reset's text, the input that reached the old session: lost_text), and the least room worth a hand-off.
AFTER_CLEAR_RESERVE = 1000
HANDOFF_ROOM_MIN = 2000


def first_start_message(name, path, desc, insert):
    """The message of a project's first start (create_task_manager): manager_first_start.md with the
    project's description (D-301), `insert` after it, and the standing rules (the pointer in this checkout,
    else the guard rule and the command that prints the rest, session_message). A description that would put the line over TMUX_LINE_MAX
    is not inlined (D-374): the line says it is too long and names the command that prints it in full
    (first_start_desc_ref.md); nothing is cut (D-235)."""
    own = rules_hooked(path)

    def build(text):
        return session_message("manager_first_start", project=name, desc=text, path=path,
                               progress=PROGRESS_FILE if own else os.path.join(path, "PROGRESS.md"),
                               insert=insert, hooked=own, repo=path)
    msg = build(desc)
    if len(msg.encode()) <= TMUX_LINE_MAX:
        return msg
    command = f"python3 {prompts.tool_vars(path)['afclaude_dir']}/tasks.py project show {shlex.quote(name)}"
    return build(load_prompt("first_start_desc_ref").format(command=command, size=len(desc.encode())))


def create_task_manager(project, arm=True, insert=None, actor=None):
    """The shared "create this project's task-manager session" helper (phase 3b S1/S4/S5, D-281: a
    project's session is created at its first start, or by work_on_now): a new session id, its
    project's manager_session (project.edit) and its driven_sessions task-manager row (driven.set,
    names.tmux_name) stored first, then ka_resume.sh --new in the project's path with
    manager_first_start.md (the description: the one-off kickstart, D-301; `insert`, e.g. the
    pacing, after it) and the standing rules (the hook pointer in this checkout, else the guard rule and the
    command that prints the rest with the project's own values), then the reply awaited. Anything failing before the launch raises with
    nothing written; anything failing from the writes through the launch (an exception, rc != 0)
    takes the session back off the project and ends its row (_take_back), then raises (D-235). A
    launch that timed out is taken back only if its tmux session does not exist; one that does is
    kept (it may be starting) and raised as an error too, as is a failed tmux check. arm False: the
    name only, nothing written or started. -> {session, tmux, message, rc, out, err, sent_at, reply}
    (reply None: no reply within VERIFY_TIMEOUT, the caller's error)."""
    actor = actor or identity.runner_actor("keepalive")
    import actions
    import store
    sid = str(uuid.uuid4())
    conn = store.connect()
    try:
        row = store.retrying(lambda: store.get_project(conn, project["project_id"]), conn)
        if row is None:        # deleted since the start picked it (project.delete, D-323): no session for it
            raise ValueError(f"project {project['name']!r} (#{project['project_id']}) does not exist any more: "
                             "no task-manager session is created for it")
        if row.get("manager_session"):
            raise ValueError(f"project {project['name']!r} has a task-manager session already: "
                             "not created twice")
        path = project.get("path") or row.get("path") or _project_folder(conn, row, arm, actor)
        project = dict(project, path=path)
        tmux = _free_tmux(conn, sid, "task-manager", project["name"], None, arm, actor)
        desc = row.get("description") or ""
        # D-230: what was written to the project before it had a task-manager goes with its first message
        room = TMUX_LINE_MAX - len(first_start_message(project["name"], path, desc, insert).encode()) - 1
        notes, note_ids = inbox_notes(store.new_project_session(row["id"]), max(room, 0))
        msg = first_start_message(project["name"], path, desc, with_notes(insert, notes))
        if len(msg.encode()) > TMUX_LINE_MAX:       # before anything is stored: tmux would refuse the line
            raise ValueError(f"the first-start message of project {project['name']!r} is {len(msg.encode())} bytes, "
                             f"over the {TMUX_LINE_MAX} tmux can type in one line even with the description "
                             "passed by reference (D-374): the prompts or the project's values are too long")
        out = {"session": sid, "tmux": tmux, "message": msg}
        if not arm:
            return out
        try:
            actions.perform(conn, "project.edit", {"project": project["project_id"], "manager_session": sid},
                            actor=actor, via="runner")
            actions.perform(conn, "driven.set", {"session_id": sid, "kind": "task-manager", "tmux": tmux,
                                                 "project": project["project_id"]}, actor=actor, via="runner")
        except Exception as e:
            _take_back(project, sid, actor, f"storing it failed ({type(e).__name__}: {e})")
            raise
    finally:
        conn.close()
    sent_at = datetime.now(UTC)
    try:
        rc, so, se = fire(sid, path, msg, "resume", new=True, driver="auto", prompt="manager_first_start",
                          actor=actor)
    except subprocess.TimeoutExpired as e:
        if tmux_has(tmux):   # a raise here (the check failed) keeps it too: unknown is not taken back
            raise RuntimeError(f"the launch of the new task-manager of {project['name']!r} timed out ({e}), "
                               f"but its tmux session {tmux} exists: kept on the project, check it") from e
        _take_back(project, sid, actor, f"its launch timed out ({e}) and no tmux session {tmux} exists")
        raise
    except Exception as e:
        _take_back(project, sid, actor, f"its launch failed ({type(e).__name__}: {e})")
        raise
    out.update(rc=rc, out=so, err=se, sent_at=sent_at, reply=None)
    if rc != 0:
        _take_back(project, sid, actor, f"rc={rc}")
        raise RuntimeError(f"the new task-manager of {project['name']!r} did not start (rc={rc}): "
                           f"{(se or so or '').strip()[:300]}; taken back off the project")
    deadline = time.time() + NEW_TRANSCRIPT_WAIT.total_seconds()
    while not transcript_path(sid) and time.time() < deadline:
        time.sleep(5)
    tp = transcript_path(sid)
    out["reply"] = verify_reply(tp, sent_at) if tp else None
    # read only with a reply: without one (no sign-in, D-685) they stay noted and go with the next message
    if note_ids and out["reply"] and not inbox_included(note_ids, f"first start {sid[:8]}"):
        fail_stop("noted inbox messages not marked included",
                  f"messages {note_ids} went to the new task-manager of {project['name']!r}; "
                  "they would go out once more", sid)
    return out


def _project_folder(conn, row, make, actor):
    """The folder of a project made on the dashboard, at its first start (X4): `row`'s folder name under the
    working root, made and stored as its path. Never a folder that is there already (mkdir refuses it, a link
    too): then <name>-2 and so on. make False (a dry run): the name only."""
    import actions
    import store
    name = row.get("folder")
    if not name:
        raise ValueError(f"project {row['name']!r} has no path: its task-manager session can't be created")
    root = actions.get_setting(conn, "working_root")
    if not root:
        raise ValueError(f"project {row['name']!r} needs a folder, but no working root is set")
    if store.folder_name(name) != name:         # never a path part of its own making
        raise ValueError(f"project {row['name']!r} has a bad folder name: {name!r}")
    for i in range(1, 100):
        path = os.path.join(root, name if i == 1 else f"{name}-{i}")
        if conn.execute("SELECT 1 FROM projects WHERE path=?", (path,)).fetchone() or os.path.lexists(path):
            continue
        if not make:
            return path
        try:
            os.mkdir(path)
        except FileExistsError:
            continue
        actions.perform(conn, "project.edit", {"project": row["id"], "path": path}, actor=actor, via="runner")
        return path
    raise ValueError(f"no free folder for project {row['name']!r} under the working root")


def _take_back(project, sid, actor, why):
    """create_task_manager's undo of what it stored, read back from the DB (a write may have landed
    before its call failed): the project's manager_session cleared while it is `sid`, the session's
    live driven_sessions row ended; logged with `why`. A failure of the undo raises (the caller's
    error then says the session was not taken back)."""
    import actions
    import store
    log(f"task-manager {sid[:8]} of {project['name']!r} taken back: {why}")
    conn = store.connect()
    try:
        row = store.get_project(conn, project["project_id"])
        if row is not None and row.get("manager_session") == sid:
            actions.perform(conn, "project.edit", {"project": project["project_id"], "manager_session": ""},
                            actor=actor, via="runner")
        d = store.get_driven_session(conn, sid)
        if d is not None and not d.get("ended_at"):
            actions.perform(conn, "driven.set", {"session_id": sid, "ended_at": store.now_iso()},
                            actor=actor, via="runner")
    except Exception as e:
        raise RuntimeError(f"the task-manager {sid[:8]} of {project['name']!r} could not be taken back after "
                           f"{why}: {type(e).__name__}: {e}") from e
    finally:
        conn.close()


def _first_start(pick, stall, reason, st, args, key, night):
    """handle_fire for a picked project without a task-manager session yet (D-281): it is created
    now (create_task_manager) and this start is its first run, recorded like _fire_start's (a run:
    run_active, the fill-up and run_metrics see it). A failure before the launch aborts the start
    (abort_start), as does a failed or timed-out launch (taken back unless its tmux session exists,
    create_task_manager); no reply after it is an error (fail_stop), as for a continue."""
    now = datetime.now(UTC)
    try:
        pace = run_pace_text("", stall, now, usage_cache_checked())     # D-274/D-275
        if not args.arm:
            c = create_task_manager(pick, arm=False, insert=pace)
            log(f"WOULD CREATE (dry-run): project {pick['name']!r} task-manager {c['session']} tmux {c['tmux']} "
                f"cwd={pick['path']} {c['message']!r}")
            st["handled"][key] = {"at": now.isoformat(), "result": "dry-run", "plan": "new", "reason": reason,
                                  **_picked(stall)}
            save_state(st)
            progress_note(f"DRY-RUN would have created the task-manager of {pick['name']} ({reason})")
            return None
        at_fire = _fire_usage()
        c = create_task_manager(pick, insert=pace)
    except Exception as e:   # noqa: BLE001 - not launched, taken back, or kept after a timed-out launch
        abort_start(pick.get("session") or "-", key, st, reason, "new", "task-manager creation failed",
                    f"{type(e).__name__}: {e}", stall=stall)
        return "failed"
    path = transcript_path(c["session"])
    found = None if c["reply"] else login_refusal(path, c["sent_at"])
    # D-685: the session exists and has its first message; the start waits for the sign-in
    if found and session_login_expired("the start of a session", found, c["session"], path):
        log(f"CREATED task-manager {c['session'][:8]} of {pick['name']!r} (tmux {c['tmux']}): {claude_auth.WAITS}")
        return LOGIN_WAITS
    if not stall.get("run_now") and not stall.get("refire"):   # a run-now (3b S5, D-153) and a last-stretch
        st["fires"][night] = st["fires"].get(night, 0) + 1     # top-up (D-368) are not the night's capped starts
    result = {"at": c["sent_at"].isoformat(), "plan": "new", "rc": c["rc"], "stdout": c["out"], "stderr": c["err"],
              "reason": reason, "session": c["session"], "usage": at_fire, "budget_pct": stall.get("headroom"),
              "prompt": "manager_first_start", "created": True, **_picked(stall),
              "result": "continued-in-place" if c["reply"] else "no-reply-within-timeout"}
    if stall.get("run_end"):
        result["run_end"] = stall["run_end"].isoformat()
    st["handled"][key] = result
    save_state(st)
    log(f"CREATED task-manager {c['session'][:8]} of {pick['name']!r} (tmux {c['tmux']}): {result['result']}")
    progress_note(f"created the task-manager {c['session'][:8]} of project {pick['name']}: {result['result']} ({reason})")
    if not c["reply"]:
        fail_stop(f"the new task-manager of {pick['name']} ({c['session'][:8]}) did not reply",
                  f"no reply within {VERIFY_TIMEOUT} after its first message (tmux {c['tmux']})" + adopted_hint(c["session"]))
    return None


def _fire_start(sid, stall, reason, st, args, key, night, plan):
    """handle_fire after a passed preflight. A failure before the continue goes out raises (the
    caller aborts the start); a failure after it is recorded with the run and raised as an error
    (fail_stop) here."""
    budget = stall.get("budget") or budget_headroom(usage_cache_checked(), datetime.now(UTC))[1]

    path = transcript_path(sid)
    cwd = launch_cwd(None, sid, path)   # 5e: the row's (mapped) cwd; none that exists raises (the start aborts)
    # 3b S4: AFClaude's task-manager (this checkout) gets the hook pointer and this PROGRESS.md; another
    # project's gets the guard rule and the command that prints its rules (manager_project.md with its own values, P3) and its own PROGRESS.md
    own = not cwd or rules_hooked(cwd)
    project = stall.get("project") or project_of(sid)

    def build(insert=None):
        # a session in this repo has its standing rules from the SessionStart hook: only a pointer (D-225)
        return session_message(stall.get("prompt", "continue"), reason=f"{reason}; {budget}",
                               progress=PROGRESS_FILE if own else os.path.join(cwd, "PROGRESS.md"), repo=cwd or None,
                               insert=insert, hooked=rules_hooked(cwd), **(stall.get("fields") or {}))
    # D-274/D-275; a sprint's start or resume carries its own stop rules instead (D-403: the status line)
    pace = "" if stall.get("sprint") else run_pace_text(sid, stall, datetime.now(UTC), usage_cache_checked())
    if project:              # D-301: the project's current name on every continue
        pace = load_prompt("run_project").format(project=project["name"]) + " " + pace
    held, held_ids = inbox_held(sid)     # D-244: held "now" inbox messages go along, to be answered
    notes, note_ids = inbox_notes(sid)   # D-241: the owner's noted inbox messages go along
    insert, insert_sids = start_insert_line(sid)   # 5e: a one-time system line (the cut-over's new paths)
    # D-254/D-261: a night start (not a last-stretch slot or a fill-up) names the due nightly tasks
    # (not a run-now, 3b S5: it is no night start)
    tasks, task_names = (nightly_tasks_due(cwd) if stall.get("prompt", "continue") == "continue"
                         and not stall.get("run_now") else (None, []))
    # 5a A5 (D-188): the project's postponed proposals come back at its next continue; a failure raises (abort)
    postponed = proposals_postponed(project["project_id"], cwd) if project else None
    refused = refusals_open(project["project_id"], cwd) if project else None   # D-425, the same way
    msg = build(with_notes(with_notes(with_notes(with_notes(with_notes(with_notes(with_notes(
        stall.get("insert"), pace), held), postponed), refused), insert), notes), tasks))
    if plan == "send-keys" and len(msg.encode()) > TMUX_LINE_MAX:
        # typed into the running session: tmux would refuse the line, so abort the start before anything goes out
        # (D-235); a resume plan passes the message as an argument and has no such limit (kept as it was)
        raise ValueError(f"the continue of {sid[:8]} is {len(msg.encode())} bytes, over the {TMUX_LINE_MAX} tmux can type "
                         "in one line (the held messages, the notes, the start insert or the nightly tasks are too long)")
    # no compaction at a start any more (D-238): the watcher compacts when a run ends or the session
    # goes idle, while the cache is warm (compaction_pass); a start only waits for a running one
    if not args.arm:
        log(f"WOULD FIRE (dry-run): plan={plan} cwd={cwd} ka_resume.sh --session {sid} {launch_for(sid)} {msg!r}")
        st["handled"][key] = {"at": datetime.now(UTC).isoformat(), "result": "dry-run", "plan": plan, "reason": reason,
                              "session": sid, **_picked(stall)}
        save_state(st)
        progress_note(f"DRY-RUN would have continued {sid[:8]} via {plan} ({reason})")
        return None
    at_fire = _fire_usage()          # the run's start values (run_metrics.py, D-207)
    offset = file_size(path) if held_ids and path else 0   # the held messages' markers come after
    sent_at = datetime.now(UTC)
    if stall.get("sending"):         # a sprint's attempt is on record before anything is typed (a restart in between)
        stall["sending"](msg)
    rc, out, err = fire(sid, cwd, msg, plan, driver="auto", prompt=stall.get("prompt", "continue"))
    errors = []                      # failures after the continue went out: recorded, then raised;
                                     # (subject, detail[, session]): an inbox one pauses only sid's project (D-244)
    if not stall.get("run_now") and not stall.get("refire"):   # a run-now (3b S5, D-153) and a last-stretch
        st["fires"][night] = st["fires"].get(night, 0) + 1     # top-up (D-368) are not the night's capped starts
    log(f"FIRED plan={plan} rc={rc} stdout={out.strip()!r} stderr={err.strip()!r}")
    result = {"at": sent_at.isoformat(), "plan": plan, "rc": rc, "stdout": out, "stderr": err, "reason": reason,
              "session": sid, "usage": at_fire, "budget_pct": stall.get("headroom"),
              "prompt": stall.get("prompt", "continue"), **_picked(stall)}   # + run_end: a mid-run compaction's message (D-307)
    if stall.get("run_end"):
        result["run_end"] = stall["run_end"].isoformat()
    if task_names:
        result["nightly_tasks"] = task_names   # nightly_tasks.track counts the runs that took them along
    if rc == 0 and held_ids:
        result["inbox_now"] = held_ids
        if not inbox_delivered(held_ids, f"{plan}, with the start {key}"):
            errors.append((f"held inbox messages sent with the continue of {sid[:8]} not marked delivered",
                           f"messages {held_ids} went out with {key}; they would go out once more", sid))
    if rc == 0 and note_ids:
        result["inbox_notes"] = note_ids
        if not inbox_included(note_ids, key):
            errors.append((f"inbox notes sent with the continue of {sid[:8]} not marked included",
                           f"messages {note_ids} went out with {key}; they would go out once more", sid))
    reply = verify_reply(path, sent_at) if rc == 0 else None
    found = None if reply or rc != 0 else login_refusal(path or transcript_path(sid), sent_at)
    if rc == 0 and insert_sids and not found:          # a failed launch or a refused turn keeps it for the next start
        result["start_insert"] = insert_sids
        if not start_insert_consumed(insert_sids, key):
            errors.append((f"start insert sent with the continue of {sid[:8]} not marked consumed",
                           f"the start insert of {insert_sids} went out with {key}; it would go out once more", sid))
    if rc == 0 and held_ids:             # D-244: each held message's marker must be in the transcript
        import inbox
        unseen = [i for i in held_ids if not (path and inbox.seen(path, offset, inbox.marker(i)))]
        if unseen:
            result["inbox_unseen"] = unseen
            stored = inbox_failed(unseen, f"sent with the start {key}, but not in the session's transcript")
            errors.append((f"held inbox messages sent with the continue of {sid[:8]} not in its transcript",
                           f"messages {unseen} (start {key})" + ("" if stored else "; the error could not be "
                                                                 "stored on them either"), sid))
    try:
        live = [a for a in agent_entries(sid) if pid_alive(a.get("pid"))]
        result["env"] = [process_env_flags(a["pid"]) for a in live]
    except Exception as e:   # noqa: BLE001 - recorded, then raised as an error below
        result["env_error"] = f"{type(e).__name__}: {e}"[:300]
        errors.append((f"process check after the continue of {sid[:8]} failed", result["env_error"]))
    if reply:
        result["result"] = "continued-in-place"
        result["reply_model"] = (reply.get("message") or {}).get("model")
        log(f"VERIFIED: new assistant message in {sid[:8]} at {reply.get('timestamp')} "
            f"model={result['reply_model']} env={result.get('env')}")
    else:
        result["result"] = "no-reply-within-timeout" if rc == 0 else "launcher-failed"
        log(f"VERIFY FAILED: {result['result']}")
        if not stall.get("sprint"):  # the sprint job retries it a bounded number of times, then fails (sprint_send)
            errors.insert(0, (f"keep-alive continue of {sid[:8]} failed: {result['result']}",
                              f"plan={plan} rc={rc} (no reply within {VERIFY_TIMEOUT} after the continue if rc=0) "
                              f"stdout={out.strip()[:300]} stderr={err.strip()[:500]}" + adopted_hint(sid)))
    waits = False
    if found:                        # D-685: nobody read it
        if not stall.get("sprint"):
            errors.pop(0)            # the missing reply; whatever else went wrong is still an error
        path = path or transcript_path(sid)
        waits = session_login_expired("the start of a session", found, sid, path)
        errors += _refused_start_keeps([i for i in held_ids if i not in result.get("inbox_unseen", [])], note_ids, sid, key, waits)
    if waits:                        # no run began, so this start is not handled: it is made again after the sign-in
        login_cut_mine(sid, path)
        if not stall.get("run_now") and not stall.get("refire"):
            st["fires"][night] -= 1
        result["result"] = LOGIN_WAITS
        log(f"start {key} of {sid[:8]}: {claude_auth.WAITS}")
    else:
        st["handled"][key] = result
    save_state(st)
    progress_note(f"fired continue for {sid[:8]} via {plan}: {result.get('result')} ({reason})")
    for subject, detail, *inbox_sid in errors:
        fail_stop(subject, detail, session=inbox_sid[0] if inbox_sid else None)
    return LOGIN_WAITS if waits else None


def _refused_start_keeps(held_ids, note_ids, sid, key, waits):
    """The inbox messages that went along with a start whose turn was refused for the login: nobody read them, so the
    repeated start takes them along again (waits), else they show why they did not arrive. -> the errors."""
    ok = all([not ids or _inbox_act("inbox.redeliver", ids, reason=claude_auth.WAITS) for ids in
              (held_ids if waits else [], note_ids)] + [waits or not held_ids or inbox_failed(
                  held_ids, "the session is refused for its Claude login, although the sign-in works")])
    return [] if ok else [(f"inbox messages sent with the refused start of {sid[:8]} not put back",
                           f"messages {held_ids + note_ids} went out with {key}, but nobody read them", sid)]


# ---------------------------------------------------------------- fill-up run (D-212)
# After a run ended early (the task-manager stops cleanly at session_stop_pct, D-014), continue it
# once more shortly before the session reset: start = reset - (100 - session %) / rate x
# fillup_factor (fillup.py). D-202 lets runs begin only at session-window starts; the fill-up is the
# owner's explicit exception (D-212): it continues a run's own session window, once per window.

FILLUP_FILE = os.path.join(STATE_DIR, "keepalive_fillup.json")   # {"plans": {session: its current plan},
                                                                  #  "test": a --plan-fillup-test entry}
FILLUP_PREFETCH = timedelta(minutes=2)   # refresh the usage this long before a planned start ...
FILLUP_FRESH = timedelta(minutes=3)      # ... so the start fires at once on numbers at most this old
_FILLUP_LINE = None
_FILLUP_BUSY = {}   # fill-up key -> when to try again after the owner was busy (OWNER_BUSY, D-259)


def load_fillup():
    return runner_state.load("keepalive.fillup", FILLUP_FILE)   # the DB (D-161)


def save_fillup(d):
    runner_state.save("keepalive.fillup", d, FILLUP_FILE)


def _fillup_log(line):
    global _FILLUP_LINE
    if line != _FILLUP_LINE:
        log(line)
        _FILLUP_LINE = line


def _fillup_rows():
    """The run rows (run_metrics.py) for the fill rate; a failure raises (fillup_pass: an error)."""
    import run_metrics
    return run_metrics.read_rows()


def _fillup_ratio():
    """The session->weekly ratio (pacing.py); a failure raises (no default ratio, D-234/D-235)."""
    import pacing
    return float(pacing.ratio_info()[0])


def _limit_hit_in(sid, reset):
    """The session stopped on a limit notice inside the session window ending at `reset`."""
    path = transcript_path(sid)
    stall = stall_info(last_turn_message(path)) if path else None
    t = (stall or {}).get("timestamp")
    return bool(stall and t and reset - afclaude_config.SESSION_LENGTH <= t < reset)


def _fillup_user(now, last_stretch, s):
    """D-018 yield -> (active, recheck_at): unknown sampler data counts as active."""
    if last_stretch and not s["pacing_last_mile_yield"]:
        return False, None
    import pacing
    msu = pacing.minutes_since_user(now)
    if msu is None:
        return True, now + timedelta(minutes=15)
    idle = float(s["pacing_idle_min"])
    return (msu < idle), now + timedelta(minutes=max(idle - msu, 1.0))


def fillup_decision(sid, now, usage=None):
    """The fill-up decision for the current session window (fillup.decide with the live inputs)."""
    import fillup
    import failstop
    s = afclaude_config.settings("fillup_enabled", "fillup_factor", "pacing_idle_min", "pacing_last_mile_yield")
    s["automation_paused"] = failstop.paused(session=sid)["paused"]   # strict (unreadable = paused); D-244: its project too
    u = usage if usage is not None else (usage_cache_checked() or {})
    sess, w = u.get("session") or {}, u.get("weekly") or {}
    reset = sess.get("resets_at")
    st = load_state()
    probe = (reset - timedelta(minutes=1)) if reset else now
    last_stretch = bool(reset) and last_mile_left(w.get("resets_at"), probe, w.get("percent")) is not None
    A = week_aim(w["resets_at"], now) if w.get("resets_at") else None      # D-681: with a goal no fill-up passes its top
    top = A.top if A else afclaude_config.last_stretch_target()
    active, recheck = (False, None)
    if s["fillup_enabled"] and reset and reset > now:
        active, recheck = _fillup_user(now, last_stretch, s)
    rows, ratio = _fillup_rows(), _fillup_ratio()
    return {**fillup.decide(
        now=now, session_pct=sess.get("percent"), session_reset=reset, weekly_pct=w.get("percent"),
        handled=st.get("handled") or {}, rows=rows, ratio=ratio,
        enabled=bool(s["fillup_enabled"]), factor=float(s["fillup_factor"]), paused=bool(s["automation_paused"]),
        # an open sprint is a going run, but its fill-up is not waited for: due, it is skipped (D-405)
        run_active=sprint_of(sid) is None and run_active(sid, now, st) is not None, limit_hit=bool(reset) and _limit_hit_in(sid, reset),
        in_night=bool(reset) and schedule.in_window(probe), in_last_stretch=last_stretch,
        week_target=top if last_stretch else None, week_cap=top if A and A.active else None,     # D-368, D-683
        next_start=planned_next_start(sid, now, u, rows, ratio), user_active=active, user_recheck=recheck,
        budget_fallback=lambda: budget_eval(u, now).get("headroom")), "in_last_stretch": last_stretch}


def _fillup_text(d):
    return (f"fill-up of the session window resetting {berlin(d['reset'])}: ~{d['remaining']:.0f}% left, "
            f"rate {d['rate']:.1f} %/h ({d['rate_src']}), {d['time_min']:.1f} min x {d['factor']:g} -> start "
            f"{berlin(d['start'])}, weekly cost ~{d['cost']:.1f}% (ratio {d['ratio']:.3g})")


def _fire_fillup(sid, now, d, args, test=False):
    what = "TEST fill-up (--plan-fillup-test)" if test else "fill-up run (D-212)"
    stall = {"uuid": d["key"], "timestamp": now, "prompt": "fillup", "headroom": d.get("cost"),
             "budget": (f"budget for this run: the rest of this session window (~{float(d['remaining']):.0f}% "
                        f"session" + (f", ~{d['cost']:.1f}% weekly)" if d.get("cost") is not None else ")")),
             "fields": {"remaining": f"{float(d['remaining']):.0f}", "reset": d["reset"].astimezone(BERLIN).strftime("%H:%M %Z")},
             "run_end": d["reset"],
             "owner_check": bool(d.get("in_last_stretch"))}   # D-259: no yield there, only the owner check
    log(f"{what}: FIRE {d['key']}")
    return handle_fire(sid, stall, f"{what}, session window resets {berlin(d['reset'])}", load_state(), args)


def fillup_test_pass(sid, now, args, test):
    """-> the time to look again (its start while planned, a re-check while held), or None."""
    d = fillup_test_plan(sid, now, test)
    return fillup_test_act(sid, now, args, test, d) if d["status"] == "fire" else d.get("recheck_at")


def fillup_test_plan(sid, now, test):
    """The plan step of a --plan-fillup-test entry: its decision (fillup.decide_test; status
    "fire": the act step fires it); an entry that is done or expired is removed."""
    import failstop
    import fillup
    st = load_state()
    d = fillup.decide_test(now=now, test=test, handled=st.get("handled") or {},
                           paused=failstop.paused(session=sid)["paused"])
    _fillup_log(f"fill-up TEST: {d['status']}: {d['reason']} (start {berlin(d['start'])}, key {d['key']})")
    if d["status"] in ("done", "expired"):
        _fillup_test_over(d)
    return d


def fillup_test_act(sid, now, args, test, d):
    """The act step of a due --plan-fillup-test entry: fire it. -> as fillup_test_pass."""
    import fillup
    _fire_fillup(sid, now, d, args, test=True)
    d = fillup.decide_test(now=now, test=test, handled=load_state().get("handled") or {}, paused=False)
    if d["status"] in ("done", "expired"):
        _fillup_test_over(d)
    return d.get("recheck_at")


def _fillup_test_over(d):
    f = load_fillup()
    f.pop("test", None)
    save_fillup(f)
    progress_note(f"fill-up TEST {d['key']}: {d['reason']}")


def _usage_young(u, now):
    f = (u or {}).get("fetched_at")
    return isinstance(f, datetime) and timedelta(0) <= now - f <= FILLUP_FRESH


def fillup_pass(sid, now, args):
    """Once per watcher minute: plan / fire the fill-up of the current session window (D-212).
    A --plan-fillup-test entry for this session takes precedence. A failure raises (the watcher
    reports it: fail_stop).
    The fire decides on usage at most FILLUP_FRESH old: within FILLUP_PREFETCH of the planned start
    the usage is refreshed ahead, so the run fires AT its start (the watcher wakes then, run()),
    not after a /usage call. -> the time to look again (the planned start, a re-check), or None.
    The plan step (fillup_plan) and the act step (fillup_act), as the resident runner calls them
    apart (phase 3a S6)."""
    test = load_fillup().get("test")
    if isinstance(test, dict) and test.get("session") == sid:
        return fillup_test_pass(sid, now, args, test)
    d, due, fire_now = fillup_plan(sid, now)
    return fillup_act(sid, now, args, d) if fire_now else due


def fillup_plan(sid, now):
    """The plan step of the fill-up (not a test entry): the decision on the usage cache, refreshed
    first when the start is due or within FILLUP_PREFETCH; the plan stored (the quickview's) and
    logged when it changes. -> (the decision, the time to look again or None, fire now)."""
    u = usage_cache_checked() or {}
    d = fillup_decision(sid, now, u)
    if d["status"] == "fire" and now < _FILLUP_BUSY.get(d.get("key"), now):
        return d, _FILLUP_BUSY[d["key"]], False   # the owner was busy: not before then (no /usage call either)
    planned = d["status"] == "wait" and d.get("recheck_at") is not None and d.get("recheck_at") == d.get("start")
    if d["status"] == "fire" and login_waits(f"the fill-up of {sid[:8]}"):
        return d, None, False                # no /usage call either; the next pass decides again (D-685)
    if (d["status"] == "fire" or (planned and d["start"] - now <= FILLUP_PREFETCH)) and not _usage_young(u, now):
        fu = fresh_usage(now, force=True)   # the plan used the cache: decide on fresh numbers
        if fu is None:                       # fresh_usage raised the error (alert + automation paused)
            if d["status"] == "fire":
                return d, None, False        # not fired; the pause holds the next passes
        else:
            u = fu
            d = fillup_decision(sid, now, u)
    f = load_fillup()
    plan = {k: (v.astimezone(UTC).isoformat() if isinstance(v, datetime) else v) for k, v in d.items()}
    plans = f.get("plans") if isinstance(f.get("plans"), dict) else {}
    if plans.get(sid) != plan or "plan" in f:   # one plan per task-manager (3c S1); "plan": the global one before
        f.pop("plan", None)
        f["plans"] = dict(plans, **{sid: plan})
        save_fillup(f)
    _fillup_log(f"fill-up: {d['status']}: {d['reason']}" + (f"; {_fillup_text(d)}" if "start" in d else ""))
    return d, d.get("recheck_at"), d["status"] == "fire"


def fillup_act(sid, now, args, d):
    """The act step of the fill-up (the decision `d`, status fire): the start. -> when to try
    again after the owner was busy (OWNER_BUSY, D-259) or while a sprint ends, else None."""
    fired = _fire_fillup(sid, now, d, args)
    if fired in (OWNER_BUSY, SPRINT_ENDING, LOGIN_WAITS):
        _FILLUP_BUSY[d["key"]] = now + start_retry(fired)
        return _FILLUP_BUSY[d["key"]]
    return None


def plan_fillup_test(sid, remaining, args):
    """--plan-fillup-test: plan ONE fill-up for this session at session reset - remaining / rate x
    fillup_factor, bypassing the run / window / budget conditions (still preflight, dedup,
    automation_paused, db_paused). The running watcher picks it up from the DB (keepalive.fillup)."""
    import fillup
    now = datetime.now(UTC)
    u = fresh_usage(now, force=True) or read_usage_cache() or {}
    reset = (u.get("session") or {}).get("resets_at")
    if not reset or reset <= now:
        sys.exit("no live session window (session resets_at unknown or passed)")
    factor = float(afclaude_config.setting("fillup_factor"))
    p = fillup.plan(reset, 100.0 - float(remaining), _fillup_rows(), factor, _fillup_ratio())
    entry = {"session": sid, "key": fillup.test_key(reset), "reset": reset.astimezone(UTC).isoformat(),
             "start": p["start"].astimezone(UTC).isoformat(), "remaining": float(remaining),
             "rate": p["rate"], "rate_src": p["rate_src"], "factor": factor, "cost": p["cost"],
             "created_at": now.isoformat(), "test": True}
    print(f"TEST fill-up for {sid[:8]}: session reset {berlin(reset)}, remaining {float(remaining):g}%, rate "
          f"{p['rate']:.1f} %/h ({p['rate_src']}), {p['time_min']:.2f} min x {factor:g} -> fire at {berlin(p['start'])}")
    if not args.arm:
        print("dry-run: not scheduled (pass --arm)")
        return
    f = load_fillup()
    f["test"] = entry
    save_fillup(f)
    log(f"fill-up TEST scheduled: {entry}")
    progress_note(f"fill-up TEST scheduled for {sid[:8]} at {berlin(p['start'])} (reset {berlin(reset)}, "
                  f"~{float(remaining):g}% left); the running watcher fires it")
    print(f"scheduled (DB: keepalive.fillup); the running watcher fires it at {berlin(p['start'])}")


# ---------------------------------------------------------------- compaction = hand-off + /clear (D-144, D-233, D-234, D-238, D-307, D-328)
# "Compaction" names the whole save-and-reset flow (D-328: the owner's word for it); the reset is
# `/clear`, not `/compact` any more (D-328, after the D-305 review of 02.11.: the session worked from
# its hand-off, not from the summary). The names (compaction_pass, the state's "compactions", the
# settings compaction_enabled / compaction_threshold_tokens, the prompts compact_*.md) stay as the
# DB, the runner and the quickview read them; the texts the owner and the session see say
# "cleared after a hand-off".
# When (D-238, replacing D-191/D-218's "at a start, by the conversation's age"): the watcher resets
# the task-manager while its prompt cache is still warm, (a) right when a keep-alive run has ended
# (D-224) and (b) after compact_timing.IDLE_AFTER (50 min) without a request, shortly before the
# 1-hour cache expires (this also covers the owner's daytime chats), each only if its context is at
# or above its own clearing point (compact_timing.clearing_point, D-608/D-701: what the session started
# with plus a calculated room; or the fixed size the owner set in compaction_threshold_tokens), and (c)
# during a run (D-307: "mid-run", D-328: also with /clear), at the first idle point once the context
# passed that threshold, unless compact_timing.mid_run_hold says no (the owner's message within 10
# min); (c) needs only the session itself idle at its prompt: background subagents may still be
# working (the task-manager almost always waits on them) and the hand-off lists them as in flight;
# that they survive the /clear and notify the new session is NOT verified live yet (review of 05.11.:
# check it before relying on it mid-run); their transcripts stay under the old id's directory, which
# the busy checks and run_active read through the "cleared" chain. compaction_pass()
# looks once a minute (run()) and holds while a run uses the session
# (run_active; except for (c)), a turn (for (a)/(b) also a subagent) is running, the owner is typing (an attached terminal with recent keystrokes,
# a draft in the input box, a dialog open), the owner holds the session elsewhere (preflight: Remote
# Control, another process), the session isn't live in our tmux session, it stopped at a limit or
# its session limit is nearly used up, or a start that types into it is due within COMPACT_GUARD
# (the start uses the warm cache; the run's end resets it). How: compact_with_handoff(), then the
# hand-off goes back:
#   1. once the session's turn has ended (up to COMPACT_IDLE_WAIT), types the save prompt
#      (prompts/session_end_save.md) and waits for the session's NEW hand-off in the DB
#      (afclaude_handoff / tasks.py handoff write; up to SAVE_TIMEOUT). The hand-off is written
#      directly before the reset (D-233), so it also holds the owner's interactive chats; a
#      reply without one (e.g. the session pointing at a hand-off it wrote before the prompt) gets
#      the save prompt re-sent once, saying no new hand-off was found (session_end_save_retry.md);
#      then (refresh_stale_handoff, D-307) waits for a turn that started after the hand-off (a
#      subagent's task notification, the owner's message; up to COMPACT_TURN_WAIT) and, if
#      anything reached the session after the hand-off was written (inputs_since), asks for it
#      again (session_end_save_refresh.md: a hand-off newer than the out-of-date one), at most
#      HANDOFF_REFRESHES times;
#   2. once the session's turn has ended (up to COMPACT_TURN_WAIT), types `/clear` and waits (up to
#      CLEAR_TIMEOUT) until Claude Code goes on under a new session id (clear_session): the same
#      process's registry entry (~/.claude/sessions/<pid>.json) names a new sessionId AND that
#      session's new transcript, in the same project directory, holds the `/clear` command entry
#      written after the send. Right then the link old -> new goes into the keepalive state's
#      "cleared" chain (store_clear_link, before anything else can fail; run_active /
#      latest_run_fire / run_metrics follow it so a mid-run reset keeps its run; from then on
#      cleared_refusal keeps anything from driving the old id; links are never pruned). Then the
#      new id's send lock is taken (D-262) and move_cleared moves the bookkeeping to the new id
#      (the session.cleared action: the driven_sessions row with the tmux name, the project's
#      manager_session, the inbox messages on their way). A failure from the link on is not rolled
#      back: the alert names both ids and `keepalive.py --follow-clear OLD NEW` (follow_by_hand);
#   3. sends prompts/compact_after.md with that hand-off (prompts/compact_resume.md) into the new
#      session: it answers "READY" without starting work; the hand-off is consumed. After a mid-run
#      reset it gets prompts/compact_after_run.md instead (mid_run_text: the run's budget now, the
#      end of its window, its pacing): the run goes on with the hand-off's next steps. A mid-run
#      reset is no run end (run_active). The SessionStart hook (matcher `clear`) loads the standing
#      rules into the new session (D-225).
# A session that got busy before the save prompt went out (step 1) is no failure: nothing was sent, so the
# attempt ends as a hold (_compaction_held), leaves no record, and the next check decides again; a cache that
# expires meanwhile is recorded "missed" (compact_timing.decide).
# Any failure or timeout on the way (a session busy after the save, no new hand-off, a hand-off still out of date
# after HANDOFF_REFRESHES asks, a send failure, not exactly one live process holding the session, no
# new session after /clear, the bookkeeping not moved, the saved hand-off not found, no reply, a DB
# error) is an error (D-234/D-235): the flow stops right there (no /clear after a failed save), the
# attempt is recorded (the keepalive state's "compactions", one per activity: never retried),
# alerted, and automation is paused until the owner has looked at it. An older hand-off is never
# injected in place of a fresh one; a failure past the /clear leaves the new session without it,
# and the alert and the progress note say how to give it back (handoff_give_back). Input that
# reached the session between the last hand-off check and the /clear is named in the resume text
# (lost_text). The session lock (session_lock) keeps the flow and a start from typing into
# the session at the same time (the new id's lock too, from before the follow to the reply): a
# start (the cron's window-start) waits for a running flow up to COMPACT_LOCK_WAIT, then is aborted.

CLEAR_TIMEOUT = timedelta(minutes=2)        # wait this long for the new session after /clear, then: error
CLEAR_COMMAND = "/clear"
COMPACT_IDLE_WAIT = timedelta(minutes=5)    # before the save: wait this long for a busy session to finish its turn, then: a hold
COMPACT_TURN_WAIT = timedelta(minutes=10)   # after the save: wait this long for a turn (a task notification) to end before /clear, then: error
HANDOFF_REFRESHES = 3                       # a hand-off made stale by new input is asked for again at most this often, then: error
COMPACT_QUIET = timedelta(seconds=30)       # idle = transcript unchanged this long + the turn ended
COMPACT_POLL = 10                           # seconds
SAVE_TIMEOUT = timedelta(minutes=10)        # wait this long for the hand-off after the save prompt, then: error
TASKS_PY = os.path.join(host.repo_dir(), "tasks.py")   # a host path: named in messages to sessions
COMPACT_GUARD = timedelta(minutes=40)       # no compaction this close before a start that types into the session
COMPACT_LOCK_WAIT = timedelta(minutes=40)   # a start waits this long for a running compaction, then: error
COMPACT_SESSION_RESERVE = 3.0               # session % the save turn and the first turn after the reset need (~2 %, D-238)
OWNER_QUIET = timedelta(minutes=10)         # keystrokes in an attached terminal this recent: the owner is typing
OWNER_TYPES = "the owner typed in a terminal"   # owner_typing's reason for those keystrokes (a sprint: no alert)
SUBAGENT_QUIET = timedelta(minutes=5)       # a subagent transcript written this recently: still working
COMPACTIONS_KEPT = 30                       # st["compactions"]: the last attempts (and missed ones)
LONG_ABOVE = timedelta(hours=1)             # above the threshold this long and never idle: noted (note_long_above)
AFTER_CLEAR_WAITS = "waits-login"     # a compaction's record: cleared, its message with the hand-off was refused (D-685)
COMPACT_STARTED = ("running", "compacted", "failed", AFTER_CLEAR_WAITS)   # an attempt that typed into the session
SESSION_LOCK_DIR = os.environ.get("KEEPALIVE_LOCK_DIR", STATE_DIR)
TRIGGER_TEXT = {   # trigger -> (the save prompt's why, the resume text's when)
    "run-end": ("the run is over", "right after the run ended"),
    "idle": ("you have been idle for 50 min and your prompt cache expires soon", "while it was idle"),
    "mid-run": ("your context passed the threshold during the run (D-307); the run goes on right "
                "after the reset", "during the run, when its context passed the threshold"),
}


def _compaction_settings():
    """-> {compaction_enabled, compaction_threshold_tokens: the owner's fixed clearing point, None for "auto" (each
    session's own, compact_timing.clearing_point)}."""
    cfg = afclaude_config.settings("compaction_enabled", "compaction_threshold_tokens")
    fixed = cfg["compaction_threshold_tokens"]
    return dict(cfg, compaction_threshold_tokens=None if fixed == "auto" else int(fixed))


def session_lock(sid, wait=timedelta(0)):
    """The session's send lock (a file lock in SESSION_LOCK_DIR): a compaction holds it from the
    save prompt to the hand-off's reply, a start while it sends. -> the open lock (release it with
    release_lock), or None if another process still held it after `wait`."""
    os.makedirs(SESSION_LOCK_DIR, exist_ok=True)
    fh = open(os.path.join(SESSION_LOCK_DIR, f"keepalive_session_{sid[:8]}.lock"), "w")
    deadline = time.time() + wait.total_seconds()
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            left = deadline - time.time()
            if left <= 0:
                fh.close()
                return None
            time.sleep(min(5.0, left))


def release_lock(fh):
    if fh is not None:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


class LaunchCwdError(RuntimeError):
    """A session has no launch cwd that exists on the host (5e, X6 review): an error (D-235), never the
    repo in its place."""


class LaunchCwdGone(LaunchCwdError):
    """The launch cwd was checked and is not there (or the kit has it outside the allowed roots); a plain
    LaunchCwdError also covers one that could not be checked (bridge down, timeout, an old kit)."""


def check_host_dir(path):
    """Raise LaunchCwdGone when the host directory `path` is not there, LaunchCwdError when that could not be
    checked; return when it exists. On the host, and in the container for a path at or under the repo
    (host.local_path), the directory is looked at; any other path in the container is asked of the kit with
    its read-only `doc-files read` (txsource.dir_exists; D-338: no new host command, nothing written). A
    directory outside the kit's allowed roots counts as not there: ka_resume.sh takes only one under them."""
    p = os.path.normpath(path)
    repo = host.repo_dir()
    if not host.in_container() or p == repo or p.startswith(repo + os.sep):
        try:
            there = stat.S_ISDIR(os.stat(host.local_path(p)).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            there = False
        except OSError as e:
            raise LaunchCwdError(f"{p} could not be checked: {e}") from None
        if not there:
            raise LaunchCwdGone(f"{p} is not an existing directory")
        return
    try:
        there = txsource.dir_exists(p)
    except (txsource.TxError, host.HostKitError, subprocess.TimeoutExpired, OSError) as e:
        raise LaunchCwdError(f"{p} could not be checked on the host: {type(e).__name__}: {e}") from None
    if not there:
        raise LaunchCwdGone(f"{p} is not an existing directory under the allowed roots")


def launch_cwd(conn, session_id, path=None):
    """The cwd a launch of `session_id` runs in (5e, X6 review): its driven_sessions row's cwd (every launch
    writes it, phase 5d X1; a move or restore rewrites it through the path map, while the transcript keeps
    its old cwd, X0); only a row without one (or no row) takes the transcript's last recorded cwd (`path`,
    default transcript_path). It must exist on the host (check_host_dir). Neither, or a missing directory:
    LaunchCwdError (D-235), never the repo instead. `conn` None: a connection of its own."""
    import store
    own = conn is None
    conn = store.connect() if own else conn
    try:
        row = store.get_driven_session(conn, session_id)
    finally:
        if own:
            conn.close()
    cwd, src = (row or {}).get("cwd"), "its driven_sessions row"
    if not cwd:
        path = path if path is not None else transcript_path(session_id)
        cwd, src = (last_message(path) or {}).get("cwd") if path else None, "its transcript"
    if not cwd:
        raise LaunchCwdError(f"session {session_id[:8]} has no launch cwd: none on its driven_sessions row "
                             "and none recorded in a transcript")
    try:
        check_host_dir(cwd)
    except LaunchCwdError as e:
        raise type(e)(f"session {session_id[:8]}: the launch cwd from {src}: {e}") from None
    return cwd


def session_idle(path, now=None):
    """The session finished its turn: the transcript has not changed for COMPACT_QUIET and its last
    user/assistant entry ends a turn (assistant end_turn, a limit notice, a compaction summary or a
    local slash command's output); a transcript-only entry starts no turn, so it is looked past
    (last_turn_message). No transcript: nothing to wait for."""
    if not path or not os.path.exists(path):
        return True
    now = now or datetime.now(UTC)
    if now - datetime.fromtimestamp(file_mtime(path), UTC) < COMPACT_QUIET:
        return False
    last = last_turn_message(path)
    if last is None or last.get("isCompactSummary"):
        return True
    m = last.get("message") or {}
    if last.get("type") == "assistant":
        return m.get("model") == "<synthetic>" or m.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens")
    return message_text(last).lstrip().startswith(("<local-command", "<command-name>"))


def wait_idle(path, wait=None):
    """Wait up to `wait` (default COMPACT_IDLE_WAIT) for the session to finish its turn. -> True
    (idle) / False."""
    deadline = time.time() + (COMPACT_IDLE_WAIT if wait is None else wait).total_seconds()
    while not session_idle(path):
        if time.time() >= deadline:
            return False
        time.sleep(COMPACT_POLL)
    return True


def compaction_busy(sid, what, wait=None):
    """The session was still mid-turn after `wait` (default COMPACT_IDLE_WAIT; `what`: before which step)."""
    log(f"compaction: {sid[:8]} still busy after {COMPACT_IDLE_WAIT if wait is None else wait} ({what})")
    return {"status": "busy", "busy_before": what}


def context_tokens(path):
    """The context of the transcript's last request (input + cache writes + cache reads), or None."""
    import compact_timing
    reqs = compact_timing.scan(path).requests if path and os.path.exists(path) else []
    return reqs[-1].context if reqs else None


def first_context(path):
    """The context of the transcript's first request (after a /clear: what the new session started
    with, the hand-off message's turn), or None."""
    import compact_timing
    reqs = compact_timing.scan(path).requests if path and os.path.exists(path) else []
    return reqs[0].context if reqs else None


def clear_marker(path, since):
    """The `/clear` command entry Claude Code writes at the top of the new session's transcript,
    newer than `since` (5 s of clock slack), or None."""
    if not path or not os.path.exists(path):
        return None
    floor = since - timedelta(seconds=5)
    for e in iter_entries(path):
        if e.get("type") == "user" and message_text(e).lstrip().startswith(f"<command-name>{CLEAR_COMMAND}</command-name>"):
            ts = _entry_ts(e)
            if ts and ts >= floor:
                return e
    return None


def cleared_into(pid, sid, since):
    """D-328: the session the process `pid` went on with after `/clear`: its registry entry names a
    session other than `sid` and that session's transcript holds the `/clear` entry newer than
    `since`. -> {session, path, at} or None (not yet)."""
    new = session_entry(pid).get("sessionId")
    if not isinstance(new, str) or new == sid or not re.fullmatch(SESSION_RE, new):
        return None
    path = transcript_path(new)
    hit = clear_marker(path, since)
    return {"session": new, "path": path, "at": _entry_ts(hit)} if hit else None


def clear_session(sid, cwd, path):
    """D-328: send `/clear` into our live tmux session and wait until Claude Code goes on under a new
    session id (cleared_into: the same process's registry entry and the new transcript's `/clear`
    entry). The context before it (pre_tokens) is the old transcript's last request.
    -> dict status: cleared (+ new_session, new_path, done_at, pid, pre_tokens) | busy (still
    mid-turn after COMPACT_TURN_WAIT: a turn that started after the save, e.g. a task notification,
    D-307) | no-process (not exactly one live process holds the session: nothing is typed) |
    timeout (no new session within CLEAR_TIMEOUT) | send-failed. Only "cleared" lets the flow go on
    (compact_with_handoff)."""
    if not wait_idle(path, COMPACT_TURN_WAIT):
        return compaction_busy(sid, "before /clear", COMPACT_TURN_WAIT)
    pids = sorted(registry_holders(sid))
    if len(pids) != 1:
        log(f"compaction: {len(pids)} live processes hold {sid[:8]} ({pids}); no /clear")
        return {"status": "no-process", "error": f"live processes holding the session: {pids or 'none'}"}
    pid, pre = pids[0], context_tokens(path)
    since = datetime.now(UTC)
    rc, out, err = fire(sid, cwd, CLEAR_COMMAND, "send-keys", driver="auto", prompt="clear")
    log(f"compaction: sent /clear to {sid[:8]} (pid {pid}) rc={rc} stdout={out.strip()!r} stderr={err.strip()!r}")
    if rc != 0:
        return {"status": "send-failed", "sent_at": since, "rc": rc,
                "error": f"rc={rc} {out.strip()[:200]} {err.strip()[:300]}".strip()}
    deadline = time.time() + CLEAR_TIMEOUT.total_seconds()
    while True:
        hit = cleared_into(pid, sid, since)
        if hit:
            log(f"compaction: {sid[:8]} cleared at {hit['at']}: pid {pid} goes on as {hit['session'][:8]}")
            return {"status": "cleared", "sent_at": since, "done_at": hit["at"].isoformat(), "pid": pid, "pre_tokens": pre,
                    "new_session": hit["session"], "new_path": hit["path"]}
        if time.time() >= deadline:
            hit = cleared_into(pid, sid, since)   # once more: the registry may have turned meanwhile
            if hit:
                continue
            log(f"compaction: no new session id for pid {pid} within {CLEAR_TIMEOUT} of /clear (its registry "
                f"names {str(session_entry(pid).get('sessionId'))[:8]}); a late /clear is caught by late_clear")
            return {"status": "timeout", "sent_at": since, "pid": pid}
        time.sleep(COMPACT_POLL)


CLEAR_LATE_WINDOW = timedelta(hours=12)   # late_clear: a timed-out /clear is watched this long


def late_clear(sid, now, st=None):
    """Review B2 (D-328): a /clear that timed out (CLEAR_TIMEOUT, e.g. queued behind a turn) may
    still land: the process then goes on under a new id while the DB and the keepalive state name
    `sid`. -> [(attempt key, its record, cleared_into's hit)] for the timed-out attempts of `sid`
    (the last CLEAR_LATE_WINDOW, not reported yet) whose process now registers another id whose
    transcript has that /clear."""
    st = st if st is not None else load_state()
    out = []
    for key, rec in (st.get("compactions") or {}).items():
        t = (rec or {}).get("clear_timeout") if isinstance(rec, dict) else None
        if not isinstance(t, dict) or rec.get("session") != sid or rec.get("late_clear"):
            continue
        sent = _entry_ts(t, "sent_at")
        if sent is None or now - sent > CLEAR_LATE_WINDOW:
            continue
        hit = cleared_into(t.get("pid"), sid, sent)
        if hit:
            out.append((key, rec, hit))
    return out


def report_late_clear(sid, now):
    """compaction_plan's first check (before the pause holds it: the timeout paused automation): a
    late /clear is noted (note_late_clear) and alerted once with both ids. -> True when one was found."""
    found = note_late_clear(sid, now)
    for subject, detail in found:
        fail_stop(subject, detail)
    return bool(found)


def note_late_clear(sid, now):
    """A late /clear (late_clear): the attempt record notes it and the link old -> new is stored
    (store_clear_link: from then on nothing drives `sid`, cleared_refusal; the new id has no driven
    row, so a start of it fails safe at preflight); the DB's bookkeeping is not moved (the owner
    decides: the session went on without its resume message). Nothing is alerted here: the caller
    alerts once (report_late_clear; a start after the compaction lock aborts with it, abort_start).
    -> [(alert subject, detail)], one per late /clear."""
    out = []
    for key, rec, hit in late_clear(sid, now):
        new = hit["session"]
        try:
            store_clear_link(sid, new, hit["at"] or now)
            linked = "the link that refuses the old id is stored"
        except Exception as e:   # noqa: BLE001 - named in the alert below (it pauses automation)
            linked = f"the link that refuses the old id could NOT be stored ({type(e).__name__}: {str(e)[:200]})"
        rec = dict(rec, late_clear={"session": new, "at": hit["at"].isoformat() if hit["at"] else None})
        record_compaction(sid, key, rec)
        out.append((f"compaction of {sid[:8]}: its /clear landed late, pid {rec['clear_timeout'].get('pid')} goes on "
                    f"as {new[:8]}", f"{sid[:8]} timed out waiting for the /clear ({key}), then the process went on as "
                    f"{new}; {linked}; the DB still names {sid} (nothing moved, no resume message "
                    f"sent): {follow_by_hand(sid, new)}, or restart the task-manager"))
    return out


def follow_clear(old, new, at):
    """D-328: after `/clear` the session `old` goes on as `new`: the link (store_clear_link), then
    the bookkeeping (move_cleared). A failure raises (the caller's error, D-235)."""
    store_clear_link(old, new, at)
    return move_cleared(old, new)


def store_clear_link(old, new, at):
    """The keepalive state's "cleared" chain gets old -> new (one row per link, a split part:
    concurrent follows keep both; run_active, latest_run_fire and run_metrics follow it: a mid-run
    reset keeps its run; from here on nothing drives `old`, cleared_refusal). Links are never
    pruned: a process keeps its first id (the MCP server's), and the whole chain must stay
    reachable from it (store.session_family). A failure raises."""
    disk = load_state()
    disk.setdefault("cleared", {})[old] = {"to": new, "at": at.isoformat() if isinstance(at, datetime) else at}
    if not save_state(disk):
        raise RuntimeError(f"the link {old[:8]} -> {new[:8]} could not be stored in the keepalive state")


def move_cleared(old, new):
    """The DB's bookkeeping of `old` moves to `new` in one transaction (the session.cleared action:
    the driven row with the tmux name, the project's manager_session, the inbox messages on their
    way). A failure raises."""
    import actions
    import store
    conn = store.connect()
    try:
        res = actions.perform(conn, "session.cleared", {"old_session": old, "new_session": new},
                              actor=identity.runner_actor("keepalive", conn), via="runner")
    finally:
        conn.close()
    log(f"compaction: {old[:8]} goes on as {new[:8]} (tmux {res.get('tmux')}, projects {res.get('projects')}, "
        f"{res.get('inbox_moved')} inbox message(s) moved)")
    return res


def chain_subagent_files(path, chain):
    """The subagent transcripts of the session at `path` and of the ids it was cleared from (`chain`
    = session_chain, newest first; chain[0] is the session itself): a worker started before a /clear
    goes on writing under the old id's directory (D-328)."""
    paths = [path] + [transcript_place(s) for s in chain[1:]]      # one bridge read per cleared id saved, on every tick
    return [f for p in paths if p for f in subagent_files(p)]


def follow_by_hand(old, new):
    """The manual fix when follow_clear did not finish (or never ran, late_clear): both ids and the
    command that finishes the move (follow_clear_cli)."""
    return (f"the DB (driven row, project, inbox) still names {old}, the process goes on as {new}; finish the "
            f"move with `python3 keepalive.py --follow-clear {old} {new}` (it also stores the link that keeps "
            "anything from driving the old id), then resume automation")


def follow_clear_cli(old, new):
    """--follow-clear OLD NEW: the owner finishes a move follow_clear could not (follow_by_hand). Refused,
    with nothing written, when OLD is already linked to another id (the link names where it went: no
    second history), when OLD has no driven row, or when NEW's transcript (in OLD's project directory)
    does not start with a /clear entry (clear_marker): a wrong NEW would join the session's family
    (store.session_family) and its chat would count as the owner's words."""
    import store
    link = (load_state().get("cleared") or {}).get(old)
    to = link.get("to") if isinstance(link, dict) else None
    if to and to != new:
        raise SystemExit(f"--follow-clear: {old} was cleared into {to}, not {new}")
    if old == new:
        raise SystemExit("--follow-clear: the old and the new id are the same")
    conn = store.connect()
    try:
        row = store.get_driven_session(conn, old)
    finally:
        conn.close()
    if row is None:
        raise SystemExit(f"--follow-clear: {old} has no driven row; nothing to move")
    opath, npath = transcript_path(old), transcript_path(new)
    if not npath or (opath and os.path.dirname(opath) != os.path.dirname(npath)):
        raise SystemExit(f"--follow-clear: no transcript of {new} next to {old}'s")
    marker = clear_marker(npath, datetime.min.replace(tzinfo=UTC) + timedelta(seconds=5))
    if marker is None:
        raise SystemExit(f"--follow-clear: {new}'s transcript has no /clear entry; it is not where {old} went")
    return follow_clear(old, new, (link or {}).get("at") or _entry_ts(marker) or datetime.now(UTC))


def session_chain(sid, st=None):
    """The session and the ones it was cleared from, newest first (the keepalive state's "cleared"
    links, follow_clear): a run fired into an earlier id goes on in this one."""
    st = st if st is not None else load_state()
    back = {v.get("to"): k for k, v in (st.get("cleared") or {}).items() if isinstance(v, dict)}
    out = [sid]
    while out[-1] in back and back[out[-1]] not in out:
        out.append(back[out[-1]])
    return out


def session_successors(sid, st=None):
    """The session and the ones it was cleared into, oldest first (session_chain the other way)."""
    st = st if st is not None else load_state()
    links = {k: v.get("to") for k, v in (st.get("cleared") or {}).items() if isinstance(v, dict)}
    out = [sid]
    while links.get(out[-1]) and links[out[-1]] not in out:
        out.append(links[out[-1]])
    return out


def current_session(sid, st=None):
    """D-328: the id the session `sid` goes on as now, the last of its "cleared" chain
    (session_successors; `sid` itself when it was never cleared). What a start, an inbox follow-up
    or a retry drives: never a pre-/clear id (cleared_refusal)."""
    return session_successors(sid, st)[-1]


def cleared_refusal(sid, st=None):
    """D-328's hard guard (preflight, fire): why `sid` must not be driven when it was cleared into
    another id, else None. Typing into it would land in the new conversation while the checks read
    the old transcript; resuming it would start the pre-/clear conversation as a second
    task-manager (D-234: refused, never redirected here)."""
    st = st if st is not None else load_state()
    link = (st.get("cleared") or {}).get(sid)
    if not (isinstance(link, dict) and link.get("to")):
        return None
    return f"{sid[:8]} was cleared into {current_session(sid, st)[:8]}; not resumed"


def _entry_ts(e, key="timestamp"):
    try:
        ts = parse_ts((e or {}).get(key))
    except (AttributeError, ValueError):
        return None
    return ts.replace(tzinfo=UTC) if ts and not ts.tzinfo else ts


def last_activity(path):
    """When the session was last active: the timestamp of its transcript's last user/assistant
    entry (interactive chats included). Read before the save prompt, so the save turn itself never
    counts (kept in the start's record). None if unknown."""
    if not path or not os.path.exists(path):
        return None
    try:
        return _entry_ts(last_message(path))
    except OSError:
        return None


def replied_since(path, since):
    """The session answered a message typed at `since` and finished that turn (idle again; a
    transcript-only entry after the answer is no new turn, last_turn_message)."""
    last = last_turn_message(path) if path and os.path.exists(path) else None
    ts = _entry_ts(last)
    return bool(last and last.get("type") == "assistant" and ts and ts >= since - timedelta(seconds=5)
                and session_idle(path))


def newest_handoff(sid):
    """The session's newest hand-off row, consumed or not (None: none). A DB problem raises."""
    import store
    conn = store.connect()
    try:
        return store.latest_handoff(conn, sid, unconsumed=False)
    finally:
        conn.close()


def newest_handoff_id(sid):
    """The id of the session's newest hand-off, consumed or not (0: none). A DB problem raises."""
    h = newest_handoff(sid)
    return h["id"] if h else 0


def _queued_id(e):
    """The id of the queued message that the transcript entry `e` hands to a running turn (its "remove"
    entry in the queue has it as commandUuid), or None."""
    a = e.get("attachment")
    return a.get("source_uuid") if isinstance(a, dict) and a.get("type") == "queued_command" else None


def _queued_since(path, queue, since, delivered):
    """inputs_since's part for the queue: the times after `since` of the entries of `queue` ([(time,
    queue-operation entry)], the whole transcript's enqueue and remove) that are the session's own input.
    Claude Code keeps one queue for the session and its subagents, so the notice of a background command a
    subagent started is in it too. Such a notice is left out, with its enqueue, only on proof that a subagent
    got it: the remove says so (delivered_to_agent), or a subagent's transcript holds the delivery and the
    session's own does not (`delivered`: the ids handed to the session; a fork may hold a copy); or it still
    waits although the session is idle (session_idle: for COMPACT_QUIET at least). An idle session gets its own
    notice within milliseconds, as a prompt that starts a turn (1.1.2027: 169 notices waited 30 s or more beside
    an idle session; of the 156 looked up none was its own), a working subagent only at its next tool round. Who started
    the command proves nothing, and all else counts: a missed input is lost at
    the /clear, one too many costs a hand-off."""
    def notice(e):
        return isinstance(e.get("content"), str) and e["content"].lstrip().startswith("<task-notification>")
    ids = {e["commandUuid"] for ts, e in queue if ts > since and notice(e) and e.get("commandUuid")} - delivered
    if ids:
        ids &= {_queued_id(e) for f in subagent_files(path) if file_mtime(f) >= since.timestamp()
                for e in iter_entries(f)}
    times, waiting = [], {}     # waiting: {content: the places in `times` of its enqueues, None: before `since`}
    for ts, e in queue:
        new, same = ts > since, waiting.setdefault(str(e.get("content")), [])
        if e["operation"] == "enqueue":
            same.append(len(times) if new else None)
        else:
            at = same.pop(0) if same else None      # one notice can be queued twice: for the session and a subagent
            if notice(e) and (e.get("reason") == "delivered_to_agent" or e.get("commandUuid") in ids):
                if at is not None:
                    times[at] = None
                continue
        if new:
            times.append(ts)
    left = [at for content, places in waiting.items() if notice({"content": content}) for at in places if at is not None]
    if left and session_idle(path):
        for at in left:
            times[at] = None
    return [t for t in times if t]


def inputs_since(path, since):
    """What reached the session after `since` (D-307: after its hand-off was written, so the
    hand-off may miss it): a prompt (a task notification, a subagent's hand-back or other peer
    message, the owner's message, a keep-alive message; not a tool result or another meta entry)
    or a message queued for it or delivered into a running turn (a queue-operation entry; not one
    a subagent got: _queued_since). -> [(time, what)], oldest first."""
    out, queue, delivered = [], [], set()
    if not path or not os.path.exists(path):
        return out
    for e in iter_entries(path):
        ts = _entry_ts(e)
        if e.get("isSidechain") or ts is None:
            continue
        if e.get("type") == "queue-operation" and e.get("operation") in ("enqueue", "remove"):
            queue.append((ts, e))
            continue
        delivered.add(_queued_id(e))
        if ts <= since:
            continue
        kind = (e.get("origin") or {}).get("kind") if isinstance(e.get("origin"), dict) else None
        if e.get("type") != "user" or e.get("isCompactSummary") or (e.get("isMeta") and kind != "peer"):
            continue   # a peer message (a subagent's hand-back, SendMessage) is isMeta, but it is input
        content = (e.get("message") or {}).get("content")
        if isinstance(content, list) and any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            continue
        text = message_text(e).lstrip()
        if text and not text.startswith("[Request interrupted"):
            out.append((ts, {"task-notification": "a task notification", "human": "a typed message",
                             "peer": "a subagent's message"}.get(kind, "a message")))
    out += [(ts, "a queued message") for ts in _queued_since(path, queue, since, delivered)]
    return sorted(out, key=lambda x: x[0])


def save_text(sid, trigger="run-end", cwd=None):
    """The save prompt. It asks for the decision categories only where the next start loads them: in a session whose
    `cwd` gets the start list (rules_hooked, as decisions.hook_output)."""
    return " ".join(load_prompt("session_end_save").format(session=sid, tasks=TASKS_PY,
                                                           categories=load_prompt("session_end_save_categories")
                                                           if rules_hooked(cwd) else "",
                                                           why=TRIGGER_TEXT[trigger][0]).split())


def save_refresh_text(sid, handoff_id, what):
    """D-307: the hand-off asked for again because `what` (inputs_since) reached the session after
    hand-off #handoff_id was written."""
    return " ".join(load_prompt("session_end_save_refresh").format(
        session=sid, tasks=TASKS_PY, handoff=f"#{handoff_id}", what=what).split())


def save_retry_text(sid, newest):
    """The save prompt re-sent after a reply without a new hand-off (`newest`: the session's newest
    hand-off id from before the save prompt, 0 = none)."""
    return " ".join(load_prompt("session_end_save_retry").format(
        session=sid, tasks=TASKS_PY, newest=f"#{newest}" if newest else "none").split())


SAVE_WHY = {   # why there is no new hand-off: the error says it (D-234)
    "busy": f"the session was still mid-turn {COMPACT_IDLE_WAIT.total_seconds() / 60:g} min after the reset "
            "was due, so no save prompt was sent",
    "timeout": f"no new hand-off within {SAVE_TIMEOUT.total_seconds() / 60:g} min of the save prompt",
    "no-handoff": "the session answered the save prompt and its re-send without writing a hand-off",
    "send-failed": "the save prompt could not be sent",
    "db-error": "the hand-offs could not be read",
    "stale": f"new input kept reaching the session after its hand-off ({HANDOFF_REFRESHES} hand-offs asked for "
             "again were each out of date before the /clear)",
    LOGIN_WAITS: "the save prompt was refused, the Claude login has expired",
    "turn-busy": f"a turn that started after the hand-off (e.g. a task notification) was still running "
                 f"{COMPACT_TURN_WAIT.total_seconds() / 60:g} min later",
}
COMPACT_WHY = {
    "busy": f"the session was still mid-turn {COMPACT_TURN_WAIT.total_seconds() / 60:g} min after the save",
    "no-process": "not exactly one live process holds the session, so no /clear was sent",
    "timeout": f"no new session id within {CLEAR_TIMEOUT.total_seconds() / 60:g} min of /clear (it may still "
               "land after a running turn: the next compaction check alerts with the new id then)",
    "send-failed": "/clear could not be sent",
}


def save_before_compaction(sid, cwd, path, trigger="run-end"):
    """D-233: the hand-off is written directly before the compaction. Wait until the session's turn
    ended (else busy), type the save prompt, then wait for a new hand-off row of the session (up to
    SAVE_TIMEOUT; given up early once the session answered and went idle without one). A reply
    without one (e.g. pointing at a hand-off written before the prompt) gets the save prompt re-sent
    once, saying no new hand-off was found (save_retry_text; a deliberate retry, D-235), with its own
    SAVE_TIMEOUT. -> dict status: saved (+ handoff_id) | busy | db-error | send-failed | no-handoff
    (the re-send was answered without one too) | timeout (the session still working on it or
    silent: no new row in time), active (the session's last activity before the save prompt),
    sent_at, resent_at (the re-send, if any), error. Only "saved" lets the compaction go on (D-234)."""
    out = {"active": last_activity(path)}
    if not wait_idle(path):
        return dict(out, status="busy")
    try:
        before = newest_handoff_id(sid)
    except Exception as e:   # noqa: BLE001 - an error (D-234): no save prompt, the start is aborted
        log(f"compaction: {sid[:8]}'s hand-offs unreadable ({type(e).__name__}: {e}); no save prompt")
        return dict(out, status="db-error", error=f"{type(e).__name__}: {e}"[:200])
    res = _await_save(sid, cwd, path, save_text(sid, trigger, cwd), before, dict(out), "sent_at", "session_end_save")
    if res["status"] != "no-handoff":
        return res
    log(f"compaction: {sid[:8]} answered the save prompt without a new hand-off (newest #{before}, "
        "from before it); re-sending it once")
    return _await_save(sid, cwd, path, save_retry_text(sid, before), before, res, "resent_at",
                       "session_end_save_retry")


def _await_save(sid, cwd, path, text, before, out, at_key, prompt):
    """Type `text` (a save prompt) and wait for a hand-off row of the session newer than `before`
    (see save_before_compaction). `out` gets the send time under `at_key`. Only a reply newer than
    the transcript's last entry before the send counts (the re-send: not the first reply again)."""
    prev = last_activity(path)
    since = datetime.now(UTC)
    rc, o, err = fire(sid, cwd, text, "send-keys", driver="auto", prompt=prompt)
    log(f"compaction: sent the save prompt to {sid[:8]} ({at_key}) rc={rc} stdout={o.strip()!r} "
        f"stderr={err.strip()!r}")
    out[at_key] = since
    if rc != 0:
        return dict(out, status="send-failed", rc=rc, error=f"rc={rc} {err.strip()[:300]}".strip())
    deadline = time.time() + SAVE_TIMEOUT.total_seconds()
    while True:
        # before the DB read: the row is written before the reply
        done = replied_since(path, since) and (prev is None or (last_activity(path) or prev) > prev)
        try:
            h = newest_handoff(sid)
        except Exception as e:   # noqa: BLE001 - an error (D-234): store.retrying already retried (D-171)
            log(f"compaction: {sid[:8]}'s hand-offs unreadable while waiting for the save ({type(e).__name__}: {e})")
            return dict(out, status="db-error", error=f"{type(e).__name__}: {e}"[:200])
        if h and h["id"] > before:
            log(f"compaction: {sid[:8]} saved hand-off #{h['id']} right before the compaction (D-233)")
            return dict(out, status="saved", handoff_id=h["id"], saved_at=parse_ts(h["created_at"]))
        found = login_refusal(path, since)
        if found:
            return dict(out, status=LOGIN_WAITS, error=found)
        if done:
            return dict(out, status="no-handoff")
        if time.time() >= deadline:
            return dict(out, status="timeout", still_busy=not session_idle(path))
        time.sleep(COMPACT_POLL)


def refresh_stale_handoff(sid, cwd, path, save):
    """D-307: the hand-off must still be current at the /clear. A turn can start after it was
    written (a background subagent's task notification: a mid-run compaction goes on while they
    work; the owner's message). Wait for the session's turn to end (up to COMPACT_TURN_WAIT; still
    running: turn-busy); if anything reached the session after the hand-off (inputs_since) and the
    session did not write a newer one after that on its own, ask for it again (save_refresh_text; _await_save waits for one newer than the stale one, as for the
    save prompt) and check again, at most HANDOFF_REFRESHES times (then: stale). `save`:
    save_before_compaction's "saved" result. -> the save dict: status saved with the current
    hand-off (handoff_id, saved_at), or the failing status; "refreshes" lists each ask (jsonable)."""
    save = dict(save, refreshes=list(save.get("refreshes") or []))
    while True:
        if not wait_idle(path, COMPACT_TURN_WAIT):
            compaction_busy(sid, f"after hand-off #{save['handoff_id']}", COMPACT_TURN_WAIT)
            return dict(save, status="turn-busy")
        new = inputs_since(path, save["saved_at"])
        if not new:
            return save
        h = newest_handoff(sid)   # the session may have brought it up to date on its own in that turn
        if h and h["id"] > save["handoff_id"] and parse_ts(h["created_at"]) > new[-1][0]:
            log(f"compaction: {sid[:8]} wrote hand-off #{h['id']} after what reached it; that one is current")
            save.update(handoff_id=h["id"], saved_at=parse_ts(h["created_at"]))
            continue
        if len(save["refreshes"]) >= HANDOFF_REFRESHES:
            log(f"compaction: {sid[:8]}'s hand-off #{save['handoff_id']} out of date again after "
                f"{HANDOFF_REFRESHES} refreshes")
            return dict(save, status="stale")
        what = f"{' and '.join(sorted({w for _, w in new}))} (from {_hm(new[0][0])})"
        # the newest one, also when the session wrote it on its own before the input: only a hand-off written after
        # this prompt is the answer (an earlier one would be out of date at once, by this prompt itself)
        stale = max(save["handoff_id"], h["id"] if h else 0)
        log(f"compaction: {what} reached {sid[:8]} after its hand-off #{stale}; asking for it again")
        res = _await_save(sid, cwd, path, save_refresh_text(sid, stale, what), stale,
                          {"after": what, "stale_id": stale}, "sent_at", "session_end_save_refresh")
        save["refreshes"].append(_jsonable(res))
        if res["status"] != "saved":
            return dict(save, status=res["status"], error=res.get("error"), still_busy=res.get("still_busy"))
        save.update(handoff_id=res["handoff_id"], saved_at=res["saved_at"])


def reset_text(comp):
    """compact_resume.md's {compaction}: the reset that ran (clear_session's result: its time and
    the context before it; the new session starts from this message, so its size after is the
    first turn's, recorded once that turn is done)."""
    comp = comp or {}
    done = _entry_ts(comp, "done_at")
    parts = ([f"done at {_hm(done)}"] if done else []) + (
        [f"context {comp['pre_tokens'] / 1000:.0f}k before it, a new one after it (this message starts it)"]
        if comp.get("pre_tokens") else [])
    return "cleared after a hand-off" + (f" ({', '.join(parts)})" if parts else "")


def compact_resume_text(sid, save, trigger="run-end", progress=None, comp=None, max_handoff=None):
    """The text that gives the session its hand-off back after the reset -> (text, hand-off row):
    the session's (`sid`: the id it had before the /clear) latest unconsumed hand-off, which must be
    the one the save right before this reset wrote (`save`: save_before_compaction's result, status
    "saved"; compact_resume.md), pointing at `progress` (default: the session's project's
    PROGRESS.md, session_progress), and naming the reset `comp` (clear_session's result: reset_text).
    Anything else raises failstop.Failed (D-234): no save, the saved hand-off not found (e.g.
    consumed or gone meanwhile), no project, or the DB could not be read. max_handoff (bytes): the room
    the tmux line leaves for the hand-off: one that fits goes in whole, a longer one not at all, the line
    then orders the session to read it with the command that prints it (store.handoff_order); one whose order
    does not fit either is a failstop.Failed too."""
    import failstop
    import store
    progress = progress or session_progress(sid)["progress"]
    want = int((save or {}).get("handoff_id") or 0)
    if (save or {}).get("status") != "saved" or not want:
        raise failstop.Failed("no fresh hand-off to inject", f"save status {(save or {}).get('status')!r}")
    try:
        conn = store.connect()
        try:
            h = store.latest_handoff(conn, sid)
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - an error (D-234): no continue without the hand-off
        raise failstop.Failed("the saved hand-off could not be read", f"{type(e).__name__}: {e}"[:300]) from None
    if h is None or h["id"] < want:
        raise failstop.Failed("the saved hand-off was not found",
                              f"hand-off #{want} was saved, but the latest unconsumed one of {sid[:8]} is "
                              + (f"#{h['id']}" if h else "none"))
    handoff = store.render_handoff(h)
    if max_handoff is not None and len(handoff.encode()) > max_handoff:
        handoff = store.handoff_order(h, f"python3 {TASKS_PY} handoff show --session {sid}")
        if len(handoff.encode()) > max_handoff:
            raise failstop.Failed("the order to read the hand-off does not fit the line",
                                  f"{len(handoff.encode())} bytes, {max_handoff} are left")
    return load_prompt("compact_resume").format(handoff=handoff, progress=progress, tasks=TASKS_PY,
                                                when=TRIGGER_TEXT[trigger][1], compaction=reset_text(comp)), h


def _jsonable(d):
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in d.items()}


def after_clear_room(build, progress, trigger):
    """The bytes of the message after a /clear (build(resume text, notes text): compact_after.md /
    compact_after_run.md) that the hand-off may take: the line's limit less the message with an empty
    hand-off and no notes, less AFTER_CLEAR_RESERVE. Notes get what the hand-off leaves (inbox_notes)."""
    skeleton = load_prompt("compact_resume").format(handoff="", progress=progress, tasks=TASKS_PY,
                                                    when=TRIGGER_TEXT[trigger][1], compaction=reset_text(None))
    return TMUX_LINE_MAX - len(build(skeleton, None).encode()) - AFTER_CLEAR_RESERVE


def notes_room(build, resume):
    """The bytes the inbox notes may take in the message after a /clear: what the message with this
    resume text and no notes leaves, less the separator byte the notes bring with them."""
    return TMUX_LINE_MAX - len(build(resume, None).encode()) - 1


def compact_with_handoff(sid, cwd, path, trigger="run-end", progress=None, before_follow=None, max_handoff=None):
    """The flow (D-233/D-234/D-238/D-328): save_before_compaction -> clear_session -> follow_clear
    -> compact_resume_text. trigger: run-end | idle | mid-run (TRIGGER_TEXT: the prompts' wording).
    -> (the hand-off text to send into the new session, the hand-off row to consume once it went
    out, the record: save (its result), status "cleared", sent_at, done_at, pre_tokens,
    new_session, new_path, handoff_id). Every failure or timeout raises failstop.Failed(why,
    detail, record) and stops right there: no /clear after a failed save, no hand-off after a
    failed /clear or follow (the caller records and reports it, compaction_pass). progress: the PROGRESS.md the hand-off text names (default: the session's
    project's, session_progress, looked up before anything is typed: no project, no save prompt).
    before_follow(new id): called after the /clear and its link (store_clear_link), before
    move_cleared moves the bookkeeping (the
    caller takes the new id's send lock there, D-262; its failstop.Failed stops the flow).
    max_handoff (bytes, compact_resume_text): the hand-off's room in the message after the /clear; checked
    right before the /clear, so a message that can't be made to fit stops the flow with the session
    uncleared.
    Also the live test (tools/test_compact_live.sh) runs exactly this."""
    import failstop
    rec = {}
    progress = progress or session_progress(sid)["progress"]
    try:
        save = save_before_compaction(sid, cwd, path, trigger)
    except Exception as e:   # noqa: BLE001
        raise failstop.Failed("the save step failed", f"{type(e).__name__}: {e}"[:300], rec) from None
    rec["save"] = _jsonable(save)
    if save["status"] != "saved":
        st = save["status"]
        why = SAVE_WHY.get(st, f"save status {st}")
        if st == "timeout" and save.get("still_busy"):
            why += " (the session was still working on it)"
        if st != "no-handoff" and save.get("resent_at"):
            why += " (after the save prompt was re-sent: the first reply had no hand-off)"
        raise failstop.Failed(f"no fresh hand-off before the compaction: {why}", save.get("error") or "", rec)
    try:
        save = refresh_stale_handoff(sid, cwd, path, save)
    except Exception as e:   # noqa: BLE001
        raise failstop.Failed("the hand-off check before /clear failed", f"{type(e).__name__}: {e}"[:300],
                              rec) from None
    rec["save"] = _jsonable(save)
    if save["status"] != "saved":
        st = save["status"]
        why = SAVE_WHY.get(st, f"save status {st}")
        if st not in ("stale", "turn-busy"):
            why += " (asking again for the hand-off that new input made out of date, D-307)"
        if st == "timeout" and save.get("still_busy"):
            why += " (the session was still working on it)"
        raise failstop.Failed(f"no current hand-off before the compaction: {why}", save.get("error") or "", rec)
    if max_handoff is not None:       # the message after the /clear must fit its line: known before it is typed
        try:
            compact_resume_text(sid, save, trigger, progress, None, max_handoff)
        except failstop.Failed as e:
            raise failstop.Failed(f"before the /clear: {e.why}", e.detail, rec) from None
    try:
        comp = clear_session(sid, cwd, path)
    except Exception as e:   # noqa: BLE001
        raise failstop.Failed("the /clear step failed", f"{type(e).__name__}: {e}"[:300], rec) from None
    rec.update(_jsonable(comp))
    if comp["status"] == "timeout":   # the /clear may still land after a running turn: late_clear watches for it
        rec["clear_timeout"] = _jsonable({"pid": comp.get("pid"), "sent_at": comp.get("sent_at")})
    if comp["status"] != "cleared":
        raise failstop.Failed(f"no reset: {COMPACT_WHY.get(comp['status'], comp['status'])}",
                              comp.get("error") or "", rec)
    new = comp["new_session"]
    unmoved = f"{sid[:8]} was cleared and goes on as {new[:8]}, but its bookkeeping could not be moved there"
    try:   # the link first, before anything else can fail: from here on nothing drives the old id
        store_clear_link(sid, new, comp["done_at"] or comp["sent_at"])
    except Exception as e:   # noqa: BLE001 - cleared, the old id not refused yet: an error
        raise failstop.Failed(unmoved, f"{type(e).__name__}: {str(e)[:300]}; " + follow_by_hand(sid, new),
                              rec) from None
    try:   # review note (turn race): input after the last hand-off check, before the /clear
        lost = inputs_since(path, save["saved_at"])
    except Exception as e:   # noqa: BLE001 - the old transcript unreadable: an error (D-235)
        raise failstop.Failed("the old transcript could not be checked for input before the /clear",
                              f"{type(e).__name__}: {e}"[:300] + "; " + follow_by_hand(sid, new), rec) from None
    if lost:
        rec["lost_before_clear"] = [[t.isoformat(), w] for t, w in lost]
        log(f"compaction: {lost_text(sid, path, lost)}")
    if before_follow is not None:
        try:
            before_follow(new)
        except failstop.Failed as e:
            raise failstop.Failed(e.why, f"{e.detail}; {follow_by_hand(sid, new)}", rec) from None
    try:
        move_cleared(sid, new)
    except Exception as e:   # noqa: BLE001 - the session is cleared, its bookkeeping not moved: an error
        # not rolled back: the link (written first) already refuses the old id, the DB still names it
        raise failstop.Failed(unmoved, f"{type(e).__name__}: {str(e)[:300]}; " + follow_by_hand(sid, new),
                              rec) from None
    try:
        insert, h = compact_resume_text(sid, save, trigger, progress, comp, max_handoff)
    except failstop.Failed as e:
        raise failstop.Failed(e.why, e.detail, rec) from None
    rec["handoff_id"] = h["id"]
    if lost:
        insert = f"{insert} {lost_text(sid, path, lost)}"
    return insert, h, rec


LOST_TIMES_MAX = 8      # the times lost_text names: its size is part of AFTER_CLEAR_RESERVE


def lost_text(sid, path, lost):
    """The line the resume text carries when input reached the old session after its last hand-off
    check and before the /clear (inputs_since: a task notification, a subagent's or the owner's
    message): the hand-off can't hold it and the new session would never see it otherwise."""
    what = " and ".join(sorted({w for _, w in lost}))
    return (f"Not in this hand-off: {what} reached the session after the hand-off was written and before the "
            f"/clear ({', '.join(_hm(t) for t, _ in lost[:LOST_TIMES_MAX])}"
            + (f", +{len(lost) - LOST_TIMES_MAX} more" if len(lost) > LOST_TIMES_MAX else "") + f"); read it in the old transcript {path} (session {sid}) "
            "and act on it.")


def consume_handoff(h, start_key):
    """Mark the injected hand-off consumed by this start (actions.py, audited). -> True / False
    (logged; handle_fire raises it as an error)."""
    import actions
    import store
    try:
        conn = store.connect()
        try:
            actions.perform(conn, "handoff.consume", {"handoff_id": h["id"], "start_key": start_key},
                            actor=identity.runner_actor("keepalive", conn), via="runner")
        finally:
            conn.close()
        return True
    except Exception as e:   # noqa: BLE001 - it was sent; the caller reports it (fail_stop)
        log(f"hand-off #{h.get('id')} not marked consumed: {type(e).__name__}: {e}")
        return False


def inbox_notes(sid, room=None):
    """D-241: the owner's noted inbox messages for this session, as one line for the next message
    into it (inbox.notes_insert; room: the bytes the line has left for them) -> (text or None, ids).
    A DB failure raises: the caller aborts what it was about to send (D-235)."""
    import inbox
    import store
    conn = store.connect()
    try:
        return inbox.notes_insert(conn, sid, room)
    finally:
        conn.close()


def nightly_tasks_due(cwd):
    """D-254/D-261: the nightly tasks due now, as one line for a night start's message
    (nightly_tasks.start_insert) -> (text or None, their names). Only the AFClaude task-manager
    (a session in this checkout, rules_hooked) does them. An unreadable state raises
    failstop.Failed: the caller aborts the start (D-235)."""
    if not rules_hooked(cwd):
        return None, []
    import nightly_tasks
    return nightly_tasks.start_insert(datetime.now(UTC))


def inbox_held(sid):
    """D-244: the "now" inbox messages still waiting for this session (held), as one line for a
    start's message (inbox.held_insert) -> (text or None, ids). A DB failure raises: the caller
    aborts the start (D-235)."""
    import inbox
    import store
    conn = store.connect()
    try:
        return inbox.held_insert(conn, sid)
    finally:
        conn.close()


def proposals_postponed(project_id, cwd):
    """5a A5 (D-188): the project's postponed proposals as one line for a start's continue
    (delivery.postponed_insert), or None when it has none. A DB failure raises: the caller aborts
    the start (D-235), as for inbox_held."""
    import delivery
    import store
    conn = store.connect()
    try:
        return delivery.postponed_insert(conn, int(project_id), cwd or None)
    finally:
        conn.close()


def refusals_open(project_id, cwd):
    """D-425: the project's refused permission prompts without a permanent way yet, as one line for a start's
    message (permission_log.open_insert), or None. A DB failure raises: the caller aborts the start (D-235)."""
    import permission_log
    import store
    conn = store.connect()
    try:
        return permission_log.open_insert(conn, int(project_id), cwd or None)
    finally:
        conn.close()


def _inbox_act(name, ids, **params):
    """One inbox.<name> action per message id (actions.py, audited, actor keepalive). -> True /
    False (logged; the caller reports it, fail_stop)."""
    import actions
    import store
    try:
        conn = store.connect()
        try:
            for i in ids:
                actions.perform(conn, name, dict(params, message_id=i), actor=identity.runner_actor("keepalive", conn), via="runner")
        finally:
            conn.close()
        return True
    except Exception as e:   # noqa: BLE001 - the caller reports it (fail_stop)
        log(f"{name} of inbox messages {list(ids)} failed: {type(e).__name__}: {e}")
        return False


def inbox_delivered(ids, plan):
    """The held "now" messages `ids` went out with a start (`plan` names it): pending -> delivered."""
    return _inbox_act("inbox.deliver", ids, plan=plan)


def inbox_failed(ids, error):
    """The held "now" messages `ids` failed after they went out (no marker in the transcript): an
    error on each, shown on the dashboard (the caller raises the error itself, fail_stop)."""
    return _inbox_act("inbox.fail", ids, error=error)


def inbox_included(ids, by):
    """The noted messages `ids` went out with the message `by` (a start's key, a compaction):
    noted -> included (actions.py, audited). -> True / False (logged; the caller reports it: they
    were sent, and would go out once more with the next message)."""
    if not ids:
        return True
    import actions
    import store
    try:
        conn = store.connect()
        try:
            actions.perform(conn, "inbox.include", {"message_ids": list(ids), "by": by}, actor=identity.runner_actor("keepalive", conn),
                            via="runner")
        finally:
            conn.close()
        return True
    except Exception as e:   # noqa: BLE001 - it was sent; the caller reports it (fail_stop)
        log(f"inbox notes {list(ids)} not marked included: {type(e).__name__}: {e}")
        return False


# 5e (docs/phase5e_plan.md §5): the one-time start insert, a system line for one session's next start (the
# cut-over's new paths). Marked as AFClaude's own so it never passes as the owner's words (the inbox notes are his).
START_INSERT_MARK = "[AFClaude system line ({source}), not a message from the owner: {text}]"


def start_insert_line(sid):
    """The open start insert of `sid` (or of its "cleared" chain, D-328), as one marked line for a start's
    continue (actions.start_insert_pending) -> (line or None, the chain's open record ids, oldest first: the
    last one's record goes along, the older ones are marked superseded when it is consumed).
    A DB failure or a malformed record raises: the caller aborts the start (D-235)."""
    import actions
    import store
    conn = store.connect()
    try:
        recs = actions.start_insert_pending(conn, sid)
    finally:
        conn.close()
    if not recs:
        return None, []
    rec = recs[-1][1]
    return START_INSERT_MARK.format(source=rec["source"], text=rec["text"]), [s for s, _ in recs]


def start_insert_for(session_id):
    """5e: the text of `session_id`'s unconsumed start insert (tasks.py start-insert add), or None. The start
    joins it marked (start_insert_line); tools/cutover_5e.py's preflight probes that this reader exists."""
    import actions
    import store
    conn = store.connect()
    try:
        recs = actions.start_insert_pending(conn, session_id)
    finally:
        conn.close()
    return recs[-1][1]["text"] if recs else None


def start_insert_consumed(sids, by):
    """The start insert of `sids[-1]` went out with the start `by`: consumed, the older ones of the chain
    superseded (actions.py, audited). -> True / False (logged; the caller reports it: it would go out once more
    with the next start)."""
    if not sids:
        return True
    import actions
    import store
    try:
        conn = store.connect()
        try:
            actions.perform(conn, "start_insert.consume", {"session_ids": [sids[-1]], "by": by, "superseded": list(sids[:-1])},
                            actor=identity.runner_actor("keepalive", conn), via="runner")
        finally:
            conn.close()
        return True
    except Exception as e:   # noqa: BLE001 - it was sent; the caller reports it (fail_stop)
        log(f"start inserts {list(sids)} not marked consumed: {type(e).__name__}: {e}")
        return False


def with_notes(text, notes):
    """`text` (or nothing) followed by the inbox notes (or nothing)."""
    return f"{text} {notes}" if text and notes else (text or notes)


# ---- the triggers (D-238): compaction_pass, once a minute in the watcher

_ANSI = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])|\x1b[()][A-Za-z0-9]|\x1b[=>]")
PROMPT_GLYPHS = ("❯", ">")
# A horizontal rule or a box border, optionally with a title in it (the input box's top border
# carries the session's name: "──── my session ─"): starts and ends with rule characters.
_RULE = re.compile(r"[─╭╰]+(?: .*? )?[─╮╯]+")
# A dialog or a menu in place of the input box: its key hints ("Enter to confirm · Esc to cancel",
# "↑/↓ to navigate") or a numbered option under the cursor ("❯ 1. Yes"). Not the footer's own hints
# ("esc to interrupt", "esc to clear input").
_DIALOG = re.compile(r"\b(?:esc|enter|return|space|tab) to (?:cancel|confirm|select|continue|go back|close|exit"
                     r"|quit|dismiss|skip|deny|toggle|navigate)\b|↑\s*/?\s*↓ to |^\s*[❯>›]\s*\d+\.", re.I)


def _plain(line):
    return _ANSI.sub("", line)


def _sgr(params, dim, inverse):
    """Apply one SGR sequence's parameters to the (dim, inverse) state."""
    ps = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else [0]
    i = 0
    while i < len(ps):
        p = ps[i]
        if p == 0:
            dim = inverse = False
        elif p == 2:
            dim = True
        elif p == 22:
            dim = False
        elif p == 7:
            inverse = True
        elif p == 27:
            inverse = False
        elif p in (38, 48, 58):          # extended colour: skip its arguments
            i += 2 if i + 1 < len(ps) and ps[i + 1] == 5 else 4
        i += 1
    return dim, inverse


def _is_rule(line):
    p = _plain(line).strip()
    return len(p) >= 10 and sum(ch in "─╭╮╰╯" for ch in p) >= 10 and _RULE.fullmatch(p) is not None


def pane_input(text):
    """The input box of a Claude Code pane capture (tmux capture-pane -e -p): the lines between the
    last two horizontal rules (the top one may carry a title), the first one starting with the
    prompt glyph. -> (kind, typed): kind "box" with typed = the characters shown in normal video
    after the glyph (a dimmed suggestion or placeholder, the inverse-video cursor, spaces and the
    box's borders don't count); "dialog" when a dialog or a menu is open in its place; None when
    the pane shows neither (not a Claude Code screen this parser knows: owner_typing raises)."""
    lines = text.split("\n")
    rules = [i for i, ln in enumerate(lines) if _is_rule(ln)]
    region = lines[rules[-2] + 1:rules[-1]] if len(rules) >= 2 else []
    if not region or not _plain(region[0]).strip().lstrip("│").lstrip().startswith(PROMPT_GLYPHS):
        tail = lines[rules[-min(2, len(rules))] + 1:] if rules else lines[-15:]   # the dialog, not the chat
        return ("dialog" if any(_DIALOG.search(_plain(ln)) for ln in tail) else None), ""
    typed, dim, inverse = [], False, False
    for n, ln in enumerate(region):
        glyph = n == 0
        pos = 0
        for m in list(_ANSI.finditer(ln)) + [None]:
            chunk = ln[pos:m.start()] if m else ln[pos:]
            for ch in chunk:
                if glyph and ch in PROMPT_GLYPHS:
                    glyph = False
                    continue
                if not dim and not inverse and not ch.isspace() and ch != "│":
                    typed.append(ch)
            if m is None:
                break
            if m.group(2) == "m":
                dim, inverse = _sgr(m.group(1), dim, inverse)
            pos = m.end()
    return "box", "".join(typed)


def owner_typing(sid, now):
    """Why the owner may be typing into the session's tmux pane right now, or None: an attached
    terminal with keystrokes in the last OWNER_QUIET, a draft in the input box, or a dialog or menu
    open in its place. A failed tmux call or a pane that shows neither the input box nor a dialog
    (pane_input can't read it) raises (compaction_pass: an error, D-235)."""
    t = tmux_name(sid)
    r = host.run_on_host(["tmux", "list-clients", "-t", "=" + t, "-F", "#{client_activity}"], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"tmux list-clients {t} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    acts = [int(x) for x in r.stdout.split() if x.isdigit()]
    if acts and now.timestamp() - max(acts) < OWNER_QUIET.total_seconds():
        return f"{OWNER_TYPES} attached to {t} {(now.timestamp() - max(acts)) / 60:.0f} min ago"
    r = host.run_on_host(["tmux", "capture-pane", "-e", "-p", "-t", f"={t}:"], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"tmux capture-pane {t} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    kind, typed = pane_input(r.stdout)
    if kind is None:
        tail = [_plain(ln).strip() for ln in r.stdout.split("\n") if _plain(ln).strip()][-3:]
        raise RuntimeError(f"can't read {t}'s pane: neither Claude Code's input box nor a dialog or menu "
                           f"(last lines: {' | '.join(x[:80] for x in tail) or 'none'})")
    if kind == "dialog":
        return f"a dialog or menu is open on {t}'s pane"
    if typed:
        return f"a draft in {t}'s input box ({len(typed)} characters)"
    return None


def compaction_busy_reason(path, now, subagents=True, sid=None, st=None):
    """Why the session can't take the save prompt now (a turn running, a subagent working), or None.
    subagents=False: only a running turn counts (D-307: a mid-run compaction goes on while background
    subagents work; they survive the compaction, the hand-off lists them as in flight). sid: the
    session, so the subagents of the ids it was cleared from count too (review S5, D-328)."""
    if not session_idle(path, now):
        return "a turn is running"
    if not subagents:
        return None
    subs = chain_subagent_files(path, session_chain(sid, st) if sid else [None])
    newest = max((file_mtime(f) for f in subs if os.path.exists(f)), default=None)
    if newest is not None and now - datetime.fromtimestamp(newest, UTC) < SUBAGENT_QUIET:
        return "a subagent is working"
    return None


def latest_run_fire(sid, st, now):
    """The latest fire that started a run of this session (as run_active counts them), or None. A
    record without "session" (before 3b) is no session's (3c S1): it must not give a second
    task-manager a run it never had. A run fired into an id this session was cleared from is its run
    (session_chain, D-328)."""
    chain = session_chain(sid, st)
    fired = [parse_ts(v.get("at")) for v in (st.get("handled") or {}).values()
             if isinstance(v, dict) and v.get("result") in RUN_RESULTS and v.get("session") in chain]
    fired = [t for t in fired if t and t <= now]
    return max(fired) if fired else None


def latest_run_record(sid, st, now):
    """The record of latest_run_fire -> (its time, the record), (None, None) without one."""
    fire = latest_run_fire(sid, st, now)
    chain = session_chain(sid, st)
    return fire, next((v for v in (st.get("handled") or {}).values()
                       if fire and isinstance(v, dict) and v.get("result") in RUN_RESULTS and v.get("session") in chain
                       and parse_ts(v.get("at")) == fire), None)


def run_waits(sid, path, st, now):
    """D-417: the session's latest run, fired or ordered in chat, is only paused: no clean stop (--run-stopped,
    D-224) and no /clear at a run's end since, and something of its own is still open (chat_run.waits: a timer
    until the next session window, a long test run). It is quiet for more than RUN_IDLE, so run_active says None,
    but its hand-off + /clear is a mid-run one: on 22.12. at 19:12 a paused run was told that no run is going on,
    and what it did afterwards would have counted as no run until the owner wrote again (chat_run.last). A session
    limit is no stop: its own timer goes on after the reset (D-402). Also past the record's 5 h, for as long as
    something is open: a run with timers of its own goes on over several session windows, and only the next launch
    of a turn of its own gets it a new record (note_chat_run). A timer set in a plain chat after the run's 5 h (or
    after a limit hit) doesn't bring a run back that never got its --run-stopped."""
    import chat_run
    import run_metrics
    fire = latest_run_fire(sid, st, now)
    if fire is None:
        return False
    _, stops, hits, comps = run_marks(session_chain(sid, st), st)
    if any(fire <= t <= now for t in stops + comps):
        return False
    end = min([t for t in hits if t >= fire] + [fire + afclaude_config.SESSION_LENGTH])
    work = run_metrics.main_work(iter_entries(path), datetime.min.replace(tzinfo=UTC), now)
    return chat_run.waits(work, now, afclaude_config.SESSION_LENGTH, end)


def chat_waits(sid, path, st, now):
    """D-417: no run is going, but the session has something open for later (a timer set in chat, nothing else yet):
    the message after its /clear must not say that nothing goes on (compact_after_waiting.md). What was set before a
    clean stop or an earlier /clear doesn't count: a keep-warm timer left over from a stopped run; nor does what the
    session set since by itself, without a message of the owner (a late report's turn), unless it was waiting at that
    /clear already. (`now`: the check's time, so the /clear about to come, recorded with it, is no earlier one.)"""
    import chat_run
    import run_metrics
    chain = session_chain(sid, st)
    _, stops, _, comps = run_marks(chain, st)
    since = max([t for t in stops + comps if t < now], default=None)
    work = run_metrics.main_work(iter_entries(path), since or datetime.min.replace(tzinfo=UTC), now)
    if since is not None and since not in waiting_clears(chain, st) \
            and not any(t > since and k in chat_run.OWNER for t, k in work["turns"]):
        return False
    return chat_run.waits(work, now, afclaude_config.SESSION_LENGTH, now)


def run_ended(sid, sc, st, now):
    """D-238 (a): the session's latest run (run_active None: the caller checks) did something and
    the session's last prompt since its fire was the run's (a keep-alive message, a task
    notification, ...), not the owner's: the owner chatting after the run gets the idle trigger
    (they may go on). A run that ended at a limit is held separately (_compaction_hold). An open
    sprint's run never comes here: it is going (run_active, sprint_run)."""
    import compact_timing
    fire = latest_run_fire(sid, st, now)
    if fire is None or not sc.requests or sc.requests[-1].ts < fire:
        return False
    kind = compact_timing.last_prompt_kind(sc, since=fire)
    return kind is not None and kind != "owner"


def start_soon(sid, now):
    """A start that types into this session within COMPACT_GUARD (the cron's next session-window
    start, a postponed start's recheck, a planned fill-up, a last-stretch slot): -> why, else None.
    That start uses the warm cache (and the watcher's own starts must not wait behind a ~25-min
    compaction); its run's end compacts. Only the start's own session is held (3c S1): the session's
    own fill-up plan, and for a session-window start (a postponed or planned one too: its act picks)
    or a last-stretch slot the session the pick would continue (start_continues). While a sprint is
    open only its own messages count (sprint_soon): every other start is skipped (D-405). A failed
    read raises (compaction_pass: an error)."""
    if driven_sprint(sid) is not None:
        return sprint_soon(sid, now)

    def soon(t):
        return t is not None and now <= t < now + COMPACT_GUARD
    picked = []   # start_continues, evaluated once and only when a pick-made start is soon

    def continues():
        if not picked:
            picked.append(start_continues(now))
        return picked[0] == sid
    nxt = schedule.next_session_start(now)
    if soon(nxt) and continues():
        return f"the session-window start {berlin(nxt)} is due within {COMPACT_GUARD.total_seconds() / 60:g} min"
    for v in load_deferred().values():   # its entry's session is the anchor; the act picks (pick: True)
        r = parse_ts(v.get("recheck_at")) if isinstance(v, dict) else None
        if soon(r) and continues():
            return f"a postponed session-window start rechecks at {berlin(r)}"
    plan = (load_fillup().get("plans") or {}).get(sid) or {}
    start = parse_ts(plan.get("start")) if plan.get("status") in ("wait", "fire") and plan.get("start") else None
    if soon(start) or plan.get("status") == "fire":
        return f"the fill-up run is planned for {berlin(start) if start else 'now'}"
    lm = last_mile_next_start(now)
    if soon(lm) and continues():
        return f"the last-stretch slot starts {berlin(lm)}"
    return None


def sprint_soon(sid, now):
    """The part of start_soon for the session of a sprint: its next message within COMPACT_GUARD, from the act the
    watch tick stored; the start and the end message also before that tick has planned them. A check types nothing, and
    a keep-warm message doesn't count: the hand-off is a turn too and keeps the cache as warm. -> why or None."""
    import sprint
    row = driven_sprint(sid)
    if row is None:
        return None
    name = f"sprint #{row['id']}"
    if row["status"] not in sprint.OPEN_STATES:
        return f"{name} has just ended, its end message comes first"
    if not _sprint_parts(row["id"]).get("started"):
        return f"the start message of {name} comes first"
    act = (load_watch().get("acts") or {}).get(act_name("sprint", sid)) or {}
    due = parse_ts(act.get("at"))
    kind = (str(act.get("key") or "").split(":") + ["", ""])[2]
    if due is None or kind in ("c", "p") or due >= now + COMPACT_GUARD:
        return None
    return f"the next message of {name} is due {berlin(due)}"


def _compaction_hold(sid, now, path):
    """The holds that need more than the transcript (a start soon, the limit, the host's process
    info, the tmux pane), checked only when a compaction is due. -> why, else None. A failure
    raises."""
    why = start_soon(sid, now)
    if why:
        return why
    if stall_info(last_turn_message(path)):
        return "the session stopped at a usage limit"
    s = (usage_cache_checked() or {}).get("session") or {}
    pct, reset = s.get("percent"), s.get("resets_at")
    if pct is not None and pct > 100 - COMPACT_SESSION_RESERVE and (reset is None or reset > now):
        return f"the session limit is at {pct:g}% (a compaction needs ~{COMPACT_SESSION_RESERVE:g}%)"
    w = (usage_cache_checked() or {}).get("weekly") or {}
    if (w.get("percent") or 0) >= 100 and (w.get("resets_at") is None or w["resets_at"] > now):
        return "the week is full: nothing would answer"      # a sprint waits like that for its extra reset
    ok, problems, plan = preflight(sid)
    if not ok:
        if owner_holds(problems):
            return f"the owner holds the session ({problems[0]})"
        raise RuntimeError("preflight failed: " + "; ".join(problems))
    if plan != "send-keys":
        return f"the session is not live in its tmux session (plan {plan}): nothing to type /clear into"
    return owner_typing(sid, now)


def record_compaction(sid, key, rec):
    """The attempt `key` (one per activity: the last request's time) in the keepalive state's
    "compactions" (merged into the DB's state; the last COMPACTIONS_KEPT). -> stored."""
    disk = load_state()
    comps = disk.setdefault("compactions", {})
    comps[key] = dict(_jsonable(rec), session=sid)
    for k in sorted(comps, key=lambda k: str((comps[k] or {}).get("at")))[:-COMPACTIONS_KEPT]:
        comps.pop(k, None)
    ok = save_state(disk)
    if not ok:
        log(f"compaction record {key} not stored in the DB (kept in data/ALERTS.fallback.md)")
    return ok


def forget_compaction(key):
    """Drop the record of the attempt `key`, which sent nothing: it is not the one attempt of its activity. -> stored."""
    disk = load_state()
    (disk.get("compactions") or {}).pop(key, None)
    ok = save_state(disk)
    if not ok:
        log(f"compaction record {key} not dropped in the DB (kept in data/ALERTS.fallback.md)")
    return ok


_COMPACT_LINE = None
_COMPACT_TRIED = set()   # keys attempted by this process (a second guard next to the state)


def _compact_log(line):
    global _COMPACT_LINE
    if line != _COMPACT_LINE:
        log(line)
        _COMPACT_LINE = line


def compaction_pass(sid, now, args):
    """D-238/D-307: compact the task-manager when its run ended, after 50 min idle, or during a run
    at an idle point, while the cache is warm, if its context is at or above the threshold
    (its clearing point; see the section comment). -> the compact_timing.Decision, or
    None (compaction_enabled off, automation paused, no transcript). A hold is logged once per
    reason; an attempt is recorded (record_compaction) and never retried for the same activity (one that
    sent nothing because the session got busy is a hold: _compaction_held); a
    context above the threshold whose cache expired without a compaction is recorded "missed" (the
    quickview shows both). A failure of the compaction itself is recorded and reported here
    (fail_stop); a failure before it (the transcript, the cost model, a host call) raises (run()
    reports it: fail_stop). The check (compaction_plan) and the compaction (compaction_act), as the
    resident runner calls them apart (phase 3a S6)."""
    d, ready = compaction_plan(sid, now, args)
    if ready is not None:
        compaction_act(sid, d, *ready)
    return d


AUTO_NOTE_MAX = timedelta(hours=1)   # note_auto_compactions: an older one is not reported any more


def note_auto_compactions(sid, sc, now):
    """D-417: Claude Code compacted the task-manager by itself, so our hand-off + /clear did not come
    first: one run_log row (AUTO) and one progress line per compaction, with the last reason the check
    held ours for. Told apart by the row's `once` prefix; no alert, no pause."""
    for at, tokens in sc.autos:
        if not timedelta(0) <= now - at <= AUTO_NOTE_MAX:
            continue
        once = f"auto-compaction {at.isoformat()} of {sid[:8]}:"
        line = (f"Claude Code compacted the session itself at {berlin(at)} ({tokens / 1000:.0f}k tokens), before our "
                f"hand-off + /clear; last check: {_COMPACT_LINE or 'none'}")
        if _run_log("AUTO", f"{once} {line}"[:900], sid, once, component="compaction"):
            log(f"compaction of {sid[:8]}: {line}")
            progress_note(f"{sid[:8]}: {line}", repo=session_progress(sid)["repo"])


def note_long_above(sid, sc, now, threshold, why):
    """The session has been above the threshold for LONG_ABOVE and can't be cleared because it is never idle
    (`why`: what runs now): one run_log row (HELD) and one progress line per stretch above it, told apart by the
    row's `once` prefix; no alert, no pause. The stretch starts with the first request above it since the last reset."""
    reset = sc.compactions[-1] if sc.compactions else None
    since = next((r.ts for r in sc.requests if r.context >= threshold and (reset is None or r.ts > reset)), None)
    if since is None or now - since < LONG_ABOVE:
        return
    once = f"above the threshold after {(reset or sc.requests[0].ts).isoformat()}, {sid[:8]}:"    # the point itself may move
    line = (f"the context passed {threshold / 1000:.0f}k at {berlin(since)} and is at {sc.requests[-1].context / 1000:.0f}k, "
            f"but the session is never idle for the hand-off + /clear ({why}); tried again every minute")
    if _run_log("HELD", f"{once} {line}"[:900], sid, once, component="compaction"):
        log(f"compaction of {sid[:8]}: {line}")
        progress_note(f"{sid[:8]}: {line}", repo=session_progress(sid)["repo"])


def compaction_plan(sid, now, args):
    """The check: is a compaction due now? -> (the Decision or None, None or (transcript path,
    the attempt's record, the log head) when it is due and armed: compaction_act then compacts).
    Holds are logged once per reason, a missed or dry-run attempt is recorded here."""
    import compact_timing as ct
    if report_late_clear(sid, now):   # review B2: a timed-out /clear that landed after all
        return None, None
    cfg = _compaction_settings()
    if getattr(args, "arm", False) and login_cut(sid) and not automation_paused(f"{sid[:8]} after the sign-in", sid) \
            and not login_waits(f"{sid[:8]} after the sign-in"):       # D-685: what it cut off goes on first
        cut = login_cut_due(sid, now)
        if cut is not None:
            return ct.Decision(True, CUT_TRIGGER, "what the expired login cut off goes on", f"login-{cut['at']}"), (None, cut, "")
    if not cfg["compaction_enabled"]:
        _compact_log("compaction: compaction_enabled is off")
        return None, None
    if automation_paused(f"the compaction of {sid[:8]}", sid) or login_waits(f"the compaction of {sid[:8]}"):
        return None, None
    path = transcript_path(sid)
    if not path:
        _compact_log(f"compaction of {sid[:8]}: no transcript")
        return None, None
    model = ct.load()
    sc = ct.scan_cached(path)
    if getattr(args, "arm", False):
        note_auto_compactions(sid, sc, now)
    state = ct.context_state(sc, model, now, cfg["compaction_threshold_tokens"], seen=ct.context_sizes())
    threshold = state["threshold"]
    st = load_state()
    using = run_active(sid, now, st) is not None or (state["above"] and run_waits(sid, path, st, now))
    mid = ct.mid_run_hold(sc, now, threshold) if using and state["above"] else ct.MID_RUN_UNCHECKED
    busy, never = compaction_busy_reason(path, now, subagents=not using, sid=sid, st=st), ct.never_below(sc, threshold)
    d = ct.decide(now, state, run_using=using, run_ended=not using and run_ended(sid, sc, st, now),
                  busy=busy, mid_run_hold=mid, never_below=never)
    if busy and state["above"] and not never and not (using and mid) and getattr(args, "arm", False):
        note_long_above(sid, sc, now, threshold, busy)
    if d.key and (d.key in (st.get("compactions") or {}) or d.key in _COMPACT_TRIED):
        return d, None
    if d.due:
        why = _compaction_hold(sid, now, path)
        if why:
            d = ct.Decision(False, None, why, d.key)
    ctx = state.get("context")
    head = (f"compaction of {sid[:8]}: context {ctx / 1000:.0f}k, threshold {threshold / 1000:.0f}k"
            + (f" (instead of {state['uncapped'] / 1000:.0f}k: {state['capped']})" if state["capped"] else "") + ": "
            if ctx is not None else f"compaction of {sid[:8]}: ")
    rec = {"at": now, "trigger": d.trigger, "reason": d.reason, "context": ctx, "threshold": threshold,
           "capped": state["capped"], "start": state["start"], "break_even": state["break_even"],
           "est_cost_pct": round(state["compaction_cost"], 2) if ctx is not None else None,
           "saves_per_reread_pct": (round(ct.reread_cost(model, ctx - model["compaction"]["base_tokens"]), 2)
                                    if ctx is not None else None)}
    if not d.due:
        expires = state.get("cache_expires_at")
        if d.missed and d.key and expires and now - expires < timedelta(hours=1):
            _COMPACT_TRIED.add(d.key)
            record_compaction(sid, d.key, dict(rec, status="missed", last_hold=_COMPACT_LINE))
            if getattr(args, "arm", False):
                _compaction_logged(sid, d.key, "MISSED", d.reason
                                   + (f" (last hold: {_COMPACT_LINE})" if _COMPACT_LINE else ""))
        _compact_log(head + d.reason)
        return d, None
    _COMPACT_TRIED.add(d.key)
    if not getattr(args, "arm", False):
        _compact_log(head + f"WOULD COMPACT (dry-run, {d.trigger}: {d.reason})")
        record_compaction(sid, d.key, dict(rec, status="dry-run"))
        return d, None
    return d, (path, rec, head)


def compaction_act(sid, d, path, rec, head):
    """The compaction compaction_plan found due (`d`), under the session's send lock (a start
    typing into the session holds it: then later, the next check decides again); or what an expired
    login cut off (login_cut_act, which takes the lock itself)."""
    if d.trigger == CUT_TRIGGER:
        return login_cut_act(sid, _now(), rec)
    lock = session_lock(sid)
    if lock is None:
        _COMPACT_TRIED.discard(d.key)
        _compact_log(head + "a start is typing into the session (its lock is held): later")
        return
    try:
        _compact_now(sid, path, d, rec, head)
    finally:
        release_lock(lock)


MID_RUN_KIND = {   # the run's start prompt -> what its continue said that the run still needs
    "fillup": " It is a fill-up run (D-212): keep working until the session reset, not stopping at the usual "
              "session stop.",
}


def mid_run_text(sid, threshold, now):
    """D-307: the fields of compact_after_run.md, the message after a mid-run compaction: the run
    goes on. From the run's fire record (latest_run_fire): when it started, why, its kind
    (MID_RUN_KIND) and its window's end (its "run_end"; a fire recorded without one: the live
    session window's end, as run_pace_text does for any start without it); the budget evaluated now
    (budget_eval: what the run may still use, the same text a start's continue carries) and the
    pacing (run_pace_text). -> dict(threshold, started, reason, budget, pace); a run started in chat
    (chat_run, D-417) has no budget, so its fields lack it (compact_after_chat_run.md), and so has a fired one
    that still waits after its session length (run_waits): its budget was for that window, what goes on is the
    run note_chat_run records at the next launch. No run or a failed budget evaluation raises failstop.Failed
    (the compaction is not started: D-234/D-235). An open sprint's run has the sprint's status line and rules
    instead (_mid_sprint_text)."""
    import chat_run
    import failstop
    row = sprint_of(sid)
    if row is not None:
        return _mid_sprint_text(row, threshold, now)
    st = load_state()
    fire, rec = latest_run_record(sid, st, now)
    if rec is None:
        raise failstop.Failed("no run to go on with after a mid-run compaction", f"no run fire of {sid[:8]} found")
    u = usage_cache_checked()
    budget, reason = {}, " ".join(str(rec.get("reason") or "").split())[:300]
    if not chat_run.is_chat(rec) and now - fire > afclaude_config.SESSION_LENGTH:
        fire, reason = fire + afclaude_config.SESSION_LENGTH, chat_run.WENT_ON
    elif not chat_run.is_chat(rec):
        b = budget_eval(u, now, display=True)   # a failure is reported once, as the compaction's (_compaction_failed)
        if b.get("mode") == "failed":
            raise failstop.Failed("the run's budget could not be evaluated for the mid-run compaction", b["reason"])
        budget = {"budget": b["text"]}
    run_end = parse_ts(rec.get("run_end")) if rec.get("run_end") else None
    if run_end and run_end <= now:    # it went on or waited past its window's end (run_waits)
        run_end = None
    elif budget:
        reason += MID_RUN_KIND.get(rec.get("prompt"), "")
    pace = run_pace_text(sid, {"run_end": run_end} if run_end else {}, now, u)
    return {"threshold": f"{threshold / 1000:.0f}k", "started": _day_hm(fire, now),
            "reason": reason, "pace": pace, **budget}


def _mid_sprint_text(row, threshold, now):
    """mid_run_text of an open sprint: no budget of the night (D-403), its end is the sprint's."""
    import failstop
    import sprint
    u = usage_cache_checked()
    if not u:
        raise failstop.Failed("the sprint's usage could not be read for the mid-run compaction", "no usage reading")
    return {"threshold": f"{threshold / 1000:.0f}k", "started": _hm(parse_ts(row["started_at"])),
            "reason": f"sprint #{row['id']}, D-403",
            "budget": _sprint_line(row, sprint.reading_from_usage(u, u["fetched_at"]), now),
            "pace": "It is a sprint: the stop named here is its session stop, there is no other budget. At the stop start "
                    "no new worker load and end your turn; AFClaude keeps you warm and resumes you after the reset, so "
                    "set no sleep timers, and stop the run only after AFClaude's message that the sprint has ended."}


def _compaction_logged(sid, key, decision, line):
    """The attempt's run_log row (3c S1, docs/phase3c_plan.md §3.1: component compaction, COMPACT /
    FAILED / MISSED, the recorded reason), written by the armed paths only (a dry run and a hold
    write none), once per attempt key (the `once` prefix, as the start rows of 3a S9b). The attempt
    is recorded already, so a failed write is not raised but alerted and paused (fail_stop, D-235),
    as _pick_logged does."""
    once = f"compaction {key} of {sid[:8]}:"
    try:
        _run_log(decision, f"{once} {' '.join(str(line).split())}"[:900], sid, once, component="compaction")
    except Exception as e:   # noqa: BLE001 - reported below
        fail_stop(f"the {decision} row of the compaction {key} of {sid[:8]} could not be written to run_log",
                  f"{type(e).__name__}: {e}")


def _compaction_failed(sid, key, rec, why, detail="", steps=None, repo=None, report=True):
    """The attempt failed: recorded, noted in the project's progress (`repo`; default the session's
    project: after a /clear the old id has none any more, so the flow passes it), logged, alerted
    and paused (D-234/D-235; report=False: its cause is reported already)."""
    import failstop
    rec.update(status="failed", error=(f"{why}: {detail}" if detail else why)[:500], done_at=datetime.now(UTC))
    if steps:
        rec["steps"] = _jsonable(steps)
        if steps.get("new_session"):
            rec["new_session"] = steps["new_session"]
        if steps.get("clear_timeout"):   # late_clear watches it
            rec["clear_timeout"] = steps["clear_timeout"]
    record_compaction(sid, key, rec)
    give_back = handoff_give_back(sid, rec, steps)
    if give_back:
        detail = f"{detail}; {give_back}".lstrip("; ")
    if repo is None:
        try:
            repo = session_progress(sid)["repo"]
        except failstop.Failed as e:   # no project to note it in: the alert below carries it
            repo, detail = None, f"{detail}; no progress note ({e.why})".lstrip("; ")
    if repo:
        progress_note(f"compaction of {sid[:8]} FAILED ({rec.get('trigger')}): {why}; automation paused until "
                      "the owner clears it (D-234/D-235)" + (f"; {give_back}" if give_back else ""), repo=repo)
    _compaction_logged(sid, key, "FAILED", f"{rec.get('trigger')}: {why}")
    if report:
        fail_stop(f"compaction of {sid[:8]} failed: {why}", detail)


def handoff_give_back(sid, rec, steps=None):
    """Review S6 (D-328): a failure past the /clear leaves the new session empty and the saved
    hand-off unconsumed (nothing gives it back by itself: a start doesn't inject one). -> the line
    the alert and the progress note carry: which hand-off, and how to give it back; None when the
    /clear wasn't reached or the hand-off already went out."""
    steps = steps or rec.get("steps") or {}
    new = rec.get("new_session") or steps.get("new_session")
    if not new or rec.get("handoff_sent_at"):
        return None
    hid = (steps.get("save") or {}).get("handoff_id")
    return (f"{new[:8]} (cleared from {sid[:8]}) goes on without its hand-off"
            + (f" #{hid}" if hid else "") + f": give it back by typing into the session \"Read your hand-off: "
            f"python3 tasks.py handoff show --session {sid}\" (it is still unconsumed)")


def _compaction_waits_login(sid, path, d, rec, head, e, repo):
    """The save prompt was refused for an expired login (D-685): nothing was cleared and no hand-off is missing. Its
    record is dropped, so the check after the sign-in decides anew; a run it came in between goes on then
    (note_login_cut), a finished one does not."""
    if not session_login_expired("the save prompt before a /clear", e.record["save"]["error"], sid, path):
        return _compaction_failed(sid, d.key, rec, e.why, e.detail, e.record, repo=repo, report=False)
    if d.trigger != "mid-run":
        login_cut_mine(sid, path)
    forget_compaction(d.key)
    _COMPACT_TRIED.discard(d.key)
    _compact_log(head + f"{claude_auth.WAITS}: nothing was cleared, decided again after it ({d.trigger})")


def _after_clear_waits(sid, d, rec, steps, h, msg, prompt, npath):
    """The message with the hand-off after the /clear was refused for an expired login (D-685): it goes in again after
    the sign-in (login_cut_act). The hand-off stays unconsumed until the session has answered."""
    rec.update(status=AFTER_CLEAR_WAITS, handoff_id=h["id"], done_at=datetime.now(UTC),
               pre_tokens=steps.get("pre_tokens") or rec["context"])
    record_compaction(sid, d.key, rec)
    store_login_cut(steps["new_session"], "clear", last_turn_message(npath)["timestamp"], msg=msg, prompt=prompt,
                    key=d.key, handoff=h["id"])
    log(f"compaction of {sid[:8]}: cleared; hand-off #{h['id']} goes into {steps['new_session'][:8]} again after the sign-in")


def _after_clear_answered(new, path, cut):
    """The session `new` answered after the /clear whose message with the hand-off had been refused: the compaction's
    record is completed, as _compact_now would have."""
    consumed = consume_handoff({"id": cut["handoff"]}, cut["key"])
    rec = (load_state().get("compactions") or {}).get(cut["key"])
    if rec:
        rec.update(status="compacted", handoff_consumed=consumed, replied=True, post_tokens=first_context(path), done_at=datetime.now(UTC))
        record_compaction(rec["session"], cut["key"], rec)
        _compaction_logged(rec["session"], cut["key"], "COMPACT", f"{rec.get('trigger')}: cleared, goes on as {new[:8]}; hand-off "
                           f"#{cut['handoff']} given back after the sign-in")
    if not consumed:
        fail_stop(f"hand-off #{cut['handoff']} of {new[:8]} not marked consumed after the reset",
                  "it was sent; a later reset would not find a fresh one")


def _compaction_held(d, head):
    """The session got busy between the check and the save prompt and stayed so for COMPACT_IDLE_WAIT: nothing was
    sent, nothing is lost. A hold, logged as the check logs the same reason; its record (the inbox would wait for a
    "running" one) is dropped, so the next check decides anew, for the same activity too."""
    forget_compaction(d.key)
    _COMPACT_TRIED.discard(d.key)
    _compact_log(head + f"a turn is running: no save prompt was sent ({d.trigger}), again at the next idle point")


def _compact_now(sid, path, d, rec, head):
    """The flow (compact_with_handoff: save, /clear, follow), then the hand-off back into the new
    session (compact_after.md, with something set for later open compact_after_waiting.md; after a mid-run reset compact_after_run.md or, for a run without a budget
    (mid_run_text), compact_after_chat_run.md: the run goes on) and its
    reply, under the new id's send lock too; recorded either way (the record keeps the old id as
    "session", the new one as "new_session"; post_tokens: the new session's first turn). Busy before the
    save prompt: _compaction_held. A failure: _compaction_failed."""
    import failstop
    log(head + f"COMPACTING ({d.trigger}: {d.reason}): hand-off + /clear")
    record_compaction(sid, d.key, dict(rec, status="running"))
    held, proj = {}, None

    def before_follow(new):   # D-262: the new id is ours before the DB names it (review S1)
        rec["new_session"] = new
        record_compaction(sid, d.key, dict(rec, status="running"))   # the inbox worker holds for the new id too
        held["lock"] = session_lock(new)
        if held["lock"] is None:
            raise failstop.Failed(f"the send lock of the new session {new[:8]} is held", "a start types into it")
    try:
        try:
            # the project, the launch cwd and a mid-run one's run part come before anything is typed: their failure
            # leaves the session as it was (3c S1: no project = no save prompt, no /clear)
            proj = session_progress(sid)
            cwd = launch_cwd(None, sid, path)   # 5e: the row's (mapped) cwd, which fire() writes back onto the row
            run = mid_run_text(sid, rec["threshold"], datetime.now(UTC)) if d.trigger == "mid-run" else None
            waiting = run is None and chat_waits(sid, path, load_state(), rec["at"])     # before the save stops them
            if waiting:
                rec["waiting"] = True      # stored from before_follow on: waiting_clears
            after = ("compact_after_waiting" if waiting else "compact_after" if run is None else
                     "compact_after_run" if "budget" in run else "compact_after_chat_run")   # D-417: no budget

            def build(resume, notes):    # the message after the /clear
                if run is None:
                    return session_message(after, repo=proj["repo"], hooked=rules_hooked(cwd),
                                           resume=with_notes(resume, notes))
                return session_message(after, repo=proj["repo"], hooked=rules_hooked(cwd), resume=resume,
                                       insert=notes, **run)
            # the line's room for the hand-off, measured before anything is typed (tmux refuses a line over
            # TMUX_LINE_MAX, and after the /clear that would leave the session without its hand-off)
            room = after_clear_room(build, proj["progress"], d.trigger)
            if room < HANDOFF_ROOM_MIN:
                raise failstop.Failed("the message after the /clear leaves no room for the hand-off",
                                      f"{room} bytes of the {TMUX_LINE_MAX} are left, at least {HANDOFF_ROOM_MIN} are "
                                      "needed: the prompts or the project's values are too long; nothing was cleared")
            rec["room"] = room                 # `handoff write` compares the hand-off with it (store.handoff_size)
            record_compaction(sid, d.key, dict(rec, status="running"))
            insert, h, steps = compact_with_handoff(sid, cwd, path, d.trigger, proj["progress"], before_follow, room)
        except failstop.Failed as e:
            if ((e.record or {}).get("save") or {}).get("status") == "busy":    # save_before_compaction's only: nothing sent
                return _compaction_held(d, head)
            if ((e.record or {}).get("save") or {}).get("status") == LOGIN_WAITS:
                return _compaction_waits_login(sid, path, d, rec, head, e, (proj or {}).get("repo"))
            return _compaction_failed(sid, d.key, rec, e.why, e.detail, e.record, repo=(proj or {}).get("repo"))
        rec["steps"] = _jsonable(steps)
        new, npath = steps["new_session"], steps["new_path"]
        # D-241: the owner's noted inbox messages (moved to the new id), with the room the hand-off leaves
        notes, note_ids = inbox_notes(new, notes_room(build, insert))
        msg = build(insert, notes)
        if len(msg.encode()) > TMUX_LINE_MAX:    # the room above should make this impossible: no refused line
            raise ValueError(f"the message after the /clear is {len(msg.encode())} bytes, over the {TMUX_LINE_MAX} "
                             "tmux can type in one line")
        sent_at = datetime.now(UTC)
        rc, out, err = fire(new, cwd, msg, "send-keys", driver="auto", prompt=after)
        if rc != 0:
            return _compaction_failed(sid, d.key, rec, "the hand-off could not be sent after the /clear",
                                      f"rc={rc} {out.strip()[:200]} {err.strip()[:300]}".strip(), repo=proj["repo"])
        rec["handoff_sent_at"] = sent_at   # handoff_give_back: from here on a failure needs no give-back
        if note_ids:
            rec["inbox_notes"] = note_ids
            if not inbox_included(note_ids, f"compaction {d.key}"):
                fail_stop(f"inbox notes sent after the reset of {sid[:8]} not marked included",
                          f"messages {note_ids}; they would go out once more", session=new)   # D-244
        reply = verify_reply(npath, sent_at)
        found = None if reply else login_refusal(npath, sent_at)
        refused = bool(found)
        if found and session_login_expired("the message after a /clear", found, new, npath):
            return _after_clear_waits(sid, d, rec, steps, h, msg, after, npath)
        consumed = not refused and consume_handoff(h, d.key)
        post = first_context(npath) if reply else None
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): recorded, reported
        return _compaction_failed(sid, d.key, rec, f"compaction step failed: {type(e).__name__}", str(e)[:500],
                                  repo=(proj or {}).get("repo"))
    finally:
        release_lock(held.get("lock"))
    pre = steps.get("pre_tokens") or rec["context"]
    rec.update(status="compacted", handoff_id=h["id"], handoff_consumed=consumed, replied=bool(reply),
               pre_tokens=pre, post_tokens=post, done_at=datetime.now(UTC))
    record_compaction(sid, d.key, rec)
    sizes = f"{pre / 1000:.0f}k -> " + (f"{post / 1000:.0f}k" if post else "?")
    progress_note(f"cleared {sid[:8]} after a hand-off ({d.trigger}, D-328): context {rec['context'] / 1000:.0f}k "
                  f">= threshold {rec['threshold'] / 1000:.0f}k, {sizes}; goes on as {new[:8]}, hand-off #{h['id']} "
                  f"given back, est. cost ~{rec['est_cost_pct']}% session" + ("; the run goes on" if run is not None else ""),
                  repo=proj["repo"])
    _compaction_logged(sid, d.key, "COMPACT", f"{d.trigger}: {d.reason}; context {rec['context'] / 1000:.0f}k, "
                       f"threshold {rec['threshold'] / 1000:.0f}k; cleared ({sizes}), goes on as {new[:8]}; "
                       f"hand-off #{h['id']} given back")
    if refused:                     # reported by session_login_expired; the hand-off is still there
        return None
    if not consumed:
        fail_stop(f"hand-off #{h['id']} of {sid[:8]} not marked consumed after the reset",
                  "it was sent; a later reset would not find a fresh one")
    if not reply:
        fail_stop(f"no reply from {new[:8]} (cleared from {sid[:8]}) to its hand-off",
                  f"none within {VERIFY_TIMEOUT} of the message")
    return None


# ---------------------------------------------------------------- the sprint job (docs/sprint_plan.md §3.2, §3.9; D-403)
# While a sprint is open the runner, not the session, keeps its task-manager going: the watch tick plans the one next
# act of the sprint's session (sprint.next_act: the start message, the resume after a session reset, or a keep-warm
# ping after sprint_keepwarm_min of main-thread silence), the act sends it. On 22.12. the session's own timers all
# died at a session limit and nothing woke it at the reset (4 h 48 lost), so nothing here needs the session to have
# a turn: the reset is remembered in the runner state ('keepalive.watch', part "sprint": <id>:window, :full,
# :started, :sent, :try, one row each), survives a restart, and stays due until a sprint message after it was answered.
# An act types only into an idle session (send_to_idle, checked again right before it types) and reads the usage live
# first (never blind). A failed
# attempt, or one with no reply, is a counted one (sprint.TRIES, on record before the message is typed): then the
# sprint fails: row -> failed, alert, the project paused (D-235/D-282); the week-full message is only given up, with an
# alert. While paused nothing is sent; an open sprint
# goes on once the pause is cleared. No open sprint: short DB reads where one is asked for (each tick, each start,
# each message that waits), nothing else (none while actions.SPRINT_READY is off: then an open row is not driven either).
# The end of a sprint (§3.6, D-404): every live reading of the job goes through the end rules (_sprint_rules, on the
# reading before it, part "last"), and what they decide goes into the row at once; the session's message about it is
# planned from the row and the record at the next tick, so a restart in between loses nothing. A usage cache that
# would decide something, or the week's reset time, makes a `check` due: a reading of its own, nothing typed. While
# the sprint waits for the owner's extra reset there is one every 5 min. A usage that was reset early makes the
# resume due at once (part "lifted"). An ended sprint's record stays until its end message is done with, or a
# new run of its session begins.
SPRINT_BUSY_RECHECK = timedelta(minutes=1)    # a turn runs, a hand-off + /clear, another sender
SPRINT_HELD_ALERT = timedelta(minutes=15)     # an act that can't be sent for this long (the owner holds the session, a
                                              # turn hangs) is alerted once, and still waits
SPRINT_TEXT_KEPT = 200                        # characters of a sent message its attempt keeps (_sprint_landed)
SPRINT_TURN_HUNG = timedelta(minutes=15)      # a turn that wrote nothing for this long (a tool call ends after 10 min) is
                                              # no keep-warm any more: its process may be gone, so the ping comes due


class SprintOver(RuntimeError):
    """A failure of the sprint job that is not retried any more."""


class SprintMeterFull(SprintOver):
    """The usage still shows a full meter sprint_resume_wait_min after its reset."""


class SprintMeterMissing(RuntimeError):
    """A live usage reading without a meter: retried sprint.METER_RETRY apart."""


class SprintMoved(Exception):
    """A usage reading changed what is next (the sprint ended, waits, or its usage was reset early): the act is
    dropped, nothing was typed, the next tick plans anew."""


class NotNow(Exception):
    """Something came between the checks and the typing: (why, when to look again). Nothing was typed."""


def sprint_of(sid):
    """The open sprint (store.open_sprint's row) of the project whose task-manager `sid` is, or None (also while
    actions.SPRINT_READY is off)."""
    import store
    return _sprint_row(sid, store.open_sprint)


def _sprint_row(sid, read):
    """read(conn)'s sprint row when it is of the project whose task-manager is `sid`, else None."""
    import actions
    import store
    if not actions.SPRINT_READY:
        return None
    conn = store.connect()
    try:
        row = store.retrying(lambda: read(conn), conn)
        if row is None:
            return None
        tm = next((t for t in store.task_managers(conn) if t["session"] == sid), None)
        return row if tm is not None and int(tm["project_id"]) == int(row["project_id"]) else None
    finally:
        conn.close()


def driven_sprint(sid):
    """sprint_of, or else the ended sprint whose record is still there: its end message is not done with. No record,
    no further DB read."""
    import actions
    import store
    row = sprint_of(sid)
    if row is not None or not actions.SPRINT_READY:
        return row
    ids = {int(k.split(":", 1)[0]) for k in load_watch().get("sprint") or {}}
    return _sprint_row(sid, lambda conn: None if store.open_sprint(conn) else store.get_sprint(conn, max(ids))) if ids else None


def _sprint_paused(row):
    """The open sprint `row` (None: no sprint) doesn't act now: automation is paused, install-wide or its project's."""
    import failstop
    return row is not None and failstop.paused(project=int(row["project_id"]))["paused"]


SPRINT_SKIP = "sprint"                       # skip_for_sprint: the start is skipped and handled


def sprint_hold(now, sid=None):
    """D-405: why no start other than the sprint's own may run now, in any project -> (reason, "open"): a sprint is
    open, also one that waits for its extra reset, but not while its own project is paused (D-422); (reason, "ending"):
    one ended whose end message is still to come (its record is there; not while its project is paused, nothing is
    sent then); None: starts go on as usual. `sid`: the session the start would continue. The sprint's own waits for
    the end message however long its turn goes on; the others (None: any) at most SPRINT_ENDING_OTHERS."""
    import actions
    import failstop
    import sprint
    import store
    if not actions.SPRINT_READY:
        return None
    ids = {int(k.split(":", 1)[0]) for k in load_watch().get("sprint") or {}}
    conn = store.connect()
    try:
        row = store.retrying(lambda: store.open_sprint(conn), conn)
        going = row is not None
        if row is None and ids:
            row = store.retrying(lambda: store.get_sprint(conn, max(ids)), conn)
    finally:
        conn.close()
    if row is None:
        return None
    paused = failstop.paused(project=int(row["project_id"]))
    if going:       # an install-wide pause holds every start by itself, and the messages keep waiting (sprint_held)
        return (None if paused["paused"] and paused["scope"] == "project" else
                (f"skipped: sprint #{row['id']} drives the session (D-403, D-405)", "open"))
    if row["status"] != "ended" or paused["paused"]:
        return None
    since = now - parse_ts(row["ended_at"])
    if since > sprint.END_TOLD_FOR or (
            since > SPRINT_ENDING_OTHERS and not (sid and _sprint_row(sid, lambda conn: row))):
        return None
    return f"sprint #{row['id']} has just ended, its end message comes first", "ending"


def sprint_held(now, sid):
    """D-422: for a message to `sid` that waits for a start to take it along -> None: a sprint keeps those starts back
    (sprint_hold; for its own session also while its project is paused, and until its end message is done with), so
    nothing is due yet; else (when it last did, or None: never): the end of the last sprint (for its own session the
    time its record was dropped, _sprint_forget) or, while that is open, the pause of its project."""
    import actions
    import failstop
    import store
    if not actions.SPRINT_READY:
        return (None,)
    if sprint_hold(now, sid) is not None or driven_sprint(sid) is not None:
        return None
    conn = store.connect()
    try:
        row = next(iter(store.retrying(lambda: store.list_sprints(conn, 1), conn)), None)
    finally:
        conn.close()
    if row is None:
        return (None,)
    if row["ended_at"]:
        over = load_watch().get("sprint_over") or {}         # another id, or none: that sprint had no record to drop
        own = over.get("id") == row["id"] and _sprint_row(sid, lambda conn: row) is not None
        return (parse_ts(over["at"] if own else row["ended_at"]),)
    return (parse_ts(failstop.paused(project=int(row["project_id"]))["since"]) or now,)


def skip_for_sprint(sid, key, now, st, arm, what, pick=False):
    """The sprint's part of a start's check (sprint_hold), for the start `key` of `sid` (`what`: its name in the log;
    `pick`: `sid` is only its anchor, the project comes later). -> None: go on; SPRINT_SKIP: a sprint is open, the start
    is recorded as handled, so nothing starts it later; SPRINT_ENDING: try again in SPRINT_ENDING_RECHECK."""
    hold = sprint_hold(now, None if pick else sid)
    if hold is None:
        return None
    why, state = hold
    log(f"{what} {key}: {why}")
    if state == "ending":
        return SPRINT_ENDING
    if arm:
        st["handled"][key] = {"at": now.isoformat(), "result": SPRINT_SKIP, "session": sid, "why": why}
        save_state(st)
        progress_note(f"{what} {key}: {why}")
    decided(arm, "HOLD", f"{what} {key}: {why}", sid)
    return SPRINT_SKIP


def _sprint_note(sprint_id, **parts):
    """Write the parts (window, full, started, sent, try, look, wait, slip, last, lifted, told, unwarmed, warned) of the
    sprint's record that changed; None drops one. Rows of their own, so the tick and a running act never overwrite each other's; an older sprint's go. Not
    stored: raises (nothing is typed without its attempt on record)."""
    doc = load_watch()
    rec = doc.setdefault("sprint", {})
    old = {k: v for k, v in rec.items() if k.startswith(f"{sprint_id}:")}
    new = {**old, **{f"{sprint_id}:{n}": v for n, v in parts.items()}}
    new = {k: v for k, v in new.items() if v is not None}
    if new != rec:
        for k in [k for k in rec if k not in new]:
            rec.pop(k)
        rec.update(new)
        if not save_watch(doc):
            raise RuntimeError(f"sprint #{sprint_id}'s record ({', '.join(parts)}) could not be saved")


def _sprint_forget(sprint_id):
    """Drop an ended sprint's record: nothing is due for it any more. When that was stays on record ("sprint_over"):
    until then its session's starts were held back (sprint_held). Not stored: raises."""
    doc = load_watch()
    if not _sprint_parts(sprint_id):
        return
    doc["sprint"].clear()                    # an older sprint's too, as in _sprint_note
    doc["sprint_over"] = {"id": sprint_id, "at": _now().isoformat()}
    if not save_watch(doc):
        raise RuntimeError(f"sprint #{sprint_id}'s record could not be dropped")


def drop_ended_sprint(sid):
    """A start of `sid` is about to be typed: the end message of a sprint of its project that has ended ("start nothing
    new, end the run") must not reach the new run."""
    import sprint
    row = driven_sprint(sid)
    if row is not None and row["status"] not in sprint.OPEN_STATES:
        _sprint_stopped(row, sid)
        _sprint_forget(row["id"])
        log(f"sprint #{row['id']}: no end message any more, a new run of {sid[:8]} starts")


def _sprint_record(parts):
    """The stored parts as a sprint.Record."""
    import sprint
    full, last = parts.get("full") or {}, parts.get("last")
    return sprint.Record(parse_ts(parts.get("window")), parse_ts(full.get("until")), parse_ts(full.get("at")),
                         bool(parts.get("started")), parse_ts(parts.get("sent")),
                         last and sprint.Reading(parse_ts(last["at"]), last["session"], None, last["week"], None),
                         parse_ts(parts.get("lifted")), bool(parts.get("told")), parts.get("unwarmed"))


def _sprint_keep(sprint_id, old, rec):
    """Store what changed from `old` to `rec`: its window, limit, last reading and early reset (the rest is written
    where a message was answered)."""
    if rec == old:
        return
    r = rec.last
    _sprint_note(sprint_id, window=rec.window and rec.window.isoformat(),
                 full=rec.full_until and {"until": rec.full_until.isoformat(), "at": rec.full_at.isoformat()},
                 last=r and {"at": r.at.isoformat(), "session": r.session_pct, "week": r.week_pct},
                 lifted=rec.lifted and rec.lifted.isoformat())


def _sprint_parts(sprint_id):
    rec = load_watch().get("sprint") or {}
    return {k.split(":", 1)[1]: v for k, v in rec.items() if k.startswith(f"{sprint_id}:")}


def _sprint_busy(path, now):
    """compaction_busy_reason for the sprint job: a turn the owner broke off (Esc) is over; its transcript ends on that
    note, which session_idle takes for a prompt."""
    if (path and os.path.exists(path) and now - datetime.fromtimestamp(file_mtime(path), UTC) >= COMPACT_QUIET):
        last = last_turn_message(path)
        if last and last.get("type") == "user" and message_text(last).lstrip().startswith("[Request interrupted by user"):
            return None
    return compaction_busy_reason(path, now, subagents=False)


def _sprint_seen(sid, now):
    """What the plan needs of the session (sprint.Seen), from its transcript and the usage cache (no live reading)."""
    import compact_timing
    import sprint
    usage = usage_cache_checked()
    cached = ((usage or {}).get("session") or {}).get("resets_at")
    reading = usage and sprint.reading_from_usage(usage, usage["fetched_at"])
    path = transcript_path(sid)
    if not path:
        return sprint.Seen(cached_reset=cached, cached=reading)
    reqs = compact_timing.scan_cached(path).requests
    _, _, stall = stall_status(sid, now)
    running = (_sprint_busy(path, now) is not None
               and now - datetime.fromtimestamp(file_mtime(path), UTC) < SPRINT_TURN_HUNG)
    return sprint.Seen(reqs[-1].ts if reqs else None, running, cached,
                       stall and stall["timestamp"],
                       stall and sprint.notice_reset(stall["timestamp"], stall["reset"], stall["kind"] == "weekly",
                                                     afclaude_config.SESSION_LENGTH), reading)


def sprint_next(row, sid, now):
    """The sprint's next act (sprint.next_act; next_end's for one that ended), its record brought up to date first.
    -> sprint.Act or None."""
    import sprint
    p = _sprint_parts(row["id"])
    seen = _sprint_seen(sid, now)
    t = p.get("try") or {}
    # a restart cut the wait for its reply short, or the reply came later: it was answered
    answered = (t.get("sent") and seen.last_request and seen.last_request > parse_ts(t["at"])
                and _sprint_landed(sid, t))
    if row["status"] not in sprint.OPEN_STATES:
        _sprint_stopped(row, sid)
        fire = latest_run_fire(sid, load_state(), now)
        act, why = ((None, "it failed") if row["status"] != "ended" else
                    (None, "a new run has begun since") if fire and fire > parse_ts(row["ended_at"]) else
                    (None, "it was answered") if answered and t.get("kind") == "end" else
                    sprint.next_end(int(row["id"]), parse_ts(row["ended_at"]), _sprint_record(p), seen, now))
        if why:
            log(f"sprint #{row['id']}: no end message (any more), {why}")
            _sprint_forget(row["id"])
        return act
    if answered:
        done = {"sent": t["read"], **{"start": {"started": True}, "week_full": {"told": True}}.get(t.get("kind"), {})}
        p.update(done)
        _sprint_note(row["id"], **{"try": None}, **done)
    old = rec = _sprint_record(p)
    used = parse_ts(row["extra_reset_at"])
    if used and (rec.lifted is None or rec.lifted < used):
        rec = sprint.lift(rec, used)
    look = sprint.look_due(row, rec.last, seen.cached, sprint_aim(row, seen.cached, now).top, now)
    if not look:            # else the live reading decides, on the reading before it
        rec = sprint.observe(rec, seen, now)
    _sprint_keep(row["id"], old, rec)
    return sprint.next_act(int(row["id"]), row["status"], parse_ts(row["started_at"]), rec, seen, now,
                           keepwarm=timedelta(minutes=float(afclaude_config.setting("sprint_keepwarm_min"))),
                           grace=RESET_GRACE, look=look)


def _sprint_stopped(row, sid):
    """The end of a sprint that had started ends its run like a clean stop (D-224), stored once at the row's own time:
    what the session does after it is no run, and no run started in chat either (D-417)."""
    at = parse_ts(row["ended_at"])
    if _sprint_parts(row["id"]).get("started") and at.isoformat() not in (load_state().get("run_stops") or {}):
        mark_run_stopped(sid, at)


def plan_sprint_act(sid, now):
    """The plan step of the sprint job: its next act stored (store_act), none without a sprint of this session's
    project (driven_sprint) or while automation is paused (the act is planned anew once that is cleared). -> its time
    or None."""
    import sprint
    row = driven_sprint(sid)
    act = None
    if row is not None and row["status"] not in sprint.OPEN_STATES:
        _sprint_stopped(row, sid)            # also while paused: a run started in chat meanwhile is seen as one (D-417)
    if row is not None and not automation_paused(f"sprint #{row['id']}", sid) and not login_waits(f"sprint #{row['id']}"):
        act = sprint_next(row, sid, now)
    if row is not None:
        held = _sprint_parts(row["id"]).get("wait")
        if held and (act is None or act.key != held.get("key")):       # that act went: its wait doesn't count for
            _sprint_note(row["id"], wait=None)                         # the next one (a resume keeps its key)
    return store_act("sprint", sid, act and act.key, act and act.at, now, hold=True)


def send_to_idle(sid, now, send):
    """Type into a session only while nobody else does: the preflight, the session lock (a hand-off + /clear holds
    it), the /clear guards, the pause, the owner's typing, no turn running (these two only of a live session: a dead
    one's transcript may end mid-turn); then send(plan, check) under the lock. send calls check(again=True) right before
    it types (its usage reading takes a while), which repeats the preflight too: what came up meanwhile, a changed plan
    included (the owner opened the dead session, or closed the live one), raises NotNow through it.
    -> (None, send's result) or (why not now, when to look again). A preflight refusal other than the owner holding
    the session raises, like any failed check (D-235); a timed-out /clear that landed late ends the sprint
    (SprintOver: it is reported only once, and only the owner can say which session goes on)."""
    def look(t):
        ok, problems, how = preflight(sid)
        if ok:
            return how
        if owner_holds(problems):
            raise NotNow(f"the owner holds the session ({problems[0]})", t + OWNER_BUSY_RECHECK)
        raise RuntimeError("preflight refused: " + "; ".join(problems))
    try:
        plan = look(now)
    except NotNow as e:
        return e.args
    lock = session_lock(sid)
    if lock is None:
        return "its lock is held (a hand-off + /clear or a start)", now + SPRINT_BUSY_RECHECK

    def check(again=False):
        t = _now()
        cur = current_session(sid)
        if cur != sid:                      # the registry names the new id at the next tick
            raise NotNow(f"it was cleared into {cur[:8]}", t + SPRINT_BUSY_RECHECK)
        if automation_paused(f"the message to {sid[:8]}", sid):
            raise NotNow("automation is paused", t + SPRINT_BUSY_RECHECK)
        if login_waits(f"the message to {sid[:8]}"):
            raise NotNow(claude_auth.WAITS, t + LOGIN_RECHECK)
        if again and look(t) != plan:
            raise NotNow("the session was opened or closed meanwhile", t + SPRINT_BUSY_RECHECK)
        if plan != "send-keys":
            return
        busy = _sprint_busy(transcript_path(sid), t)
        if busy:
            raise NotNow(busy, t + SPRINT_BUSY_RECHECK)
        why = owner_typing(sid, t)
        if why:
            raise NotNow(why, t + OWNER_BUSY_RECHECK)
    try:
        late = note_late_clear(sid, now)
        if late:
            raise SprintOver(f"{sid[:8]}'s timed-out /clear landed late: " + "; ".join(d for _, d in late))
        check()
        return None, send(plan, check)
    except NotNow as e:
        return e.args
    finally:
        release_lock(lock)


def _sprint_landed(sid, tried):
    """The message of the attempt `tried` (the record's "try") is in the session's transcript, also when a turn had
    begun just before: Claude Code queues it (a queue-operation entry) and hands it to that turn (an attachment, no
    user entry). Told by its own text: another keep-alive message of that time (a hand-off, a start) is no answer."""
    def text(e):
        if e.get("type") == "user":
            return message_text(e)
        if e.get("type") == "queue-operation" and e.get("operation") == "enqueue":
            return e.get("content")
        a = e.get("attachment")
        return (message_text({"message": {"content": a.get("prompt")}})
                if isinstance(a, dict) and a.get("type") == "queued_command" else None)
    path, sent, since = transcript_path(sid), tried.get("text"), parse_ts(tried["at"])
    return bool(path and sent) and any(
        not e.get("isSidechain") and (parse_ts(e.get("timestamp")) or since) > since
        and _sprint_text(text(e)).startswith(sent) for e in iter_entries(path))


def _sprint_text(msg):
    """The start of a message as an attempt keeps it (the kind, the sprint's number, its usage line), whitespace evened."""
    return " ".join(str(msg or "").split())[:SPRINT_TEXT_KEPT]


def _sprint_live(now, last, session=True):
    """The live usage reading of an act (D-235: never blind): a sprint.Reading with its week's meter, and the session's
    unless not `session`. A failed one raises; `last`: the act's last attempt, whose failed reading is reported by
    fresh_usage itself (alert, automation paused). One fetched before the act began is refused (fresh_usage takes a cache
    of up to USAGE_MAX_AGE when the refresh failed): NotNow while it is so young that claude doesn't renew it yet
    (REFRESH_OK_AGE; the sampler was just here), which counts as no attempt; else the refresh failed."""
    import sprint
    u = fresh_usage(now, force=True, display=not last)
    if u is None and usage_waits_login():           # no attempt of the act: it waits for the sign-in (D-685)
        raise NotNow(claude_auth.WAITS, now + LOGIN_RECHECK)
    if u is None:
        raise RuntimeError("the usage could not be read")
    if u["fetched_at"] < now:
        if now - u["fetched_at"] <= REFRESH_OK_AGE:
            raise NotNow("the usage was read just before and is not renewed yet", now + SPRINT_BUSY_RECHECK)
        raise RuntimeError(f"the usage could not be read: /usage left the reading of {berlin(u['fetched_at'])}")
    r = sprint.reading_from_usage(u, now)
    if r.week_pct is None or (session and r.session_pct is None):
        raise SprintMeterMissing(f"the usage reading lacks a meter (session {r.session_pct}, week {r.week_pct})")
    return r


def _full_until(r):
    """The reset a full meter of the reading `r` waits for (the week's first), or None: none is full, or it names no
    reset."""
    return r.week_reset if r.week_pct >= 100 else r.session_reset if (r.session_pct or 0) >= 100 else None


def _sprint_perform(action, row, **fields):
    import actions
    import store
    conn = store.connect()
    try:
        return actions.perform(conn, action, {"sprint_id": row["id"], **fields} if action.startswith("sprint.") else fields,
                               actor="runner:keepalive", via="runner")
    finally:
        conn.close()


def _sprint_rules(row, sid, r):
    """The end rules (sprint.end_decision) on the live reading `r`. "continue": the record learns it, SprintMoved when
    the usage was reset early. Else the decision goes through, the owner's notice first (posted once: a crash in
    between repeats it for nothing), then the row and the progress doc, and SprintMoved."""
    from dataclasses import replace
    import sprint
    rec = _sprint_record(_sprint_parts(row["id"]))
    until = _full_until(r)
    known = replace(rec, full_until=None, full_at=None) if until is None else rec
    moved = sprint.moved_week_reset(row, r)
    if moved is not None:
        _sprint_perform("sprint.update", row, weekly_reset_at=moved.isoformat())
        log(f"sprint #{row['id']}: the week's reset is at {berlin(moved)} now (was {berlin(parse_ts(row['weekly_reset_at']))})")
        row = dict(row, weekly_reset_at=moved.isoformat())
    A = sprint_aim(row, r, r.at)
    d = sprint.end_decision(row, r, rec.last, A.top, A.held)
    if d.action == "continue":
        new = sprint.learn(rec, r)
        _sprint_keep(row["id"], rec, new)
        if new.lifted != rec.lifted:
            raise SprintMoved("the usage was reset before its time")
        return
    repo = session_progress(sid)["repo"]
    if d.action == "week_full":
        title, text = sprint_full_notice(r.week_pct, parse_ts(row["weekly_reset_at"]), A.held)
        _sprint_perform("notice.post_once", row, title=title, text=text, source=f"sprint:{row['id']}:week-full")
        _sprint_perform("sprint.update", row, status=d.status)
    elif d.action == "extra_reset_seen":
        _sprint_perform("sprint.update", row, status=d.status, extra_reset_at=r.at.isoformat())
    else:
        if row["status"] == "waiting_extra_reset":
            title, text = sprint_unused_notice(parse_ts(row["weekly_reset_at"]))
            _sprint_perform("notice.post_once", row, title=title, text=text, source=f"sprint:{row['id']}:weekly-reset")
        _sprint_perform("sprint.end", row, reason=d.reason)
    _sprint_keep(row["id"], rec, replace(known, last=r))
    what = {"week_full": "waits", "extra_reset_seen": "goes on"}.get(d.action, "ended")
    log(f"sprint #{row['id']} {what}: {d.reason}")
    progress_note(f"the sprint {what}: {d.reason}", repo=repo)
    raise SprintMoved(d.reason)


def _day(t):
    t = t.astimezone(BERLIN)
    return f"{t.day}.{t.month}. at {t:%H:%M}"


def sprint_full_notice(week_pct, week_reset, reserve_pct=0.0):
    """The owner's notice when an extra-reset sprint has filled the week (D-404, D-345): (title, text). reserve_pct: what
    the owner keeps free, when that is why it stopped there (D-683); the extra reset starts the week over, so what is
    left of it goes with it."""
    kept = (f" It stops there because you keep {reserve_pct:g}% free for yourself; what you haven't used of that is gone "
            "once you use the extra reset." if reserve_pct else "")
    ends = (f"If it isn't used before the week's normal reset on the {_day(week_reset)}, the sprint ends there." if week_reset
            else "If it isn't used before the week's normal reset, the sprint ends there.")
    return ("Week full: use your extra reset to continue the sprint",
            f"The sprint has filled this week's usage to {week_pct:.0f}% and now waits for your extra reset.{kept}\n"
            f"What it means: no new work starts until then. {ends}\n"
            "What you can do: use the extra reset in your Claude account. The sprint notices it within about five minutes "
            "and goes on by itself until the week is full again.")


def sprint_unused_notice(week_reset):
    """The owner's notice when the week's normal reset came while the sprint waited for the extra one."""
    return ("The sprint ended at the weekly reset",
            f"The sprint waited for your extra reset, but the week's normal reset came first, on the {_day(week_reset)}.\n"
            "What it means: your extra reset wasn't used by the sprint, and the project goes on with its normal runs.\n"
            "What you can do: start a new sprint if you want this week filled in one go as well.")


def _sprint_usage(row, sid, act, now, last):
    """The live reading of an act that types something, through the end rules (_sprint_rules: SprintMoved when it
    changed what is next). -> (sprint.Reading, None) to go on, (None, when to look again) at a full meter.
    Full until a reset ahead: that is the act's new time (the plan's :full). Full although the reset has passed (it
    slipped), or a resume that still finds the session at its stop and in a window whose end has passed (its message
    would only say: start nothing): looked at again every minute for sprint_resume_wait_min; then a full meter is an
    error (D-234), and below 100% the message goes out all the same, logged (a slow meter ends no sprint)."""
    r = _sprint_live(now, last)
    _sprint_rules(row, sid, r)
    until = _full_until(r)
    slipped = (act.kind == "resume" and r.session_pct >= _sprint_stop(row)
               and (r.session_reset is None or _round_reset(r.session_reset) <= now))
    if r.week_pct < 100 and r.session_pct < 100 and not slipped:
        _sprint_note(row["id"], slip=None, full=None)
        return r, None
    if until is not None and _round_reset(until) > now:
        until = _round_reset(until)
        _sprint_note(row["id"], slip=None, full={"until": until.isoformat(), "at": now.isoformat()})
        log(f"sprint #{row['id']}: {act.kind} not sent, the usage is at its limit; again at {berlin(until + RESET_GRACE)}")
        return None, until + RESET_GRACE
    shown = f"the week at {r.week_pct:.0f}%" if r.week_pct >= 100 else f"the session at {r.session_pct:.0f}%"
    slip = _sprint_parts(row["id"]).get("slip") or {}
    since = parse_ts(slip.get("at")) if slip.get("key") == act.key else None
    if since is None:
        since = now
        _sprint_note(row["id"], slip={"key": act.key, "at": now.isoformat()})
    wait = timedelta(minutes=float(afclaude_config.setting("sprint_resume_wait_min")))
    if now - since >= wait and r.week_pct < 100 and r.session_pct < 100:
        log(f"sprint #{row['id']}: the usage still shows {shown} {wait.total_seconds() / 60:.0f} min after the reset; "
            f"the {act.kind} is sent all the same")
        _sprint_note(row["id"], slip=None, full=None)
        return r, None
    if now - since >= wait:
        raise SprintMeterFull(f"the usage still shows {shown} {wait.total_seconds() / 60:.0f} min after the reset")
    log(f"sprint #{row['id']}: the reset has passed, the usage still shows {shown}; looking again in a minute")
    return None, now + SPRINT_BUSY_RECHECK


def _sprint_stop(row):
    """The sprint's session stop %: its own, else the setting."""
    stop = row["stop_pct"] if row["stop_pct"] is not None else afclaude_config.setting("sprint_session_stop_pct")
    return float(stop)


def _sprint_line(row, r, now):
    """sprint.status_line for the row on the reading `r` (§3.3): what every message of the job carries."""
    import sprint
    A = sprint_aim(row, r, now)
    return sprint.status_line(now=now, session_pct=r.session_pct,
                              session_reset=r.session_reset if r.session_reset and r.session_reset > now else None,
                              week_pct=r.week_pct, target_pct=A.top, reserve_pct=A.held, stop_pct=_sprint_stop(row),
                              final_pct=float(afclaude_config.setting("sprint_final_hour_pct")), mode=row["mode"],
                              sprint_id=row["id"], waiting=row["status"] == "waiting_extra_reset")


def sprint_decide_lines(usage, now):
    """--decide's lines while a sprint is open (sprint plan §3.3): whose sprint it is and its status line, else
    nothing. A display: what can't be read is said so."""
    import actions
    import sprint
    import store
    if not actions.SPRINT_READY:
        return []
    try:
        conn = store.connect()
        try:
            row = store.retrying(lambda: store.open_sprint(conn), conn)
            if row is None:
                return []
            name = store.retrying(lambda: store.get_project(conn, int(row["project_id"])), conn)["name"]
        finally:
            conn.close()
        line = _sprint_line(row, sprint.reading_from_usage(usage or {}, now), now)
    except Exception as e:   # noqa: BLE001 - shown as what it is, --decide never pauses
        return [f"sprint line NOT READ ({type(e).__name__}: {str(e)[:200]})"]
    return [f"open sprint of {name}: for its task-manager the sprint's stop and end replace the budget above (D-403)",
            line]


def sprint_send(row, sid, act, r, now, plan, args, sending):
    """Send the act's message (under the lock): the start and the resume as an ordinary start (_fire_start: the held
    inbox messages, the notes, its `handled` record under the act's key), the rest as a line of its own. sending(message)
    is called right before it is typed (it may raise NotNow). -> "" once the session replied, else what went wrong."""
    line = _sprint_line(row, r, now)
    if act.kind in ("start", "resume"):
        stall = {"run_now": True, "sprint": row["id"], "sending": sending, "budget": line,
                 "prompt": "run_sprint" if act.kind == "start" else "sprint_resume"}
        st = load_state()
        since = act.at - RESET_GRACE
        why = "it starts now" if act.kind == "start" else f"the session window was reset at {berlin(since)}"
        if act.kind == "resume" and since == parse_ts(_sprint_parts(row["id"]).get("lifted")):
            why = f"the usage was reset before its time, seen at {berlin(since)}"
            if since == parse_ts(row["extra_reset_at"]):
                why += " (the owner's extra reset): fill the week once more"
        if _fire_start(sid, stall, why, st, args, act.key, None, plan) == LOGIN_WAITS:
            _sprint_note(row["id"], **{"try": None})       # no attempt that counts (D-685)
            raise NotNow(claude_auth.WAITS, _now() + LOGIN_RECHECK)
        res = (st["handled"].get(act.key) or {})
        if res.get("result") == "continued-in-place":
            return ""
        return f"{res.get('result')} rc={res.get('rc')} stderr={str(res.get('stderr') or '').strip()[:300]}"
    path = transcript_path(sid)
    cwd = launch_cwd(None, sid, path)
    prompt = {"ping": "sprint_ping", "week_full": "sprint_week_full", "end": "sprint_end"}[act.kind]
    msg = session_message(prompt, repo=cwd or None, hooked=rules_hooked(cwd),
                          line=" ".join(str(row["end_reason"]).split())[:300] if act.kind == "end" else line)
    if plan == "send-keys" and len(msg.encode()) > TMUX_LINE_MAX:
        raise ValueError(f"the {act.kind} message is {len(msg.encode())} bytes, over the {TMUX_LINE_MAX} tmux can type in one line")
    sent_at = datetime.now(UTC)
    sending(msg)
    rc, out, err = fire(sid, cwd, msg, plan, driver="auto", prompt=prompt)
    log(f"SPRINT {act.kind.upper()} {act.key} plan={plan} rc={rc} stderr={err.strip()[:300]!r}")
    if rc != 0:
        return f"launcher-failed rc={rc} stderr={err.strip()[:300]}"
    path = path or transcript_path(sid)
    if verify_reply(path, sent_at):
        return ""
    found = login_refusal(path, sent_at)
    if found and session_login_expired("a sprint's message", found, sid, path):
        login_cut_mine(sid, path)
        _sprint_note(row["id"], **{"try": None})
        raise NotNow(claude_auth.WAITS, _now() + LOGIN_RECHECK)
    return "no-reply-within-timeout"


def fail_sprint(row, sid, subject, detail):
    """The sprint job gives up, loudly (D-235/D-282): the row -> failed, an alert, the project paused; the alert and
    the pause also when the row can't be written. A sprint that had ended stays ended: only its end message failed."""
    import sprint
    if row["status"] not in sprint.OPEN_STATES:
        _sprint_stopped(row, sid)
        _sprint_forget(row["id"])
        fail_stop(f"sprint #{row['id']} of {sid[:8]} ended, but its end message failed: {subject}", detail, session=sid)
        return
    try:
        _sprint_stopped(_sprint_perform("sprint.end", row, reason=f"{subject}: {detail}"[:1900], failed=True), sid)
    except Exception as e:   # noqa: BLE001 - named in the alert
        detail += f"; the sprint row could not be ended either ({type(e).__name__}: {str(e)[:200]})"
    fail_stop(f"sprint #{row['id']} of {sid[:8]} failed: {subject}", detail, session=sid)


def _sprint_waits(row, sid, act, why, now):
    """An act that is due but can't be sent (why): one alert after SPRINT_HELD_ALERT, no failure: the owner may hold
    the session on purpose. None while the owner is typing (keystrokes within OWNER_QUIET), and that time doesn't
    count; a draft or a dialog left open does. The messages about a full week and the end are not alerted: the owner
    has the notice or ended it themselves, and the session stops by itself."""
    if act.kind not in ("start", "resume", "ping"):
        return
    if why.startswith(OWNER_TYPES):
        _sprint_note(row["id"], wait=None)
        return
    w = _sprint_parts(row["id"]).get("wait") or {}
    if w.get("key") != act.key:
        _sprint_note(row["id"], wait={"key": act.key, "at": now.isoformat(), "told": False})
    elif not w.get("told") and now - parse_ts(w["at"]) >= SPRINT_HELD_ALERT:
        _sprint_note(row["id"], wait=dict(w, told=True))
        what = {"start": "started", "resume": "resumed after its session reset", "ping": "kept warm"}[act.kind]
        alert(f"sprint #{row['id']}: {sid[:8]} not {what} yet",
              f"due since {berlin(act.at)}, but {why}; it is sent as soon as that ends")


def _sprint_unanswered(row, sid, act, n, error):
    """A message of a sprint that waits for the owner's extra reset is given up after its tries (D-415): one alert for
    the whole wait, whichever message it was, no failure, no pause. The checks go on and still see the extra reset."""
    import sprint
    if not _sprint_parts(row["id"]).get("warned"):
        what = "told that the week is full" if act.kind == "week_full" else "kept warm"
        alert(f"sprint #{row['id']}: {sid[:8]} was not {what}",
              f"Attempts that failed: {n}, the last one: {error}. The sprint still waits for the extra reset, reads "
              f"the usage every {sprint.CHECK_EVERY.total_seconds() / 60:.0f} min and resumes the session once the reset is used. "
              "Further unanswered messages of this wait are only logged.")
    done = {"told": True} if act.kind == "week_full" else {"unwarmed": act.key}
    _sprint_note(row["id"], warned=True, **{"try": None, "wait": None}, **done)
    return None, f"sprint {act.key}: given up after {n} attempts ({error}); the checks go on"


def _sprint_gone_cold(sid, now):
    """After a check: a message of the wait that failed, but whose next attempt no longer comes (sprint._next_waiting:
    a session with a cold cache is left alone), is given up like after its last one, so its alert is not missed."""
    import sprint
    row = driven_sprint(sid)
    t = (_sprint_parts(row["id"]).get("try") or {}) if row is not None and row["status"] == "waiting_extra_reset" else {}
    if t.get("kind") not in ("week_full", "ping") or (t["sent"] and now - parse_ts(t["at"]) < VERIFY_TIMEOUT):
        return
    last = _sprint_seen(sid, now).last_request
    if last is None or now - last > sprint.CACHE_LIFE:
        log(_sprint_unanswered(row, sid, sprint.Act(t["kind"], t["key"], now), int(t["n"]),
                               "no reply, and its prompt cache has expired")[1])


def _act_sprint(sid, now, args, key):
    """The sprint job's act: re-planned first, then sent, or for a `check` only the usage read (the section comment)."""
    import sprint
    row = driven_sprint(sid)
    if row is None:
        return None, f"sprint {key}: no open sprint any more"
    if automation_paused(f"sprint #{row['id']}", sid):
        return None, f"sprint {key}: paused"
    act = sprint_next(row, sid, now)
    if act is None or act.key != key:
        return None, f"sprint {key}: not due any more"
    if act.at > now:
        return act.at, f"sprint {key}: not before {berlin(act.at)}"
    part = "look" if act.kind == "check" else "try"        # a failed check doesn't reset the count of a ping
    p = _sprint_parts(row["id"]).get(part)
    tried = p and sprint.Try(p["key"], int(p["n"]), parse_ts(p["at"]), bool(p["sent"]),
                             timedelta(minutes=float(p["retry_min"])))
    n, not_before = sprint.next_try(tried or None, key, bool(tried) and _sprint_landed(sid, p), VERIFY_TIMEOUT)
    if not_before is not None and not_before > now:
        return not_before, f"sprint {key}: attempt {n} waits for its reply until {berlin(not_before)}"
    # D-415: these are given up without failing the sprint, and an unread usage is no reason to pause for them either:
    # that is the checks' to count
    spared = row["status"] == "waiting_extra_reset" and act.kind in ("week_full", "ping")
    if spared and n >= sprint.TRIES:        # cut off after its last message, or a check came first
        return _sprint_unanswered(row, sid, act, n, "no reply")
    last = n + 1 >= sprint.TRIES
    silent = []                             # why there is no message after all: the act is done with

    def attempt(at, sent, retry=sprint.RETRY_AFTER, msg=None):
        _sprint_note(row["id"], **{part: {"key": key, "kind": act.kind, "n": n + 1, "at": at.isoformat(), "sent": sent,
                                         "read": now.isoformat(), "retry_min": retry.total_seconds() / 60,
                                         **({"text": _sprint_text(msg)} if msg else {})}})

    def look():
        r = _sprint_live(now, last, session=False)
        _sprint_rules(row, sid, r)
        until = _full_until(r)
        if until is None:
            _sprint_note(row["id"], full=None)
        elif _round_reset(until) > now:
            _sprint_note(row["id"], full={"until": _round_reset(until).isoformat(), "at": now.isoformat()})
        return ""

    def send(plan, check):
        if n >= sprint.TRIES:               # cut off after its last message: no reply came since
            raise SprintOver("no reply")
        if act.kind in ("week_full", "end") and plan != "send-keys":
            silent.append("the session is not running")
            return ""
        if act.kind == "end":
            r = _sprint_live(now, last)
            if r.week_pct >= 100 or r.session_pct >= 100:
                silent.append("the session is at its limit")
                return ""
        else:
            r, again = _sprint_usage(row, sid, act, now, last and not spared)
            if r is None:
                return again

        def sending(msg):
            check(again=True)
            cur = driven_sprint(sid)
            if cur is None or cur["id"] != row["id"] or cur["status"] != row["status"]:
                raise NotNow("the sprint was ended", _now())
            attempt(_now(), True, msg=msg)
        return sprint_send(row, sid, act, r, now, plan, args, sending)
    retry = sprint.METER_RETRY if act.kind == "check" else sprint.RETRY_AFTER
    try:
        why, res = (None, look()) if act.kind == "check" else send_to_idle(sid, now, send)
        if why is not None:
            _sprint_waits(row, sid, act, why, now)
            return res, f"sprint {key}: waits, {why}; again at {berlin(res)}"
        if isinstance(res, datetime):
            return res, f"sprint {key}: at a limit, again at {berlin(res)}"
        error = res
    except NotNow as e:                     # a check's reading (send_to_idle takes a message's)
        return e.args[1], f"sprint {key}: waits, {e.args[0]}; again at {berlin(e.args[1])}"
    except SprintMoved as e:
        return None, f"sprint {key}: planned anew ({e})"
    except SprintOver as e:
        if spared and isinstance(e, SprintMeterFull):
            return _sprint_unanswered(row, sid, act, n, str(e))
        fail_sprint(row, sid, f"{act.kind} given up", f"{e} ({n} attempts, {key})")
        return None, f"sprint {key}: failed ({e})"
    except Exception as e:   # noqa: BLE001 - a failed attempt: counted, logged, retried at most TRIES times
        error = f"{type(e).__name__}: {str(e)[:500]}"
        if isinstance(e, SprintMeterMissing):
            retry = sprint.METER_RETRY
        p = _sprint_parts(row["id"]).get(part) or {}
        if p.get("key") != key or p.get("n") != n + 1:      # nothing went out
            attempt(now, False, retry)
    if not error:
        done = f"no message, {silent[0]}" if silent else "read" if act.kind == "check" else "sent and answered"
        if act.kind == "end":
            _sprint_forget(row["id"])
        elif act.kind == "check":
            _sprint_note(row["id"], look=None)
            _sprint_gone_cold(sid, _now())
        elif silent:
            _sprint_note(row["id"], told=True)
        else:
            _sprint_note(row["id"], sent=now.isoformat(), **{"try": None, "wait": None},
                         **({"started": True} if act.kind == "start" else {"told": True} if act.kind == "week_full" else {}))
        return None, f"sprint {key}: {done}"
    later = _now()
    cur = driven_sprint(sid)
    again = sprint_next(cur, sid, later) if cur else None
    if again is None or again.key != key:                   # it stopped on a limit notice, or it did go on
        return None, f"sprint {key}: {error}, but the plan moved on ({again.key if again else 'none'})"
    log(f"ERROR: sprint {key}: attempt {n + 1} of {sprint.TRIES} failed: {error}")
    if last and spared:
        return _sprint_unanswered(row, sid, act, n + 1, error)
    if last:
        fail_sprint(row, sid, f"{act.kind} given up after {n + 1} attempts", f"{error} ({key})")
        return None, f"sprint {key}: failed ({error})"
    return later + retry, f"sprint {key}: attempt {n + 1} failed ({error}), again at {berlin(later + retry)}"


# ---------------------------------------------------------------- the passes as runner jobs (phase 3a S6)
# docs/phase3a_plan.md §5 S6. The watcher (run(), the legacy mode until S9 removed both) called each pass's
# plan and act step in its loop (watch_pass, last_mile_pass, deferred_window_start_pass, fillup_pass, watch_run_usage,
# compaction_pass). The resident runner calls the same steps as jobs (`runner_jobs.py <job> [--key K]` ->
# runner_pass). Its ticks only read and plan, so a rerun is safe: `watch` (every 60 s: the detection and
# the plan steps of the last stretch, the postponed / planned starts and the fill-up), `compaction_check`
# (60 s) and `run_readings` (5 min). What types into the session is an act run of its own (last_stretch,
# deferred_start, fillup, compaction) at the time its plan step stored: the plan step writes
# acts.<job>:<sid8> = {key: the pass's dedup key, at, run: the run's key, session} into the runner state
# 'keepalive.watch' (store_act; phase 3b S3: one plan per task-manager of the registry, store.task_managers,
# so the key and the run key carry the session's first 8 characters); the runner wakes at `at` and starts
# the act under `run` (runner.planned_act); the act
# re-plans first (still the same dedup key, still due) and then acts as the watcher does, with the
# watcher's dedup (handled, compactions: a rollback to legacy starts nothing twice). An act cut off by a
# restart is never rerun (D-257: its run key is settled). The watcher's in-memory timing is stored
# instead: a HOLD's recheck, the owner-busy retry and a planned start are the act's `at`; the next
# last-stretch slot start and the fill-up's usage refresh ahead of its start are the watch tick's
# next_due. Sprint mode S2: the `sprint` act (the section above) is planned by the watch tick too. Its
# log-once memory (MEMO) is kept in the same state between the runs. Since S9 the watcher's
# STOP and PAUSED files hold nothing: automation_paused (D-235) is the one switch (the jobs' paused
# policy, runner.JOBS, and the passes' own pause checks).

WATCH_FILE = None        # the runner state 'keepalive.watch' lives in the DB only (never a file)
ACT_JOBS = ("last_stretch", "deferred_start", "fillup", "compaction")      # those with a pre-S3 key (not "sprint")
RUN_KEY_RE = re.compile(r"[^A-Za-z0-9_.:+-]")
RUN_KEY_MAX = 128
SESSION_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# The log-once lines of the three passes are per task-manager (phase 3b S3): _LINES = {session: {name:
# line}}, swapped into the module's _WATCH_LINE / _FILLUP_LINE / _COMPACT_LINE around each session's step
# (lines_of), so two sessions' alternating lines don't log themselves every minute.
LINE_NAMES = ("_WATCH_LINE", "_FILLUP_LINE", "_COMPACT_LINE")
_LINES = {}
MEMO = ("_LINES", "_PAUSE_LOGGED", "_FILLUP_BUSY", "_LOGIN_LOGGED")


def load_watch():
    return runner_state.load("keepalive.watch", WATCH_FILE, {"acts": {}, "memo": {}, "sprint": {}})


def save_watch(d):
    """-> stored."""
    ok = runner_state.save("keepalive.watch", d, WATCH_FILE)
    if not ok:
        log("the passes' runner state (keepalive.watch) was not saved (recorded in data/ALERTS.fallback.md)")
    return ok


def act_name(job, sid):
    """The plan key of the act `job` of the task-manager `sid` (phase 3b S3): <job>:<sid8>."""
    return runner_state.act_name(job, sid)


def act_run_key(key, at, sid=None):
    """The run key of the act for the dedup key `key` at `at` (runner_runs: one run per key; the
    dedup key is the same for every task-manager, so the run key carries the session's 8 characters)."""
    tail = "." + at.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
    head = f"{sid[:8]}." if sid else ""
    return RUN_KEY_RE.sub("_", head + str(key))[:RUN_KEY_MAX - len(tail)] + tail


def drop_legacy_acts():
    """Drop the plans stored under the pre-S3 keys acts.<job> (no session suffix): nothing reads them
    any more (the runner and run_act look up acts.<job>:<sid8>), so they would only linger. Writes
    only when there is one, i.e. once. -> the dropped names."""
    doc = load_watch()
    acts = doc.get("acts") or {}
    old = [j for j in ACT_JOBS if j in acts]
    if old:
        for j in old:
            acts.pop(j)
        save_watch(doc)
        log(f"dropped the pre-S3 act plans {', '.join(f'acts.{j}' for j in old)} (now one per task-manager)")
    return old


def _act_entry(key, at, sid, run=None):
    return {"key": key, "at": at.astimezone(UTC).isoformat(), "run": run or act_run_key(key, at, sid), "session": sid}


def _act_cut_off(job, run, sid):
    """The stored act's run `run` was cut off (a timeout, or a runner restart: run_act never
    rewrote its entry) and the pause that cut-off raised (D-239/D-257) is cleared: its entry is
    stale. While paused (sid's project too) it stays (no retry while paused); a running run stays."""
    import failstop
    import store
    conn = store.connect()
    try:
        rows = store.key_runs(conn, job, run)
    finally:
        conn.close()
    if not rows or any(r["status"] == "running" for r in rows):
        return False
    return not failstop.paused(session=sid)["paused"]


def store_act(job, sid, key, at, now, hold=False):
    """A plan step's result for the act job `job` of the task-manager `sid`: the dedup key and the time it is due (None: no
    act; the stored one is dropped). An act due now that is pending already (the same key, its time
    come, not run yet: an act always rewrites or drops its entry when it ends) keeps its time and so
    its run key: a plan each minute never plans it twice. An act due now with none pending is due at
    `now` (a new run key: a retry after an act that did not start it). hold: a stored act of the same
    key keeps its time whatever it is (a HOLD's recheck the act returned). A stored act whose run was
    cut off is replaced once the owner cleared the pause (_act_cut_off; `sid`: whose project's pause
    counts too), so the plan decides anew. -> the stored time or None."""
    doc = load_watch()
    acts = doc.setdefault("acts", {})
    name = act_name(job, sid)
    cur = acts.get(name) if isinstance(acts.get(name), dict) else None
    if key is None or at is None:
        if name in acts:
            acts.pop(name)
            save_watch(doc)
        return None
    stale = cur is not None and _act_cut_off(job, cur.get("run"), sid)
    cur_at = parse_ts(cur.get("at")) if cur is not None and cur.get("key") == key and not stale else None
    if cur_at is not None and (hold or cur_at == at or (at <= now and cur_at <= now)):
        return cur_at
    if at <= now:
        at = now
    ent = _act_entry(key, at, sid)
    if stale and ent["run"] == cur.get("run"):
        ent = _act_entry(key, at, sid, act_run_key(f"{key}.", at, sid))
    if stale:
        log(f"{job}: the act {cur.get('run')} was cut off and the pause is cleared; planned anew as {ent['run']}")
    acts[name] = ent
    save_watch(doc)
    return at


def _act_done(job, sid, key, run, nxt, now):
    """An act ended: its entry is dropped (nxt None) or due again at `nxt` (never under the run key
    that just ran), unless a plan step replaced it meanwhile."""
    doc = load_watch()
    acts = doc.setdefault("acts", {})
    name = act_name(job, sid)
    cur = acts.get(name)
    if isinstance(cur, dict) and cur.get("run") != run:
        return
    if nxt is None:
        if name in acts:
            acts.pop(name)
            save_watch(doc)
        return
    run2 = act_run_key(key, nxt, sid)
    if run2 == run:
        run2 = act_run_key(f"{key}.", max(nxt, now), sid)
    acts[name] = _act_entry(key, nxt, sid, run2)
    save_watch(doc)


def _memo_get():
    g = globals()
    return {"_PAUSE_LOGGED": {("*" if k is None else k): v for k, v in g["_PAUSE_LOGGED"].items()},
            "_FILLUP_BUSY": {k: v.astimezone(UTC).isoformat() for k, v in g["_FILLUP_BUSY"].items()},
            "_LINES": json.loads(json.dumps(g["_LINES"])),       # a copy: lines_of changes it in place
            **{n: g[n] for n in MEMO if n not in ("_PAUSE_LOGGED", "_FILLUP_BUSY", "_LINES")}}


def memo_load(doc):
    """The passes' log-once memory (MEMO) from the runner state into this process. -> its encoded
    form (memo_save writes what changed)."""
    g = globals()
    memo = doc.get("memo") or {}
    for n in MEMO:
        if n not in memo:
            continue
        v = memo[n]
        if n == "_PAUSE_LOGGED":
            v = {(None if k == "*" else k): r for k, r in (v or {}).items()}
        elif n == "_FILLUP_BUSY":
            v = {k: parse_ts(t) for k, t in (v or {}).items() if t}
        g[n] = v
    return _memo_get()


def memo_save(doc, before):
    now = _memo_get()
    changed = {n: v for n, v in now.items() if v != before.get(n)}
    if changed:
        doc.setdefault("memo", {}).update(changed)
        save_watch(doc)


def plan_deferred_act(sid, now, st=None):
    """The plan step of the postponed / planned start as an act (deferred_plan): due at its
    recheck time (+ WAKE_SLACK, as the watcher woke for it)."""
    p = deferred_plan(sid, now, st if st is not None else load_state())
    if p is None:
        return store_act("deferred_start", sid, None, None, now)
    due = parse_ts(p[1].get("recheck_at")) or now
    return store_act("deferred_start", sid, p[0], due + WAKE_SLACK, now)


def _fillup_act_at(d, due, fire_now):
    """When the fill-up's act is due (its plan `d`, the time to look again `due`): a start that is
    due or planned (at it, + WAKE_SLACK), the retry after the owner was busy; None: no act (the
    watch tick decides again at `due`)."""
    planned = d.get("status") == "wait" and due is not None and due == d.get("start")
    if fire_now or planned:
        return (d.get("start") or due) + WAKE_SLACK
    if d.get("status") == "fire" and due is not None:    # the owner was busy (OWNER_BUSY): the retry
        return due
    return None


def _fillup_plan_any(sid, now):
    """fillup_plan, or a --plan-fillup-test entry's plan. -> (decision, due, fire now)."""
    test = load_fillup().get("test")
    if isinstance(test, dict) and test.get("session") == sid:
        d = fillup_test_plan(sid, now, test)
        return d, d.get("recheck_at"), d["status"] == "fire"
    return fillup_plan(sid, now)


def watch_tick(sid, now, args):
    """The runner's `watch` job: the detection (watch_pass) and the plan steps of the last stretch,
    the postponed / planned start, the fill-up and an open sprint (their acts stored, store_act). Each part's
    failure is reported as the watcher reports it (fail_stop) and the others still run. -> the
    result, next_due: the next last-stretch slot start, the fill-up's prefetch or recheck time."""
    st = load_state()
    nxt = []
    try:
        lm = last_mile_next_start(now)
        if lm is not None:
            nxt.append(lm + WAKE_SLACK)
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235); the other parts go on
        fail_stop("last-stretch slot time failed", f"{type(e).__name__}: {e}")
    try:
        watch_pass(sid, now, st)
        p = last_stretch_plan(sid, now, st)
        store_act("last_stretch", sid, p and p["key"], p and now, now, hold=True)
    except Exception as e:   # noqa: BLE001
        fail_stop(f"watcher pass failed: {type(e).__name__}", str(e)[:500])
    try:
        plan_deferred_act(sid, now, st)
    except Exception as e:   # noqa: BLE001
        fail_stop(f"postponed window-start pass failed: {type(e).__name__}", str(e)[:500])
    try:
        d, due, fire_now = _fillup_plan_any(sid, now)
        at = _fillup_act_at(d, due, fire_now)
        store_act("fillup", sid, d.get("key") if at else None, at, now)
        start = d.get("start")
        if at is not None and not fire_now and isinstance(start, datetime) and start - FILLUP_PREFETCH > now:
            nxt.append(start - FILLUP_PREFETCH)          # refresh the usage ahead of the start
        elif at is None and isinstance(due, datetime):
            nxt.append(due + WAKE_SLACK)                  # decide again then (a hold, a wait)
    except Exception as e:   # noqa: BLE001
        fail_stop("fill-up pass failed", f"{type(e).__name__}: {e}")
    try:
        plan_sprint_act(sid, now)
    except Exception as e:   # noqa: BLE001 - only with a sprint open or a DB that can't be read
        fail_stop(f"sprint plan failed: {type(e).__name__}", str(e)[:500], session=sid)
    later = [t for t in nxt if t > now]
    return {"status": "ok", "note": "", "next_due": min(later).astimezone(UTC).isoformat() if later else None}


def compaction_check_tick(sid, now, args):
    """The runner's `compaction_check` job: the check (compaction_plan); a compaction due is
    stored as the `compaction` act."""
    try:
        d, ready = compaction_plan(sid, now, args)
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235), reported as the watcher did
        fail_stop(f"compaction pass failed: {type(e).__name__}", str(e)[:500])
        return {"status": "ok", "note": "the check failed"}
    store_act("compaction", sid, d.key if ready else None, now if ready else None, now, hold=True)
    return {"status": "ok", "note": d.reason if d is not None else ""}


def run_readings_tick(sid, now, args):
    """The runner's `run_readings` job (D-207; watch_run_usage reports its own failure), then the pace watch on it
    (D-698; not while automation is paused)."""
    watch_run_usage(sid, now)
    if automation_paused("the pace watch", sid):
        return {"status": "ok", "note": ""}
    try:
        return {"status": "ok", "note": pace_watch_tick(sid, now)}
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235); the other sessions' ticks go on
        fail_stop(f"pace watch failed: {type(e).__name__}", str(e)[:500], session=sid)
        return {"status": "ok", "note": "the pace watch failed"}


# ---- 3c S2's detector (docs/phase3c_plan.md §6 question 1, D-144's "other long-running agents"): a
# review or request session that is not ended, passed D-218's age test (its transcript's first entry
# is before the current session window started, compact_timing.ran_before_window) and is live in its
# tmux session gets one alert: S2 (its compaction) is built on the first hit. Nothing is compacted or
# typed. Its record is a run_log row (component compaction, ELIGIBLE, once per session), written before
# the alert, so a session alerts once, across the runner's restarts. One whose tmux session is gone is
# a stale row (a one-off review that finished): it is ended (driven.set ended_at, audited), so it is
# checked once. Once per compaction_check tick (TICK_ONCE), not per task-manager. The tmux checks run
# only for the rows that passed the age test and are neither reported nor ended, oldest first, at most
# LONG_RUN_TMUX_MAX in one tick (the tick's timeout counts that many tmux_has calls,
# runner_jobs.TICK_ONCE_CALLS); every row checked is reported or ended, so the rest are the next
# tick's (logged), and no number of stale rows makes the check fail.
LONG_RUN_KINDS = ("review", "request")
LONG_RUN_TMUX_MAX = 6


def window_start_now(now):
    """The start of the session window open now: its reset (the usage cache) - one session length.
    None while none is open (no reset, or a past one: nothing ran for a session length, so no
    session is working into this window). A failed read raises."""
    reset = ((usage_cache_checked() or {}).get("session") or {}).get("resets_at")
    if not isinstance(reset, datetime) or reset <= now:
        return None
    return _round_reset(reset) - afclaude_config.SESSION_LENGTH


def _long_once(sid):
    return f"long-running {sid}:"


def long_running_sessions(now):
    """The rows 3c S2's detector checks in tmux now (see the section comment): [(row, first
    activity, window start)], oldest first, those already reported left out. A DB or transcript
    failure raises."""
    import compact_timing as ct
    import store
    start = window_start_now(now)
    if start is None:
        return []
    conn = store.connect()
    try:
        rows = store.retrying(lambda: [r for r in store.driven_sessions(conn, include_ended=False)
                                       if r["kind"] in LONG_RUN_KINDS
                                       and not store.has_run_log(conn, "compaction", "ELIGIBLE",
                                                                 _long_once(r["session_id"]))], conn)
    finally:
        conn.close()
    aged = []
    for r in rows:
        path = transcript_path(r["session_id"])
        first = ct.first_activity(path) if path else None
        if ct.ran_before_window(first, start) and r.get("tmux"):
            aged.append((r, first, start))
    return sorted(aged, key=lambda a: (a[1], str(a[0]["session_id"])))


def _end_stale(r, arm):
    """End the driven_sessions row `r` whose tmux session is gone (driven.set, audited; a dry run
    only logs it). A failed write raises."""
    import actions
    import store
    sid = str(r["session_id"])
    line = f"long-running check: the {r['kind']} row of {sid[:8]} ended, its tmux session {r['tmux']} is gone"
    if not arm:
        log(f"{line} (dry-run: not ended)")
        return
    conn = store.connect()
    try:
        actions.perform(conn, "driven.set", {"session_id": sid, "ended_at": store.now_iso()},
                        actor=identity.runner_actor("keepalive", conn), via="runner")
    finally:
        conn.close()
    log(line)


def long_running_check(now, arm):
    """3c S2's detector: of the rows long_running_sessions finds (at most LONG_RUN_TMUX_MAX), a live
    one alerts once after its run_log row, one whose tmux session is gone is ended (_end_stale);
    armed only (a dry run logs both). -> the sessions alerted (id8). A failure raises."""
    out = []
    todo = long_running_sessions(now)
    if len(todo) > LONG_RUN_TMUX_MAX:
        log(f"long-running check: {len(todo)} rows to check, {LONG_RUN_TMUX_MAX} now, the rest in the next ticks")
    for r, first, start in todo[:LONG_RUN_TMUX_MAX]:
        if not tmux_has(r["tmux"]):
            _end_stale(r, arm)
            continue
        sid = str(r["session_id"])
        line = (f"{r['kind']} session {sid[:8]} (tmux {r['tmux']}, task {r.get('task_id')}) ran longer than one "
                f"session length (D-218): its first activity {berlin(first)} is before the session window that "
                f"started {berlin(start)}")
        if not arm:
            log(f"long-running session: WOULD ALERT (dry-run): {line}")
            continue
        if not _run_log("ELIGIBLE", f"{_long_once(sid)} {line}", sid, _long_once(sid), component="compaction"):
            continue                       # another pass wrote its row (and alerted) in between
        log(f"long-running session: {line}")
        alert(f"a {r['kind']} session ran longer than one session length: {sid[:8]}",
              f"{line}. Nothing compacts it yet: phase 3c S2 is built on the first such session "
              "(docs/phase3c_plan.md §6 question 1); until then it runs on as it is.")
        out.append(sid[:8])
    return out


def long_running_tick(now, args):
    """long_running_check for the compaction_check tick; a failure is reported as the watcher's
    (fail_stop) and the tick goes on."""
    try:
        hits = long_running_check(now, getattr(args, "arm", False))
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235), reported as the watcher did
        fail_stop(f"long-running session check failed: {type(e).__name__}", str(e)[:500])
        return {"note": "the long-running session check failed"}
    return {"note": f"long-running: {', '.join(hits)} alerted" if hits else ""}


def prompt_watch_tick(sid, now, args):
    """The runner's `prompt_watch` job (D-423, D-424): a session standing still on a prompt (permission_prompt.py's
    second net). Each look's failure is reported, the other still runs."""
    import permission_prompt
    note = ""
    try:
        note = permission_prompt.watch_pane(sid, now)
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235)
        fail_stop(f"look for an open prompt failed: {type(e).__name__}", str(e)[:500])
    try:
        permission_prompt.watch_open_calls(sid, now)
    except Exception as e:   # noqa: BLE001
        fail_stop(f"open-call check failed: {type(e).__name__}", str(e)[:500])
    return {"status": "ok", "note": note}


def goal_past_reset_notice(goal_at, reset):
    """The owner's notice when the weekly reset moved before the date set for a full week (D-681, D-345)."""
    return ("The date for a full week no longer applies",
            f"The weekly reset moved to {_day_hm(reset, goal_at)}, which is before the date you had set "
            f"({_day_hm(goal_at, reset)}).\n"
            "What it means: the date and the reserve are cleared, and the week is filled right before its reset, as usual.\n"
            "What you can do: set a new date if you still want one in the new week.")


def week_goal_tick(now, args):
    """Once per watch tick: a stored week goal (D-681) whose week is over is cleared, one whose weekly reset moved gets
    the new time, or is cleared with a notice when the goal now lies after the reset (week_goal.fate). Reads the
    usage cache only while a goal is stored, and only a reading taken since it was set counts."""
    import actions
    import store
    try:
        g = afclaude_config.week_goal()
        if g is None:
            return {"note": ""}
        u = usage_cache_checked() or {}
        reset = (u.get("weekly") or {}).get("resets_at") if u.get("fetched_at") and u["fetched_at"] >= g.set_at else None
        what = week_goal.fate(g, reset, now)
        if what == "keep":
            return {"note": ""}
        set_at, who = g.set_at.isoformat(), {"actor": "runner:keepalive", "via": "runner"}
        conn = store.connect()
        try:
            if what == "moved":
                actions.perform(conn, "goal.moved", {"set_at": set_at, "weekly_reset": reset.isoformat()}, **who)
                note = f"the weekly reset moved to {berlin(reset)}, the week goal stays"
            else:
                if what == "past_reset":
                    title, text = goal_past_reset_notice(g.at, reset)
                    actions.perform(conn, "notice.post_once", {"title": title, "text": text,
                                                               "source": f"week-goal:{set_at}:past-reset"}, **who)
                note = "the weekly reset moved before the goal" if what == "past_reset" else "its week is over"
                actions.perform(conn, "goal.clear", {"set_at": set_at, "reason": note}, **who)
                note = f"week goal cleared: {note}"
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235); the tick goes on
        fail_stop(f"week goal check failed: {type(e).__name__}", str(e)[:500])
        return {"note": "the week goal check failed"}
    log(note)
    return {"note": note}


LOGIN_PROBE = "login probe"
PROBES = ("token-refresh request", "usage read", LOGIN_PROBE)      # record_expired's sources that are fresh calls


def session_shows_login(now):
    """A task-manager that answered after its folder's login expired is signed in there: that ends the expiry. Not when
    a fresh call was the one refused last: a session can live on with an old sign-in for a while."""
    place = claude_auth.sessions_place()
    got = claude_auth.places(claude_auth.state(USAGE_STATE_FILE))
    rec = got.get(place) or got.get(claude_auth.UNKNOWN)
    if rec is None or (rec.get("source") in PROBES and not rec.get("fails")):
        return
    for t in registry_sessions():
        if real_reply_since(transcript_path(t["session"]), parse_ts(rec["last"])):
            if claude_auth.record_ok("a session's answer", USAGE_STATE_FILE, now, place):
                log(f"Claude login works again ({t['session'][:8]} answered): the 'login expired' state is cleared")
            return


def login_probe_tick(now, args):
    """D-685: while a login is expired, one real call per place looks for the new sign-in, so the held starts, messages
    and requests go on by themselves: the token-refresh request for the default folder (poke_auth, every
    POKE_EXPIRED_INTERVAL), one Haiku turn in AFClaude's own (hostcheck.own_login_works, every
    claude_auth.OWN_PUSH_RETRY: no other call signs in there); a usage limit's answer and a session that answers count
    too (session_shows_login). An expiry nobody has told the owner of is told here."""
    st = claude_auth.state(USAGE_STATE_FILE)
    got = claude_auth.places(st)
    if not got:
        return {"note": ""}
    if claude_auth.untold(USAGE_STATE_FILE):
        fail_stop(claude_auth.SUBJECT, claude_auth.failure_detail(str(st.get("found"))))
    if claude_auth.DEFAULT in got or claude_auth.UNKNOWN in got:
        log(f"login probe: {poke_auth(now=now)}")
    if claude_auth.probe_due(claude_auth.OWN, claude_auth.OWN_PUSH_RETRY, USAGE_STATE_FILE, now):
        import hostcheck
        works, said = hostcheck.own_login_works()
        log(f"login probe in AFClaude's own Claude folder: {said}")
        if works:
            if claude_auth.record_ok("login probe", USAGE_STATE_FILE, place=claude_auth.OWN):
                log("Claude login works again (login probe): the 'login expired' state is cleared")
        elif works is None:
            login_probe_failed(claude_auth.OWN, said, now)
        else:
            claude_auth.record_expired(LOGIN_PROBE, said, USAGE_STATE_FILE, now, claude_auth.OWN)
    session_shows_login(now)
    if claude_auth.is_expired(USAGE_STATE_FILE):
        return {"note": claude_auth.WAITS}
    import runner
    runner.wake()                       # the held requests and messages: now, not at the next tick
    return {"note": "the Claude login works again"}


TICKS = {"prompt_watch": prompt_watch_tick, "watch": watch_tick, "compaction_check": compaction_check_tick, "run_readings": run_readings_tick}
TICK_ONCE = {"watch": week_goal_tick, "compaction_check": long_running_tick, "run_readings": login_probe_tick}   # once per tick, after its task-managers' passes


def _act_last_stretch(sid, now, args, key):
    st = load_state()
    p = last_stretch_plan(sid, now, st)
    if p is None or p["key"] != key:
        return None, f"last stretch {key}: nothing due any more (handled, or another slot)"
    nxt = last_stretch_act(sid, now, st, args, p)
    return nxt, f"last stretch {key}: " + (f"checks again {berlin(nxt)}" if nxt else "decided")


def _act_deferred_start(sid, now, args, key):
    st = load_state()
    p = deferred_plan(sid, now, st)
    if p is None or p[0] != key:
        return None, f"start {key}: no postponed or planned start for it any more"
    key, ent, defs = p
    due = parse_ts(ent.get("recheck_at")) or now
    if now < due:
        return due + WAKE_SLACK, f"start {key}: not due before {berlin(due)}"
    nxt = deferred_act(sid, now, st, args, key, ent, defs)
    return (nxt + WAKE_SLACK if nxt else None), f"start {key}: " + (f"again at {berlin(nxt)}" if nxt else "decided")


def _act_fillup(sid, now, args, key):
    test = load_fillup().get("test")
    if isinstance(test, dict) and test.get("session") == sid:
        d = fillup_test_plan(sid, now, test)
        if d.get("key") != key:
            return None, f"fill-up {key}: not planned any more"
        if d["status"] == "fire":
            fillup_test_act(sid, now, args, test, d)
            return None, f"fill-up {key}: fired (TEST)"
        return _fillup_act_at(d, d.get("recheck_at"), False), f"fill-up {key}: {d['status']} (TEST)"
    d, due, fire_now = fillup_plan(sid, now)
    if d.get("key") != key:
        return None, f"fill-up {key}: not planned any more ({d['status']}: {d.get('reason')})"
    if fire_now:
        nxt = fillup_act(sid, now, args, d)
        return nxt, f"fill-up {key}: " + (f"the owner was busy, again at {berlin(nxt)}" if nxt else "decided")
    return _fillup_act_at(d, due, False), f"fill-up {key}: {d['status']}: {d.get('reason')}"


def _act_compaction(sid, now, args, key):
    d, ready = compaction_plan(sid, now, args)
    if ready is None or d.key != key:
        return None, f"compaction {key}: not due any more ({d.reason if d is not None else 'off or paused'})"
    compaction_act(sid, d, *ready)
    return None, f"compaction {key}: done (see the log)"


ACTS = {"last_stretch": _act_last_stretch, "deferred_start": _act_deferred_start, "fillup": _act_fillup,
        "compaction": _act_compaction, "sprint": _act_sprint, "pace": _act_pace}


def run_act(job, run, sid, now, args):
    """The runner's act job `job` of the task-manager `sid` under its run key `run`: only while it is
    still the stored act (a plan step may have replaced it), re-planned and acted on by ACTS[job]; its
    entry is then rewritten or dropped (_act_done)."""
    cur = (load_watch().get("acts") or {}).get(act_name(job, sid))
    if not isinstance(cur, dict) or cur.get("run") != run:
        note = f"{job} {run}: not run, its plan changed since (now {cur.get('run') if isinstance(cur, dict) else 'none'})"
        log(note)
        return {"status": "ok", "note": note}
    try:
        nxt, note = ACTS[job](sid, now, args, cur["key"])
    except Exception:
        # it failed (the runner reports it: alert + pause): dropped, so once the owner cleared the pause
        # the next plan decides again, as the watcher's next pass would (a cut-off act stays until the
        # pause it raised is cleared, D-257: store_act then replaces it)
        _act_done(job, sid, cur["key"], run, None, now)
        raise
    _act_done(job, sid, cur["key"], run, nxt, now)
    return {"status": "ok", "note": note}


def _task_managers(conn):
    """store.manager_sessions, for a caller that is quiet when there is none: a project whose live driven_sessions row
    still names its task-manager's tmux session, but which has lost the session itself, raises then (D-235)."""
    import store
    tms = store.retrying(lambda: store.manager_sessions(conn), conn)
    if not tms:
        lost = [t for t in store.retrying(lambda: store.task_managers(conn), conn) if t["tmux"] and not t["session"]]
        if lost:
            raise RuntimeError(f"project {lost[0]['name']!r} has lost its task-manager session (projects.manager_session is "
                               f"empty, its tmux session {lost[0]['tmux']} is still recorded): set it again with "
                               "`python3 tasks.py project edit PROJECT --manager SESSION`")
    return tms


def registry_sessions():
    """The task-managers the per-session runner jobs act on (store.manager_sessions, rank order; a
    project with no session yet is skipped, D-281): [{session, name, paused, ...}]. None at all (a
    fresh install: no project, or none started yet) is [], nothing to do, not an error; a lost one
    raises (_task_managers)."""
    import store
    conn = store.connect()
    try:
        tms = _task_managers(conn)
    finally:
        conn.close()
    for t in tms:
        if not re.fullmatch(SESSION_RE, str(t["session"])):
            raise RuntimeError(f"project {t['name']!r}: its task-manager session must be the FULL session UUID, "
                               f"got {t['session']!r}")
    return tms


def start_session():
    """The session a session-window start is anchored on (store.start_manager: the registry's first
    unpaused task-manager); the project it continues is picked at the fire (pick_start, 3b S4).
    None: there is no task-manager yet and no project with open stages, so nothing to start. Open
    stages but no task-manager at all raises: the start can't create the first session itself; so
    does a lost one (_task_managers)."""
    import store
    conn = store.connect()
    try:
        if not _task_managers(conn):
            ready = store.retrying(lambda: store.pick_project(conn), conn)["candidates"]
            if not ready:
                return None
            raise ValueError(f"no project has a task-manager session (projects.manager_session), but {ready[0]['name']!r} "
                             f"has open stages: start it once with `python3 tasks.py run-now work {ready[0]['name']}`")
        return str(store.retrying(lambda: store.start_manager(conn), conn)["session"])
    finally:
        conn.close()


def _pass_args(sid):
    return argparse.Namespace(session=sid, arm=True, now=False, take_over_idle=False, start_key=None)


def lines_of(sid, fn, *a):
    """fn(*a) with the log-once lines of the task-manager `sid` swapped in (LINE_NAMES), kept after."""
    g = globals()
    for n in LINE_NAMES:
        g[n] = (_LINES.get(sid) or {}).get(n)
    try:
        return fn(*a)
    finally:
        _LINES[sid] = {n: g[n] for n in LINE_NAMES}


def run_tick(job, tms, now):
    """The tick `job` over every task-manager of the registry `tms` (phase 3b S3): each session's plan
    steps in rank order, then its once-per-tick part (TICK_ONCE); the result's next_due is the earliest
    of theirs, the note names the sessions that had one."""
    notes, dues = [], []
    for t in tms:
        sid = t["session"]
        res = lines_of(sid, TICKS[job], sid, now, _pass_args(sid))
        if res.get("note"):
            notes.append(f"{t['name']} {sid[:8]}: {res['note']}" if len(tms) > 1 else str(res["note"]))
        due = parse_ts(res.get("next_due"))
        if due is not None:
            dues.append(due)
    if job in TICK_ONCE:
        once = TICK_ONCE[job](now, _pass_args(None))
        if once.get("note"):
            notes.append(str(once["note"]))
    return {"status": "ok", "note": "; ".join(notes),
            "next_due": min(dues).astimezone(UTC).isoformat() if dues else None}


def runner_pass(job, key=None):
    """runner_jobs.py's entry for the watcher's passes (the section comment): the tick `job` over every
    task-manager of the registry, or the act `job` under its run key `key` on the task-manager whose
    plan it is, armed (as the watcher ran). -> {status ok|skipped, note, next_due}. A missing key raises."""
    if job not in TICKS and job not in ACTS:
        raise RuntimeError(f"unknown keep-alive pass {job!r}")
    if job in ACTS and not key:
        raise RuntimeError(f"the act {job} needs its run key")
    afclaude_config.LOG = log
    tms = registry_sessions()
    drop_legacy_acts()
    doc = load_watch()
    before = memo_load(doc)
    try:
        owner = None
        if job in ACTS:
            owner = next((t["session"] for t in tms
                          if ((doc.get("acts") or {}).get(act_name(job, t["session"])) or {}).get("run") == key), None)
        now = _now()
        if job in TICKS:
            res = run_tick(job, tms, now)
            return res if tms else dict(res, note="; ".join(filter(None, (NO_TASK_MANAGER, res["note"]))))
        if owner is None:
            note = f"{job} {key}: not run, its plan changed since (no task-manager has it planned)"
            log(note)
            return {"status": "ok", "note": note}
        return lines_of(owner, run_act, job, key, owner, now, _pass_args(owner))
    finally:
        memo_save(doc, before)


NO_TASK_MANAGER = "nothing to do yet: no project has a task-manager"

RETIRED_NOW = ("retired (phase 3b S5): run things now with `python3 tasks.py run-now work PROJECT` (continue a "
               "project's task-manager now, D-153), `run-now continue SESSION` or `run-now review`")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", default=os.environ.get("KEEPALIVE_SESSION"),
                    help="FULL session UUID to keep alive")
    ap.add_argument("--arm", action="store_true", help="actually fire resumes (default: dry-run)")
    ap.add_argument("--decide", action="store_true",
                    help="print the window + budget decision for right now and exit")
    ap.add_argument("--last-mile", action="store_true",
                    help="one-shot: continue the session if the last-mile period before the weekly reset is open")
    ap.add_argument("--window-start", action="store_true",
                    help="one-shot (the runner at each session-window start with --start-key): at a due session-window start (23:00, 04:00 by default; D-202), "
                         "continue the session if the budget rule allows")
    ap.add_argument("--start-key", metavar="KEY",
                    help="with --window-start: the session-window start the resident runner starts this for "
                         "(schedule.start_key); it must be the current one, else an error (phase 3a S5)")
    ap.add_argument("--now", action="store_true",
                    help="retired (3b S5): prints a pointer to `tasks.py run-now` and exits non-zero")
    ap.add_argument("--work-on", metavar="PROJECT",
                    help="retired (3b S5): prints a pointer to `tasks.py run-now` and exits non-zero")
    ap.add_argument("--plan-fillup-test", action="store_true",
                    help="schedule ONE test fill-up run (D-212) for --session at session reset - remaining / rate "
                         "x fillup_factor; the running watcher fires it (needs --arm to schedule)")
    ap.add_argument("--remaining", type=float, default=3.0, help="with --plan-fillup-test: session %% left to fill")
    ap.add_argument("--run-stopped", action="store_true",
                    help="the task-manager stopped cleanly: its run is over now (D-224; the session: --session, "
                         "else this Claude Code session)")
    ap.add_argument("--session-rules", choices=list(RULES_PARTS), metavar="PART",
                    help="the repo's SessionStart hook (D-225): print one part of the standing rules "
                         f"({' / '.join(RULES_PARTS)}) as hook JSON for a session started in this repo; "
                         "reads the hook input from stdin")
    ap.add_argument("--rules-for", metavar="DIR",
                    help="print the standing rules of a task-manager session working in DIR (the project's own "
                         "values, the install's command paths): what the messages to a session outside this "
                         "checkout's root tell it to run (rules_command.md)")
    ap.add_argument("--take-over-idle", action="store_true",
                    help="if an idle interactive process (e.g. an open terminal) holds the session, SIGTERM it and resume in tmux")
    ap.add_argument("--model", default=LAUNCH["model"], help="model to relaunch with (tmux resume; default: the newest Opus)")
    ap.add_argument("--effort", default=LAUNCH["effort"], help="effort to relaunch with")
    ap.add_argument("--name", default=LAUNCH["name"], help="Remote Control display name (default: the tmux name)")
    ap.add_argument("--rename-tmux", nargs=2, metavar=("OLD", "NEW"),
                    help="rename a live tmux session and its driven_sessions row (D-281: once, at a quiet moment)")
    ap.add_argument("--follow-clear", nargs=2, metavar=("OLD", "NEW"),
                    help="finish moving a session's bookkeeping after its /clear by hand (D-328: when the keep-alive "
                         "could not, its alert names both ids)")
    args = ap.parse_args()
    if args.work_on or args.now:      # D-036's flags, superseded by D-153's run-now (3b S5)
        sys.exit(f"keepalive.py {'--work-on' if args.work_on else '--now'}: {RETIRED_NOW}")
    if args.session_rules:
        return print_session_rules(args.session_rules)
    if args.rules_for:
        return print_project_rules(args.rules_for)
    if args.follow_clear:
        res = follow_clear_cli(*args.follow_clear)
        print(f"{args.follow_clear[0][:8]} -> {args.follow_clear[1][:8]}: tmux {res.get('tmux')}, projects "
              f"{res.get('projects')}, {res.get('inbox_moved')} inbox message(s) moved")
        return
    if args.rename_tmux:
        sid = rename_tmux(*args.rename_tmux)
        print(f"renamed {args.rename_tmux[0]} to {args.rename_tmux[1]} (session {sid[:8]})")
        return
    LAUNCH.update(model=args.model, effort=args.effort, name=args.name)
    global TAKE_OVER_IDLE, IGNORE_WINDOW
    afclaude_config.LOG = log            # a settings problem (DB unreadable) lands in this log
    TAKE_OVER_IDLE = args.take_over_idle
    IGNORE_WINDOW = args.now
    if args.run_stopped:
        # the stop always goes into the live state, i.e. the DB (D-161), whatever KEEPALIVE_STATE_DIR says
        sid = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
        if not sid:       # its own session, never a guessed one (phase 3b S3, D-235)
            sys.exit("--run-stopped needs the session whose run is over: --session, or run it inside that Claude Code "
                     "session ($CLAUDE_CODE_SESSION_ID)")
        t = mark_run_stopped(sid, datetime.now(UTC), runner_state.live_path("keepalive"))
        if t is None:
            sys.exit(f"run of {sid[:8]}: the stop could not be stored in the DB (kept in data/ALERTS.fallback.md)")
        print(f"run of {sid[:8]} marked stopped at {berlin(t)}")
        return
    if args.session and not args.decide:
        check_registry(args.session)
    if args.plan_fillup_test:
        if not args.session:
            sys.exit("--plan-fillup-test needs --session")
        return plan_fillup_test(args.session, args.remaining, args)
    if args.last_mile:
        if not args.session:
            sys.exit("--last-mile needs --session")
        st = load_state()
        nxt = last_mile_pass(args.session, datetime.now(UTC), st, args)
        print("not in the last mile" if not in_last_mile(datetime.now(UTC)) else
              (f"held, re-check after {berlin(nxt)}" if nxt else "done (fired or already handled)"))
        return
    if args.window_start and not args.session:
        sys.exit("--window-start needs --session")
    if args.window_start:
        # Session-window-start continue (no stall needed, D-202): budget rule + window, then fire.
        window_start_cli(args.session, datetime.now(UTC), args)
        return
    if args.decide:
        now = datetime.now(UTC)
        u = fresh_usage(now, force=True, display=True)
        nws = schedule.next_window_start(now)
        print(f"now {berlin(now)} in_window={schedule.in_window(now)} "
              f"next_window={berlin(nws) if nws else 'none'} ({schedule.describe()})")
        print(f"usage: {json.dumps(u, default=str)}")
        if claude_auth.is_expired(USAGE_STATE_FILE):
            print(f"HOLD: {claude_auth.WAITS} (D-685): no start before it, whatever the budget says below")
        d = budget_eval(u, now, display=True)
        print((d["go"], d["reason"]))
        print(d["text"])
        for line in sprint_decide_lines(u, now):
            print(line)
        if d.get("postpone") and d.get("recheck_at"):
            print(f"postponed: recheck {berlin(d['recheck_at'])}")
        w = (u or {}).get("weekly") or {}
        if w.get("resets_at"):
            setting = afclaude_config.last_mile_setting()
            A = week_aim(w["resets_at"], now)
            if A.active:        # D-681
                print(f"week goal: {berlin(A.goal)} ({A.phase} it), filled to {A.top:g}%, reserve {A.reserve_pct:.1f}% until "
                      f"the weekly reset {berlin(w['resets_at'])}")
            lm = timedelta(hours=last_mile_hours(w.get("percent"), w["resets_at"], now))
            how = ("auto: min(ceil(session windows of quota left), 2) x session length"
                   if setting == "auto" else "last_mile_hours")
            print(f"last mile ({how}): {lm} before the {A.name} → opens {berlin(A.aim - lm)}"
                  if lm > timedelta(0) else "last mile: off")
            if in_last_mile(now, u or {"weekly": {}}):     # D-389: the pace the task-manager steers by
                print(f"last stretch (D-389): {last_stretch_pace_text(now, u, detail=True)}")
        for k, v in load_deferred().items():
            print(f"postponed window start {k}: recheck {v.get('recheck_at')}")
        if d.get("forecast_source"):
            print(f"forecast: {d['forecast_source']}")
        try:
            import pacing
            for line in pacing.threshold_lines(pacing.threshold_info(now=now, decision=d)):
                print(line)
        except Exception:   # noqa: BLE001 - advisory
            pass
        sid = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
        if sid:
            print(pace_report(sid, now, u))
        if args.session:
            print(stall_status(args.session, now)[:2])
        return
    ap.print_usage(sys.stderr)
    sys.exit("keepalive.py: no action given (the watcher loop is retired, phase 3a S9: the resident runner "
             "runs its passes as jobs)")


def check_registry(session):
    """A `--session` (the runner's window_start child, whose
    {session} comes from the registry: store.start_manager) must be a task-manager of the registry
    (phase 3b S3, docs/phase3b_plan.md §3.3): else a fail-stop (alert + pause) and exit
    runner_jobs.EXIT_REPORTED (3: the failure is reported, the runner does not alert again)."""
    import store
    conn = store.connect()
    try:
        store.retrying(lambda: store.check_manager_setting(conn, session), conn)
    except ValueError as e:
        fail_stop("the keep-alive's --session disagrees with the task-manager registry", str(e))
        import runner_jobs
        sys.exit(runner_jobs.EXIT_REPORTED)
    finally:
        conn.close()


def alert(subject, body=""):
    """Failure alert (notify.py: the alerts + progress docs in the DB, a best-effort push). Never raises."""
    log(f"ALERT: {subject}")
    try:
        from notify import notify
        log(f"alert push: {notify(subject, body)}")
    except Exception as e:  # noqa: BLE001 - alerts must not take the watcher down
        log(f"alert itself failed: {e!r}")


def fail_stop(subject, detail="", session=None):
    """A failure or timeout (D-234/D-235): an ERROR line, automation_paused with the reason, an
    alert (failstop.fail with this module's log and alert). The caller aborts what it was doing.
    session: an inbox error (D-244) pauses only the project this session is the task-manager of.
    Never raises."""
    import failstop
    return failstop.fail("keepalive", subject, detail, log=log, alert=alert, session=session)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        # e.g. the 2026-09-29 00:00 fire died on "Permission denied: ka_resume.sh" and nobody noticed
        import traceback
        traceback.print_exc()
        fail_stop(f"keepalive.py crashed: {type(e).__name__}", f"{e}\n{traceback.format_exc()[-1500:]}")
        sys.exit(1)
