#!/usr/bin/env python3
"""
AFClaude dispatcher: the 10-minute pass (cron). AFClaude runs begin only at STARTS (D-205):
the session-window starts of the night window and the last-stretch slot starts, which
keepalive.py handles (the gate decides; if it passes, the start continues the task-manager,
which works its own tasks). The dispatcher starts NO task sessions and no runs of its own;
one pass per invocation does:

  1. Approved stalled sessions (D-206): store.stalled_decisions() rows whose effective
     decision is 'continue' (the owner's own sessions) are continued right at their limit
     reset (+ grace), ANY time of day: no night window and no AFClaude budget/pacing gate
     (the windows are only for AFClaude). keepalive.evaluate() checks the reset (and that live
     usage no longer shows the limit at 100%); keepalive.preflight() still applies (send-keys
     / resume / take-over of archived or idle holders; never an RC-server thread, an sdk-url
     child or a busy session). A stall held by a live `claude rc` thread child is messaged
     instead (rc_continue.py, D-288: the continue text into its inbox, verified; a failure alerts
     and pauses); one whose child has exited is left: "continue it from the app". Never
     continued (D-204: a limit hit ends an AFClaude run): the task-manager of every project
     (the registry, projects.manager_session; phase 3b S3: no machine setting, no scan of
     running watchers), every other driven session
     (driven_sessions) and AFClaude task sessions (assigned to a task or tracked as one). Forks
     (sessions sharing entry uuids, detected by the uuid of their first message)
     are grouped into families, and at most one per family is continued: the explicitly
     decided one (one-off decision or session rule), else the one with the most recent
     activity of its own (entries the other copies don't have).
  2. Verification: a continued session that shows no real reply within verify_minutes alerts;
     one refused for an expired Claude login is open again and continued after the sign-in (D-685).
  3. Cleanup (unchanged): tmux sessions the dispatcher started (tracked in its state) that
     finished (their task is done/blocked/cancelled and the session is idle, or idle for > 2 h
     after an end_turn), and are not stalled, get their tmux session killed (logged). Nothing
     else is ever killed, and never the task-manager's tmux session. The tmux names are the ones
     stored with the sessions (3b S2: driven_sessions, readable afc-... names, no name pattern);
     a gone or killed session's stall row is ended (its name free again).

Phase 3b S4: with several task-managers, a session-window start (and a postponed one, a last-stretch
slot) picks the project (store.pick_project, in keepalive.handle_fire after the gate and the timing)
and continues ITS task-manager; that selection belongs to the start, not to this pass (D-205).

Default is DRY-RUN: it decides and logs what it WOULD do and changes nothing
(no stalled.py scan, no DB writes besides store.connect()'s schema check, no
state, no ka_resume, no tmux kill). It reads the DB as the last scan left it
(export_quickview.py scans every 3 min).
--arm acts. State: the DB (runner_state "dispatcher"), log: data/dispatcher.log. Tunables are DB
settings (D-146; afclaude_config.setting): stall_take_over_idle, stall_verify_minutes,
cleanup_finished_grace_minutes, cleanup_idle_hours. data/dispatcher.json (optional) keeps only
session ids (exclude_sessions; the retired keepalive_sessions is ignored); its old tunables were imported into the DB
once. Failures (D-234/D-235): any failure or timeout is an error the owner sees (an ERROR line in
dispatcher.log = app_log, an alert through keepalive.alert) and pauses automation
(automation_paused, failstop.py) until the owner clears it (`tasks.py automation resume`); the
pass aborts what it was doing (no fallback to defaults, no "only the local watchers"). While
automation is paused the pass continues no session and kills no tmux session; it still scans,
verifies earlier continues and logs.

    dispatcher.py [--arm] [--once] [--no-scan] [--json]
"""
import argparse
import fcntl
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import keepalive as ka  # noqa: E402  (detection, window, budget, preflight, fire, alert)
import identity  # noqa: E402  (the runner actor runner:dispatcher, phase 5a A2)
import host  # noqa: E402  (host calls: local on the host, the SSH bridge inside the container)
import stalled  # noqa: E402  (scan, own markers, own list)
import store  # noqa: E402
import runner_state  # noqa: E402  (phase 2d: the state in the DB only, D-161; the log dual-written)
import afclaude_config  # noqa: E402  (settings from the DB; local identity: the task-manager session)
import failstop  # noqa: E402  (D-234/D-235: a failure is an error the owner sees, automation paused)
import workroot  # noqa: E402  (STALL_KIND: the row kind of an owner's approved stalled session)
import claude_auth  # noqa: E402  (D-320: an expired Claude login is reported plainly)
import rc_continue  # noqa: E402  (an approved continue of a live `claude rc` thread, D-288)

UTC = timezone.utc
DATA_DIR = store.import_dir()   # AFCLAUDE_DATA, no default (D-180)
STATE_FILE = os.path.join(DATA_DIR, "dispatcher_state.json")
LOG_FILE = os.path.join(DATA_DIR, "dispatcher.log")
LOCK_FILE = os.path.join(DATA_DIR, ".dispatcher.lock")
CONFIG_FILE = os.path.join(DATA_DIR, "dispatcher.json")
# data/dispatcher.json: session ids only (machine identity, D-146)
DEFAULTS = {
    "exclude_sessions": [],         # never continued, never cleaned up
}
# keys an older data/dispatcher.json may still have: the task-managers come from the registry now
# (phase 3b S3, excluded_sessions), so they are accepted and not read
RETIRED_KEYS = ("keepalive_sessions",)
# cfg key -> DB setting (actions.SETTINGS), read on every pass
SETTING_KEYS = {
    "idle_cleanup_hours": "cleanup_idle_hours",               # idle after an end_turn this long -> kill its tmux
    "finished_grace_minutes": "cleanup_finished_grace_minutes",   # task done/blocked: idle this long -> kill
    "verify_minutes": "stall_verify_minutes",                 # no real reply this long after a continue -> alert
    "take_over_idle": "stall_take_over_idle",                 # preflight: SIGTERM an idle interactive holder
}
FINISHED_TASK = ("done", "blocked", "cancelled")


# ---------------------------------------------------------------- log, state, config

def is_log_file(stream):
    """True if `stream` already writes into LOG_FILE (cron's `>> data/dispatcher.log 2>&1`)."""
    try:
        a, b = os.fstat(stream.fileno()), os.stat(LOG_FILE)
    except (AttributeError, OSError, ValueError):   # no fd (StringIO), closed, no log yet
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def log(msg):
    """Append one line to LOG_FILE and echo it to stdout, unless stdout IS the log file
    (cron redirects it there; every line used to land twice). -> True if written."""
    line = f"[{datetime.now(ka.BERLIN).strftime('%Y-%m-%d %H:%M:%S %Z')}] {msg}"
    written = False
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_FILE, "a") as fh:
            fh.write(line + "\n")
        written = True
    except OSError:
        pass
    if written:
        runner_state.log_lines("dispatcher", line, LOG_FILE)   # the live log only; never raises
    if not (written and is_log_file(sys.stdout)):
        print(line, flush=True)
    return written


def load_config(path=None, overrides=None):
    """The pass's config: the session ids of data/dispatcher.json (or `path`), the tunables from
    the DB settings (afclaude_config.settings: DB value, else the code default), then `overrides`."""
    s = afclaude_config.settings(*SETTING_KEYS.values())   # first: it imports the file's old tunables once
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(path or CONFIG_FILE) as fh:
            f = json.load(fh)
        cfg.update({k: v for k, v in f.items() if k in DEFAULTS})
        left = sorted(k for k in f if k not in DEFAULTS and k not in RETIRED_KEYS and not k.startswith("_"))
        if left:
            log(f"config {path or CONFIG_FILE}: {left} ignored (tunables are DB settings now, D-146)")
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError, AttributeError) as e:   # an error, no defaults (D-234/D-235)
        raise failstop.Failed("dispatcher config unreadable", f"{path or CONFIG_FILE}: {type(e).__name__}: {e}") from None
    cfg.update({k: s[name] for k, name in SETTING_KEYS.items()})
    for k, v in (overrides or {}).items():
        if v is not None:
            cfg[k] = v
    return cfg


def load_state():
    st = runner_state.load("dispatcher", STATE_FILE)   # the DB (D-161)
    for k in ("sessions", "handled", "starts", "alerted", "rc_held"):
        st.setdefault(k, {})
    return st


def save_state(st):
    runner_state.save("dispatcher", st, STATE_FILE)


def fail_stop(subject, detail=""):
    """A failure (D-234/D-235): ERROR line, alert (keepalive.alert), automation paused."""
    return failstop.fail("dispatcher", subject, detail, log=log, alert=lambda s, b="": ka.alert(s, b))


def alert_once(st, key, subject, body=""):
    """fail_stop once per `key` (a stall, a continue, a session; the state remembers it)."""
    if key in st["alerted"]:
        return
    st["alerted"][key] = store.iso(datetime.now(UTC))
    fail_stop(subject, body)


# ---------------------------------------------------------------- who not to touch

def excluded_sessions(cfg, conn):
    """{session id: why} for sessions the dispatcher never continues or cleans up: every task-manager
    of the registry (projects.manager_session: continued by keepalive.py at the starts) and every driven
    session but the stalled ones it continues itself (driven_sessions kinds task-manager, own, review,
    request; phase 3b S3), plus the config's exclude_sessions."""
    ex = {str(p["manager_session"]): f"task-manager of the project {p['name']!r}: no continue after a session limit (D-204), the next "
                                       "session-window start decides" for p in store.list_projects(conn)
          if p.get("manager_session")}
    for r in store.driven_sessions(conn):
        if r["kind"] != "stall":
            ex.setdefault(r["session_id"], f"a driven session ({r['kind']})")
    for s in cfg["exclude_sessions"]:
        ex.setdefault(s, "config exclude_sessions")
    return ex


# a `handled` result after which the continue did go out (every other one: tried, not done or not confirmed)
CONTINUED = ("launched", "rc-delivered", "continued-in-place")


def refused_excluded(conn, sid):
    """Why continue_now refuses a session of excluded_sessions, in words for the owner (D-345, D-263)."""
    row = store.get_driven_session(conn, sid)
    if any(p.get("manager_session") == sid for p in store.list_projects(conn)) or (row and row["kind"] != "stall"):
        return "AFClaude started or runs this session itself, so it does not continue it after a limit"
    return ("this session is on the list of sessions AFClaude must leave alone (exclude_sessions in the "
            "dispatcher's settings file)")


def refused_handled(h):
    """Why continue_now refuses a stall that has a `handled` record, in words for the owner (D-345, D-263)."""
    at = store.parse_iso(h.get("at"))
    when = f" on {at.astimezone(ka.BERLIN):%d.%m. at %H:%M}" if at else ""
    if h.get("result") in CONTINUED:
        return (f"AFClaude already continued this session after this limit{when} and does that once per limit; "
                "to go on, open the session and type 'continue'")
    return (f"AFClaude already tried to continue this session after this limit{when} and it did not work (or could "
            "not be confirmed). It does not try again for the same limit: open the session and type 'continue'")


def managed_projects(conn):
    """{manager session id: project} for projects with a manager_session."""
    return {p["manager_session"]: p for p in store.list_projects(conn) if p.get("manager_session")}


# ---------------------------------------------------------------- fork families

def first_message_uuid(path, max_lines=2000):
    """uuid of the first user/assistant entry. A fork (a resume while another
    process held the session) copies the whole history, so copies share it."""
    try:
        path = ka.refresh_listed(path)      # bridge mode: the mirror of a stored host-form path
        with open(path, errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= max_lines:
                    break
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and stalled.is_message_entry(e) and e.get("uuid"):
                    return e["uuid"]
    except OSError:
        pass
    return None


def fork_families(conn):
    """{session id: [every session id of its family]} for families of 2 or more
    (top-level transcripts known to the store that share their first message uuid)."""
    groups = {}
    for r in conn.execute("SELECT session_id, path FROM sessions WHERE path IS NOT NULL"):
        key = first_message_uuid(r["path"])
        if key:
            groups.setdefault(key, []).append(r["session_id"])
    return {sid: sorted(g) for g in groups.values() if len(g) > 1 for sid in g}


def own_activity(members):
    """{sid: latest timestamp of a message entry only this copy has (None if none)}."""
    seen = {}
    for sid in members:
        path = ka.transcript_path(sid)
        seen[sid] = {}
        if not path:
            continue
        for e in ka.iter_entries(path):
            if stalled.is_message_entry(e) and e.get("uuid"):
                seen[sid][e["uuid"]] = e.get("timestamp") or ""
    out = {}
    for sid, entries in seen.items():
        others = set().union(*(set(v) for k, v in seen.items() if k != sid))
        own = [ts for u, ts in entries.items() if u not in others]
        out[sid] = max(own) if own else None
    return out


def family_winner(conn, members):
    """(winner, why): the explicitly decided member (one-off decision or session
    rule for 'continue'), else the one with the most recent own activity."""
    act = own_activity(members)
    explicit = [m for m in members
                if (lambda d: d[0] == "continue" and d[1] and not d[1].startswith("project_rule"))(
                    store.effective_decision(conn, m))]
    pool, why = (explicit, "explicitly decided") if explicit else (members, "most recent own activity")
    return max(pool, key=lambda m: (act.get(m) or "", m)), why


# ---------------------------------------------------------------- helpers

def kill_tmux(name):
    """tmux kill-session `name` on the host -> (rc, stderr) of the kill. tmux can kill the session
    and still exit 1 with "no current client" (no terminal attached, as in the rename incident
    2026-10-22 05:16), so rc decides nothing: success is the session being gone (ka.tmux_has).
    Still there, or the has-session check fails: raises (D-235)."""
    r = host.run_on_host(["tmux", "kill-session", "-t", "=" + name], timeout=30)
    err = (r.stderr or "").strip()
    if ka.tmux_has(name):
        raise RuntimeError(f"tmux kill-session {name} failed, the session still runs: rc={r.returncode} {err[:200]}")
    return r.returncode, err


def is_afclaude_cwd(cwd):
    return any(mk in (cwd or "") for mk in stalled.OWN_CWD_MARKERS)


def session_cwd(conn, sid):
    """The cwd to continue `sid` in. A driven_sessions row with a cwd decides (5e): ka.launch_cwd, which raises
    LaunchCwdGone when that directory is gone and LaunchCwdError when it could not be checked (D-235). The
    owner may have moved the folder of a stalled session of theirs (the path map of a move skips those rows
    too): for such a row the transcript's last cwd is tried before the gone one is raised. Without a row
    cwd (the first continue): the transcript's last cwd or the sessions row's, the first that is there on the
    host, else None (not resumable); one that could not be checked raises here too."""
    row = store.get_driven_session(conn, sid) or {}

    def recorded():
        path = ka.transcript_path(sid)
        return (ka.last_message(path) or {}).get("cwd") if path else None
    if row.get("cwd"):
        try:
            return ka.launch_cwd(conn, sid)
        except ka.LaunchCwdGone:
            cwd = recorded() if row["kind"] == workroot.STALL_KIND else None
            if not cwd or cwd == row["cwd"]:
                raise
            ka.check_host_dir(cwd)
            return cwd
    for cwd in dict.fromkeys((recorded(), (store.get_session(conn, sid) or {}).get("cwd"))):
        if cwd:
            try:
                ka.check_host_dir(cwd)
                return cwd
            except ka.LaunchCwdGone:
                pass               # not there: the next candidate
    return None


def session_model(sid):
    """Model of the session's last real (non-synthetic) assistant message, or None."""
    path = ka.transcript_path(sid)
    model = None
    for e in ka.iter_entries(path) if path else ():
        m = (e.get("message") or {}).get("model")
        if e.get("type") == "assistant" and not e.get("isSidechain") and m and m != "<synthetic>":
            model = m
    return model


def reply_after(sid, since):
    """First real (non-synthetic) assistant entry newer than `since`, or None."""
    path = ka.transcript_path(sid)
    if not path:
        return None
    for e in ka.iter_entries(path):
        ts = ka.parse_ts(e.get("timestamp"))
        m = e.get("message") or {}
        if e.get("type") == "assistant" and ts and ts > since and m.get("model") not in (None, "<synthetic>"):
            return e
    return None


def task_of(conn, sid):
    """The open AFClaude task this session works on (in_progress / finishing / blocked), or None."""
    return next((t for t in store.list_tasks(conn, status=["in_progress", "finishing", "blocked"])
                 if t["assigned_session"] == sid), None)


# ---------------------------------------------------------------- the pass

class Pass:
    def __init__(self, conn, cfg, st, now, arm, usage_getter=None, quiet=False):
        self.conn, self.cfg, self.st, self.now, self.arm = conn, cfg, st, now, arm
        self.quiet = quiet                 # a run-now continue: its request alerts a failure once (D-282), not here
        self.usage_getter = usage_getter or ka.fresh_usage
        self.paused = None                 # the automation_paused reason while paused (run())
        self.report = {"continue": [], "skip": [], "cleanup": [], "verify": []}
        self.day = now.astimezone(ka.BERLIN).date().isoformat()

    # -- bookkeeping
    def skip(self, what, why):
        self.report["skip"].append(f"{what}: {why}")

    def alert_once(self, key, subject, body=""):
        if not self.quiet:
            alert_once(self.st, key, subject, body)

    def track(self, sid, tmux, **info):
        prev = self.st["sessions"].get(sid, {})
        own_tmux = info.pop("own_tmux")
        self.st["sessions"][sid] = dict(prev, **info, tmux=tmux, status="running",
                                        own_tmux=own_tmux or (prev.get("own_tmux") and prev.get("status") == "running"),
                                        sent_at=store.iso(self.now), verified=None)

    # -- 1. approved stalled sessions (D-206)
    def afclaude_run(self, sid, managed):
        """Why `sid` is an AFClaude run that is never continued at a limit reset (D-204), or None."""
        if sid in managed:
            return (f"task-manager of the project {managed[sid]['name']!r}: no continue after a session limit "
                    f"(D-204), the next session-window start decides (several task-managers: phase 3b)")
        t = task_of(self.conn, sid)
        if t or self.st["sessions"].get(sid, {}).get("kind") == "task":
            what = f"task #{t['id']}" if t else "an AFClaude task"
            return f"AFClaude task session ({what}): no continue after a session limit (D-204)"
        return None

    def stalled_candidates(self, excluded):
        managed = managed_projects(self.conn)
        fams = fork_families(self.conn)
        out = []
        for r in store.stalled_decisions(self.conn):
            sid = r["session_id"]
            label = f"stalled {sid[:8]}"
            approved = r["decision"] == "continue"
            if sid in excluded:
                if approved or r["decision"] is None:
                    self.skip(label, f"skipped: {excluded[sid]}")
                continue
            run = self.afclaude_run(sid, managed)
            if run:
                if r["decision"] != "ignore":
                    self.skip(label, run)
                continue
            if not approved:
                self.skip(label, "ignored" if r["decision"] == "ignore" else "undecided (waiting for the user)")
                continue
            fam = fams.get(sid)
            if fam:
                if set(fam) & set(excluded):
                    self.skip(label, f"fork family {[m[:8] for m in fam]} contains an excluded session")
                    continue
                winner, why = family_winner(self.conn, fam)
                if winner != sid:
                    self.skip(label, f"fork of {winner[:8]} (family {[m[:8] for m in fam]}; {why} wins)")
                    continue
            key = r.get("stall_uuid") or r.get("stalled_since")
            h = self.st["handled"].get(key)
            if h:
                self.skip(label, f"this stall was already continued at {h.get('at')} ({h.get('result')})")
                continue
            out.append((r, key))
        return out

    def continue_stalled(self, r, key, refused=False):
        """D-206: right at the reset (+ grace), any time of day, no window / budget / pacing gate;
        the preflight still refuses RC-server threads, sdk-url children and busy sessions; a live rc
        thread child is messaged instead (continue_rc), an exited one is left to the app.
        -> (outcome, detail) for a run-now request (continue_now, phase 3b S5; the pass ignores it):
        "started" (detail: the tmux name), "delivered" (an rc thread: detail = its registry name),
        "refused" (it can't run now: not at its reset, held by the owner, not resumable), "failed"
        (alerted and paused here already) or "dry-run".
        refused: its first continue was refused for an expired login (verify, D-685), which ended the limit notice the
        reset was read from; it has passed already."""
        sid = r["session_id"]
        label = f"stalled {sid[:8]}"
        action, detail, _ = ka.evaluate(sid, self.now, self.usage_getter) if not refused else (
            "FIRE", "the sign-in works again; the continue after its limit was refused for the expired login", None)
        if action != "FIRE":
            self.skip(label, f"{action}: {detail}")
            if action == "USAGE_FAILED" and ka.usage_waits_login():
                return claude_auth.WAITS, ""        # D-685: no failure, the next pass after the sign-in continues it
            # the usage reading failed: fresh_usage alerted and paused already
            return ("failed" if action == "USAGE_FAILED" else "refused"), f"{action}: {detail}"
        try:
            cwd = session_cwd(self.conn, sid)
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): alerted, paused; it never ends the pass
            gone = isinstance(e, ka.LaunchCwdGone)
            if gone and (store.get_driven_session(self.conn, sid) or {}).get("kind") == workroot.STALL_KIND:
                # the owner's own session, whose folder they removed: not resumable, no failure of AFClaude's
                self.skip(label, f"not resumable: {e}"[:300])
                return "refused", f"not resumable: {e}"[:300]
            why = f"no launch cwd: {type(e).__name__}: {e}"[:300]
            if self.arm:
                subject = f"dispatcher did NOT continue {sid[:8]}: no launch cwd"
                if gone:
                    self.st["handled"][key] = {"at": store.iso(self.now), "result": "cwd-error", "error": str(e)[:300]}
                    self.alert_once(f"cwd:{key}", subject, str(e)[:500])
                elif not self.quiet:   # the check could not run and nothing was launched: not handled, so it is
                    fail_stop(subject, why)   # tried again once the pause is cleared, and alerts each time
            self.skip(label, why)
            return "failed", why
        if not cwd:
            self.skip(label, "no existing working directory recorded; not resumable")
            return "refused", "no existing working directory recorded; not resumable"
        try:   # its readable tmux name (3b S2), stored before the launch (armed)
            tmux = ka.claim_tmux(sid, "stall", title=r.get("title"), arm=self.arm,
                                 actor=identity.DISPATCHER,
                                 conn=self.conn)
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): recorded, alerted, paused
            if self.arm:
                self.st["handled"][key] = {"at": store.iso(self.now), "result": "name-error",
                                           "error": f"{type(e).__name__}: {e}"[:300]}
                self.alert_once(f"name:{key}", f"dispatcher did NOT continue {sid[:8]}: no tmux name",
                                f"{type(e).__name__}: {e}"[:500])
            self.skip(label, f"no tmux name: {type(e).__name__}: {e}"[:300])
            return "failed", f"no tmux name: {type(e).__name__}: {e}"[:300]
        ok, problems, plan = ka.preflight(sid, tmux)
        if not ok and problems and problems[0].startswith(ka.RC_LIVE):
            # a live `claude rc` thread: message it, never take it over (D-288, rc_server_mode.md §4.1)
            return self.continue_rc(r, key, detail, tmux)
        if not ok and problems and problems[0].startswith(ka.RC_HELD):
            # its rc child has exited: only a message from the app re-serves it. Skip, retry next pass,
            # log once per stall; the state says so (rc_held[key]["state"] "app-only")
            self.skip(label, "skipped, " + problems[0] + "; continue it from the app")
            self.note_rc(key, "app-only", f"not continuing {sid[:8]}: {problems[0]}; continue it from the app")
            return "refused", f"the owner holds the session ({problems[0]}); continue it from the app"
        if not ok:
            self.skip(label, "preflight refused: " + "; ".join(problems))
            if self.arm:
                self.st["handled"][key] = {"at": store.iso(self.now), "result": "preflight-failed",
                                           "problems": problems}
                self.alert_once(f"preflight:{key}", f"dispatcher did NOT continue {sid[:8]}: preflight failed",
                                "; ".join(problems))
            return "failed", "preflight refused: " + "; ".join(problems)
        reason_txt = "dispatcher, " + detail
        af = is_afclaude_cwd(cwd)
        model = None                                  # AFClaude-repo sessions: LAUNCH or their project's (D-260, ka.fire)
        if af:
            prog = os.path.join(cwd, "PROGRESS.md")
            msg = ka.session_message("continue", reason=reason_txt, repo=cwd, hooked=ka.rules_hooked(cwd),  # D-225
                                     progress=prog if os.path.exists(ka.host.local_path(prog)) else ka.PROGRESS_FILE)
        else:                                         # the user's own session: neutral, on its own model
            msg = ka.session_message("continue_foreign", manager=False, reason=reason_txt, context="")
            model = session_model(sid)
        name = r.get("title") or tmux                 # the Remote Control display name: the owner's title
        entry = {"sid": sid, "plan": plan, "cwd": cwd, "reason": detail, "model": model or ka.LAUNCH["model"] or "default",
                 "tmux": tmux}
        if not self.arm:
            self.report["continue"].append(entry)
            log(f"WOULD CONTINUE (dry-run) {sid[:8]} plan={plan} cwd={cwd} tmux={tmux} name={name!r} "
                f"model={entry['model']}: "
                f"{msg[:160]!r}...")
            return "dry-run", tmux
        try:
            rc, out, err = ka.fire(sid, cwd, msg, plan, name=name, model=model,
                                   category=ka.remote_control.CONTINUE,   # D-269
                                   driver="auto", prompt="continue" if af else "continue_foreign",
                                   actor=identity.DISPATCHER)
        except Exception as e:   # noqa: BLE001 - an error (D-234/D-235): recorded, alerted, paused
            self.st["handled"][key] = {"at": store.iso(self.now), "plan": plan, "result": "launch-error",
                                       "error": f"{type(e).__name__}: {e}"[:300]}
            self.alert_once(f"launch:{key}", f"dispatcher continue of {sid[:8]} failed: {type(e).__name__}",
                            f"plan={plan}: {e}"[:500])
            return "failed", f"launch error: {type(e).__name__}: {e}"[:300]
        entry.update(rc=rc, stdout=out.strip(), stderr=err.strip()[-500:])
        self.report["continue"].append(entry)
        log(f"CONTINUED {sid[:8]} plan={plan} rc={rc} stdout={out.strip()!r} stderr={err.strip()[-300:]!r}")
        self.st["handled"][key] = {"at": store.iso(self.now), "plan": plan, "rc": rc,
                                   "result": "launched" if rc == 0 else "launcher-failed"}
        self.st["starts"][self.day] = self.st["starts"].get(self.day, 0) + 1   # a count, no cap (D-206)
        if rc != 0:
            self.alert_once(f"launch:{key}", f"dispatcher continue of {sid[:8]} failed (rc={rc})",
                            f"plan={plan} stdout={out.strip()[:300]} stderr={err.strip()[:500]}")
            return "failed", f"the launcher failed (rc={rc}): {err.strip()[-300:]}"
        tracked = self.st["sessions"].get(sid, {})
        self.track(sid, tmux, kind=tracked.get("kind", "continue"), task_id=tracked.get("task_id"), cwd=cwd, stall=key,
                   title=r.get("title"), refused=None,
                   own_tmux=plan != "send-keys" or tracked.get("own_tmux", False))
        return "started", tmux

    def note_rc(self, key, state, line):
        """An rc stall left for now: rc_held[key] = {"at", "state"} (armed), logged once per stall and state."""
        prev = self.st.setdefault("rc_held", {}).get(key)
        if not isinstance(prev, dict) or prev.get("state") != state:
            log(line)
            if self.arm:
                self.st["rc_held"][key] = {"at": store.iso(self.now), "state": state}

    def continue_rc(self, r, key, detail, tmux):
        """The approved continue of a stall held by a live `claude rc` thread child (D-288, D-206):
        the neutral continue text into the thread's inbox (rc_continue.send: registry name read now,
        Haiku SendMessage over the host bridge, verified in the thread's transcript). Busy: skipped,
        retried next pass. Any failure: recorded, alerted, paused (D-234/D-235); one try per stall.
        -> continue_stalled's (outcome, detail); "delivered" names the rc thread (no tmux session of
        ours exists: nothing to track or clean up)."""
        sid = r["session_id"]
        label = f"stalled {sid[:8]}"
        msg = ka.session_message("continue_foreign", manager=False, reason="dispatcher, " + detail, context="")
        entry = {"sid": sid, "plan": "rc-send", "reason": detail}
        if not self.arm:
            self.report["continue"].append(entry)
            log(f"WOULD MESSAGE the rc thread (dry-run) {sid[:8]}: {msg[:160]!r}...")
            return "dry-run", tmux

        def sending(name):
            # recorded and saved BEFORE the sender starts: a pass killed from here on never sends again
            # (the stall is handled; the mark is an error the next pass alerts on, Pass.run)
            # The typed_messages row first (usage split S2: rc_continue.send has no fire): a failed record
            # raises out of send() before anything is sent, into the error handler below (D-235).
            ka.record_typed(sid, msg, "auto", ka.remote_control.CONTINUE, "continue_foreign", identity.DISPATCHER)
            self.st["handled"][key] = {"at": store.iso(self.now), "plan": "rc-send", "result": "rc-sending",
                                       "thread": name}
            save_state(self.st)
        try:
            res = rc_continue.send(sid, msg, before_send=sending)
        except rc_continue.Busy as e:
            self.skip(label, f"skipped, {e} (the owner is using it)")
            self.note_rc(key, "busy", f"not continuing {sid[:8]}: {e}")
            return "refused", f"the owner holds the session ({e})"
        except Exception as e:   # noqa: BLE001 - RcError or a host-call failure: an error (D-234/D-235)
            err = f"{type(e).__name__}: {e}"[:500]
            if isinstance(e, rc_continue.LoginExpired):
                # D-685: the sender never ran, so nothing was sent: the stall stays open for the pass after the sign-in
                # (reported as that one cause; a state that could not be stored pauses there, D-320)
                self.st["handled"].pop(key, None)
                save_state(self.st)
                fail_stop(claude_auth.SUBJECT, err)
                self.skip(label, claude_auth.WAITS)
                return claude_auth.WAITS, ""
            self.st["handled"][key] = {"at": store.iso(self.now), "plan": "rc-send", "result": "rc-send-error",
                                       "error": err}
            self.alert_once(f"rc-send:{key}", f"dispatcher did NOT continue the rc thread {sid[:8]}", err)
            self.skip(label, "rc thread continue failed: " + err)
            return "failed", "rc thread continue failed: " + err
        entry.update(thread=res["name"], pid=res["pid"], seconds=res["seconds"])
        self.report["continue"].append(entry)
        log(f"CONTINUED the rc thread {sid[:8]} ({res['name']}, pid {res['pid']}): message answered "
            f"after {res['seconds']} s; sender: {res['result']!r}")
        self.st["handled"][key] = {"at": store.iso(self.now), "plan": "rc-send", "result": "rc-delivered",
                                   "thread": res["name"]}
        self.st["starts"][self.day] = self.st["starts"].get(self.day, 0) + 1   # a count, no cap (D-206)
        return "delivered", res["name"]

    # -- 2. verification of earlier continues, 3. cleanup
    def verify(self):
        for sid, s in self.st["sessions"].items():
            if s.get("status") != "running" or s.get("verified") is not None or not s.get("sent_at"):
                continue
            sent = store.parse_iso(s["sent_at"])
            if reply_after(sid, sent):
                s["verified"] = True
                self.report["verify"].append(f"{sid[:8]} verified")
                log(f"VERIFIED {sid[:8]}: real assistant reply after {s['sent_at']}")
            elif self.arm and s.get("stall") and ka.login_refusal(ka.transcript_path(sid), sent):
                self.reopen(sid, s, sent)
            elif self.now - sent > timedelta(minutes=float(self.cfg["verify_minutes"])):
                s["verified"] = False
                self.report["verify"].append(f"{sid[:8]} NOT verified")
                alert_once(self.st, f"verify:{sid}:{s['sent_at']}",
                           f"dispatcher session {sid[:8]} did not reply within {self.cfg['verify_minutes']} min",
                           f"kind={s.get('kind')} task={s.get('task_id')} tmux={s['tmux']}")

    def reopen(self, sid, s, sent):
        """D-685: the continue of a stall was refused for an expired login: the stall is open again, and the pass after the
        sign-in continues it (refused_again); refused although the sign-in works: reported, and it stays handled."""
        path = ka.transcript_path(sid)
        own = (store.get_driven_session(self.conn, sid) or {}).get("config_dir") or workroot.DEFAULT_DIR
        s["verified"] = False
        if ka.session_login_expired("the continue of a stalled session", ka.login_refusal(path, sent), sid, path,
                                    place=claude_auth.DEFAULT if own == workroot.DEFAULT_DIR else claude_auth.OWN):
            self.st["handled"].pop(s["stall"], None)
            s["refused"] = s["sent_at"]
            log(f"stalled {sid[:8]}: its continue was refused, {claude_auth.WAITS}")

    def refused_again(self, excluded):
        """[(row, stall key)] of the stalls reopen() left open, while nobody has gone on with the session since."""
        out = []
        for sid, s in self.st["sessions"].items():
            if not s.get("refused") or sid in excluded or s["stall"] in self.st["handled"]:
                continue
            if ka.login_refusal(ka.transcript_path(sid), store.parse_iso(s["refused"])):
                out.append(({"session_id": sid, "title": s.get("title")}, s["stall"]))
            else:
                s["refused"] = None         # its owner goes on with it, or it was continued by hand
        return out

    def cleanup(self, excluded):
        """By the names stored with the tracked sessions (3b S2: no name pattern): never a
        task-manager's tmux session or one of the excluded sessions (their stored names)."""
        rows = store.driven_sessions(self.conn)
        never = {r["tmux"] for r in rows if r["tmux"] and (r["kind"] == "task-manager"
                                                           or r["session_id"] in excluded)}
        stored = {r["session_id"]: r for r in rows}
        for sid, s in self.st["sessions"].items():
            if s.get("status") != "running":
                continue
            name = s.get("tmux") or ""
            row = stored.get(sid)
            if not name or (row is not None and row["tmux"] != name):
                continue                 # no name, or the session's row names another one: not ours to touch
            try:
                self.cleanup_one(sid, s, name, never, excluded)
            except Exception as e:   # noqa: BLE001 - an error (D-234/D-235); the other sessions go on
                alert_once(self.st, f"cleanup:{sid}:{s.get('sent_at')}",
                           f"dispatcher clean-up of {name} failed: {type(e).__name__}", str(e)[:500])

    def cleanup_one(self, sid, s, name, never, excluded):
        """cleanup() for one tracked session; a host call that fails raises."""
        if not ka.tmux_has(name):
            s["status"] = "ended"
            s["ended_at"] = store.iso(self.now)
            self.end_row(sid, name)
            t = store.get_task(self.conn, s["task_id"]) if s.get("task_id") else None
            log(f"session {sid[:8]} ({name}) is gone" + (f"; task #{t['id']} is {t['status']}" if t else ""))
            if t and t["status"] == "in_progress":
                alert_once(self.st, f"ended:{sid}:{s.get('sent_at')}",
                           f"task #{t['id']} session {sid[:8]} ended while the task is still in_progress",
                           "Reopen or finish the task by hand (tasks.py reopen/done).")
            return
        if name in never or sid in excluded:
            return
        path = ka.transcript_path(sid)
        last = ka.last_turn_message(path) if path else None   # transcript-only notices start no turn
        if not last or ka.stall_info(last):
            return                       # no transcript yet, or stalled: waits for a continue
        m = last.get("message") or {}
        if not (last.get("type") == "assistant" and m.get("stop_reason") == "end_turn"):
            return                       # mid-turn (tool use) or waiting on a user entry
        idle = self.now - ka.parse_ts(last.get("timestamp"))
        t = store.get_task(self.conn, s["task_id"]) if s.get("task_id") else None
        if t and t["status"] in FINISHED_TASK and idle >= timedelta(minutes=float(self.cfg["finished_grace_minutes"])):
            why = f"task #{t['id']} is {t['status']}, idle {idle.total_seconds() / 60:.0f} min"
        elif idle >= timedelta(hours=float(self.cfg["idle_cleanup_hours"])):
            why = f"idle {idle.total_seconds() / 3600:.1f} h after an end_turn"
        else:
            return
        if self.paused is not None:      # automation paused (D-234/D-235): nothing is released or killed
            self.skip(f"cleanup {name}", f"automation paused ({self.paused})")
            return
        if not s.get("own_tmux"):
            # we only typed into a tmux session someone else started: stop counting it, never kill it
            log(f"released {name} ({why}): not started by the dispatcher, left running")
            if self.arm:
                s["status"] = "released"
                s["released_at"] = store.iso(self.now)
            return
        rows = [a for a in ka.agent_entries(sid) if ka.pid_alive(a.get("pid"))]
        if any(a.get("state") == "working" or a.get("status") == "busy" for a in rows):
            self.skip(f"cleanup {name}", "process reports busy")
            return
        self.report["cleanup"].append({"sid": sid, "tmux": name, "why": why})
        if not self.arm:
            log(f"WOULD KILL (dry-run) tmux {name}: {why}")
            return
        rc, err = kill_tmux(name)        # raises unless the session is gone
        log(f"CLEANUP killed tmux {name} ({why})"
            + (f" rc={rc} {err[:200]!r} but verified gone" if rc != 0 else ""))
        s["status"] = "cleaned"
        s["cleaned_at"] = store.iso(self.now)
        s["cleaned_why"] = why
        self.end_row(sid, name)

    def end_row(self, sid, name):
        """The session's tmux session `name` is gone: its stall / review / request row ends (the
        name is free again; 3b S2). Armed only; a task-manager's row stays."""
        row = store.get_driven_session(self.conn, sid)
        if not self.arm or row is None or row["tmux"] != name or row["ended_at"] is not None \
                or row["kind"] not in ("stall", "review", "request"):
            return
        import actions
        actions.perform(self.conn, "driven.set", {"session_id": sid, "ended_at": store.now_iso()},
                        actor=identity.DISPATCHER, via="runner")

    def check_rc_sending(self):
        """An rc continue left at "rc-sending": its pass was killed (or the state lost) between the
        mark and the outcome, so it is unknown whether the message went out. Never sent again (the
        stall is handled); an error the owner sees (D-235), once per stall."""
        if not self.arm:
            return
        for key, h in self.st["handled"].items():
            if isinstance(h, dict) and h.get("result") == "rc-sending":
                self.alert_once(f"rc-sending:{key}", "an rc continue was interrupted: delivery unknown",
                                f"the dispatcher's message to the rc thread {h.get('thread')!r} (stall {key}) was "
                                f"started at {h.get('at')} and its pass ended without an outcome; it is NOT sent "
                                "again. Check the thread's transcript, then continue it by hand if needed.")

    def run(self):
        # the install-wide pause only: the stalled sessions it continues are no AFClaude project's
        # (a task-manager's or a task's are never continued, afclaude_run), so no project pause applies
        self.check_rc_sending()          # may pause: before the pause is read
        p = failstop.paused()
        self.paused = (p.get("reason") or "no reason given") if p["paused"] else None
        excluded = excluded_sessions(self.cfg, self.conn)
        self.verify()
        self.cleanup(excluded)
        again = self.refused_again(excluded)
        for r, key in again + self.stalled_candidates(excluded):
            if self.paused is not None:  # D-234/D-235: no continue until the owner cleared the pause
                self.skip(f"stalled {r['session_id'][:8]}", f"automation paused ({self.paused})")
                continue
            if claude_auth.is_expired(ka.USAGE_STATE_FILE):      # D-685: also once one of them found it expired
                self.skip(f"stalled {r['session_id'][:8]}", claude_auth.WAITS)
                continue
            if self.continue_stalled(r, key, (r, key) in again)[0] == "failed":
                p = failstop.paused()    # the failure paused automation: no further continue in this pass
                self.paused = (p.get("reason") or "no reason given") if p["paused"] else None
        # no task-session starts and no in-window starts of task-managers here (D-205): runs
        # begin only at the session-window / last-stretch slot starts (keepalive.py)
        return self.report


# continue_now waits this long for a running pass, then: error. Above a pass's worst case (the runner
# kills it after runner_timeout_dispatcher, default 25 min; its rc send + verify alone take up to
# SEND_TIMEOUT + VERIFY_SECONDS = 5 min): a wait that ends first would be a false alert (test_dispatcher).
# 5 min above the runner's timeout, so a pass killed at its limit has released the lock by then
CONTINUE_LOCK_WAIT = timedelta(minutes=30)


def continue_now(conn, sid, now, request_id):
    """A run-now continue_now request (phase 3b S5, docs/phase3b_plan.md §2): the stalled session
    `sid` continued through the pass's own continue path (Pass.continue_stalled: the D-206 preflight,
    the session's limit), now, with no decision row needed and while automation is paused (D-282).
    Refused: not stalled now, an AFClaude run (a task-manager or a task session: D-204, `run-now work`
    is the way for a task-manager), excluded, or this stall continued already. Under the pass's lock
    (one writer of its state); held longer than CONTINUE_LOCK_WAIT: an error (D-234).
    -> (outcome, detail) as continue_stalled's ("started": detail = the tmux name; "delivered": the
    rc thread's name)."""
    cfg = load_config()
    os.makedirs(DATA_DIR, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        deadline = time.monotonic() + CONTINUE_LOCK_WAIT.total_seconds()
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise failstop.Failed("the dispatcher's lock is held too long",
                                          f"continue_now request #{request_id}: still held after {CONTINUE_LOCK_WAIT}")
                time.sleep(2)
        stalled.scan(conn)            # the stall as it is now (the pass scans first, too)
        st = load_state()
        row = next((r for r in store.stalled_decisions(conn) if r["session_id"] == sid), None)
        if row is None:
            return "refused", f"session {sid[:8]} is not stalled at a limit now"
        p = Pass(conn, cfg, st, now, True, quiet=True)   # its request alerts and pauses once (D-282)
        managed = managed_projects(conn)
        run = p.afclaude_run(sid, managed)
        if run:                       # D-204; the owner reads the refusal in the request list (D-263)
            log(f"run-now request #{request_id}: continue_now {sid[:8]}: refused ({run})")
            return "refused", (f"this is the task-manager of {managed[sid]['name']}: it isn't continued after a limit, "
                               "ask for a run-now of the project instead" if sid in managed else
                               "this session works an AFClaude task: it isn't continued after a limit")
        excluded = excluded_sessions(cfg, conn)
        if sid in excluded:
            log(f"run-now request #{request_id}: continue_now {sid[:8]}: refused (excluded: {excluded[sid]})")
            return "refused", refused_excluded(conn, sid)
        key = row.get("stall_uuid") or row.get("stalled_since")
        h = st["handled"].get(key)
        if h:
            log(f"run-now request #{request_id}: continue_now {sid[:8]}: refused (already handled at {h.get('at')}: "
                f"{h.get('result')})")
            return "refused", refused_handled(h)
        ka.TAKE_OVER_IDLE = bool(cfg["take_over_idle"])
        outcome = p.continue_stalled(row, key)
        if outcome[0] in ("started", "delivered") and isinstance(st["handled"].get(key), dict):
            st["handled"][key]["request"] = request_id
        log(f"run-now request #{request_id}: continue_now {sid[:8]}: {outcome[0]} ({outcome[1]})")
        save_state(st)
        return outcome
    finally:
        lock.close()


def prune_state(st, now, days=7):
    cut = store.iso(now - timedelta(days=days))
    st["sessions"] = {k: v for k, v in st["sessions"].items()
                      if v.get("status") == "running"
                      or (v.get("cleaned_at") or v.get("ended_at") or v.get("released_at") or "9") > cut}
    st["handled"] = {k: v for k, v in st["handled"].items() if (v.get("at") or "9") > cut}
    st["rc_held"] = {k: v for k, v in st["rc_held"].items()     # {"at", "state"}; a bare time before rc-continue
                     if ((v.get("at") or "") if isinstance(v, dict) else v) > cut}
    st["starts"] = dict(sorted(st["starts"].items())[-14:])
    st.pop("launch_failures", None)       # task starts are gone (D-205)


def run_pass(conn, cfg, st, now, arm, usage_getter=None):
    """One dispatcher pass; returns the report. Armed: the caller saves `st`."""
    ka.TAKE_OVER_IDLE = bool(cfg["take_over_idle"])
    p = Pass(conn, cfg, st, now, arm, usage_getter)
    rep = p.run()
    if arm:
        prune_state(st, now)
    return rep


def summary(rep, arm):
    verb = "" if arm else "would "
    return ", ".join([f"{verb}continue {len(rep['continue'])}", f"{verb}clean up {len(rep['cleanup'])}",
                      f"{len(rep['skip'])} skipped"])


def db_paused(arm):
    """A broken AFClaude database pauses the pass (no continues, no clean-ups, no scan; design
    §7.8, D-171). Armed: store.db_gate (the owner is alerted once per episode; the first pass
    that finds it healthy again says that automation resumes); a dry run only checks. Logged
    on every paused pass (the state is in the DB, D-161, so there is no "already logged" marker
    while it is broken); the recovery is logged when this pass's check closes the runners'
    paused episode (the fallback file). -> True = skip this pass."""
    paused_since = store.runner_pause_open() if arm else None   # the fallback file: works without the DB
    problem = store.db_gate("dispatcher") if arm else store.health()
    if problem is None and arm and getattr(load_state(), "unavailable", False):
        problem = store.DBUnavailable("the dispatcher state could not be read from the database", "error")
    if problem is not None:
        tail = f"; {problem.escalation}" if arm and problem.escalation else ""
        log(f"pass skipped (paused): database problem ({problem.kind}: {problem}){tail}")
    elif paused_since:
        log("database healthy again: passes resume")
    return problem is not None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arm", action="store_true", help="act (default: dry-run, changes nothing)")
    ap.add_argument("--once", action="store_true", help="one pass (always the case; for cron symmetry)")
    ap.add_argument("--config", help=f"JSON config (default {CONFIG_FILE})")
    ap.add_argument("--no-scan", action="store_true", help="armed: skip the stalled.py scan first")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    os.makedirs(DATA_DIR, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another dispatcher.py pass holds the lock; exiting")
        return 0
    ka.log = log            # keepalive's own log lines (usage refresh, alerts) go to dispatcher.log too
    afclaude_config.LOG = log   # settings problems (and the one-time import) too
    try:
        cfg = load_config(args.config)
    except failstop.Failed as e:
        fail_stop(e.why, e.detail)
        return 1
    now = datetime.now(UTC)
    if db_paused(args.arm):
        return 0
    conn = store.connect()
    try:
        if args.arm and not args.no_scan:
            stalled.scan(conn)
        st = load_state()
        try:
            rep = run_pass(conn, cfg, st, now, args.arm)
        except failstop.Failed as e:      # the pass stops (D-234/D-235); what it did so far is kept
            fail_stop(e.why, e.detail)
            if args.arm:
                save_state(st)
            return 1
        seen = set(st.get("last_skips") or []) if args.arm else set()
        for line in rep["skip"]:
            if line not in seen:        # armed (cron): each skip reason is logged when it first shows up
                log("  skip " + line)
        st["last_skips"] = rep["skip"]
        log(f"pass ({'ARMED' if args.arm else 'DRY-RUN'}): " + summary(rep, args.arm))
        if args.arm:
            save_state(st)
        if args.json:
            print(json.dumps(rep, indent=1, default=str))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc()
        written = False
        try:
            written = log(f"CRASH: {type(e).__name__}: {e}\n{tb.rstrip()}")
        finally:
            if not (written and is_log_file(sys.stderr)):   # cron: stderr is the log file too
                sys.stderr.write(tb)
            fail_stop(f"dispatcher.py crashed: {type(e).__name__}", f"{e}\n{traceback.format_exc()[-1500:]}")
        sys.exit(1)
