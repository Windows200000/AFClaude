#!/usr/bin/env python3
"""status_snapshot.py: the status snapshot the runner writes (phase 3a S9(b), design
dashboard_design/04_architecture.md: the web container reads the usage numbers and the next run from
the DB, it imports no model code and never reads ~/.claude.json).

The runner's `status_snapshot` job runs this once a minute (runner.JOBS, `every=MIN`: at most once a
minute, and also while automation is paused), as a child process, so the model code (pacing,
keepalive) never runs inside the runner's loop. One run builds the sections and replaces their
`status_snapshot` rows in one transaction (actions.snapshot_put: a runner write, no audit row).

Sections (docs/phase3a_plan.md "As built (S9b, part)"; the payloads are the quickview's blocks, so
phase 6c R1 can build status.json from the same values):
  usage      the usage cache (session / weekly %, resets) and the budget decision
  next_run   when the next autonomous run takes place (D-166, D-200, D-201: "holding until")
  threshold  the reserve threshold, the session/weekly ratio and the prediction error
  runner     the automation pause, the runs going now, the loop heartbeat
  eta        every open stage's ETA (stage_eta)
  fill       fill times, the planned fill-up, the expected start
  context    the task-manager chat's size and prompt cache
  contexts   per project with a task-manager chat: context, clearing point, cost of a fresh start
  review     the next usage review
  limits     the session/weekly figures of the latest usage sample
  split      AFClaude's and the owner's part of the week
  usual      the hours the owner usually uses Claude
  runtime    each driven session: alive and state
  host       disk space, database size, versions
  login      while the Claude login is expired, the words with the commands to copy (D-676)
  holds      until when each held message of the dashboard's box waits
eta, usual and host are built less often (store.SNAPSHOT_CADENCE). The web side reads them through
dashboard/snapshot_models.py.

The same run also stores each running driven session's claude.ai link on its row (store_links).

A section that cannot be built is an error row (state 'error' and why), never an old value passed
off as current; the rows carry computed_at, so the readers can show their age. A DB error is the
job's failure: the write path alerts and pauses (D-234/D-235).
"""
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import actions
import store

BUILDER = 1                         # the payload format's version (status_snapshot.builder)
SECTIONS = ("usage", "next_run", "threshold", "runner", "eta", "fill", "context", "contexts", "review", "limits", "split",
            "usual", "runtime", "host", "history",
            "login", "holds")
ACTOR = "runner:status_snapshot"
SELF_JOB = "status_snapshot"        # runner.JOBS name: its own running row is not "a run going"


def _usage(qv, u, now, decision):
    if not u:
        return {"error": "no usage cache in ~/.claude.json"}
    out = {"fetched_at_berlin": qv.bstr(u["fetched_at"]),
           "age_minutes": round((now - u["fetched_at"]).total_seconds() / 60, 1)}
    for k in ("session", "weekly"):
        if u.get(k):
            out[k] = {"percent": u[k]["percent"], "resets_at": qv.iso(u[k]["resets_at"]),
                      "resets_at_berlin": qv.bstr(u[k]["resets_at"])}
    out["budget"] = {k: decision.get(k) for k in ("mode", "go", "reason", "headroom", "text", "postpone",
                                                  "last_mile_auto_h")}
    return {"payload": out}


def _wrap(block):
    """The quickview's blocks report a failure as {"error": text}: that is an error row."""
    if isinstance(block, dict) and "error" in block and len(block) == 1:
        return {"error": str(block["error"])}
    return {"payload": block}


def _runner(qv, conn, now):
    beat = (store.get_runner_job(conn, actions.RUNNER_ROW) or {}).get("heartbeat_at")
    running = [{"job": r["job"], "key": r["key"], "started_at": r["started_at"]}
               for r in store.running_runs(conn) if r["job"] != SELF_JOB]
    return {"payload": {"automation": qv.automation_block(), "running": running, "heartbeat_at": beat}}


def _eta(qv, conn, u, now):
    """Every open stage's ETA (stage_eta.gather, the quickview's numbers); titles and projects are the DB's."""
    import stage_eta
    res = stage_eta.gather(conn, u, now, runs_path=qv.RUNS_FILE)
    keys = ("id", "sessions", "source", "cum_sessions", "done_at", "eta_days", "eta", "this_week")
    return {"payload": dict(qv.eta_summary(res), stages=[{k: st[k] for k in keys} for st in res["stages"]])}


def _fill(qv, now, next_run):
    """How runs fill the session, the planned fill-up, and the next start if the owner goes on as usual."""
    if "error" in next_run:
        raise RuntimeError(f"no next run: {next_run['error']}")
    fill = qv.fill_block()
    if "error" in fill:
        return {"error": str(fill["error"])}
    return {"payload": {"fill": fill, "fillup": qv.fillup_block(now),
                        "expected_start": next_run["payload"].get("expected")}}


def _usual_fresh(conn, ka, family, m):
    """The usual cost of a fresh start from the sessions before the newest one of `family` (a task-manager's
    cleared chain, oldest first), with its colour limits (compact_timing.usual_fresh)."""
    import compact_timing as ct
    return ct.usual_fresh((ka.transcript_path(s, conn) for s in reversed(family[:-1])), m)


def _context(qv, conn, ka, now):
    """The task-manager chat's size and prompt cache (D-237); live None while there is no task-manager."""
    session, error = qv.self_session()
    if not session:
        p = store.get_project(conn, qv.STAGES_PROJECT)
        if error and p is not None and p.get("manager_session"):    # there is a chat: not the same as none (D-235)
            return {"error": str(error)}
        return {"payload": {"live": None}}
    block = qv.context_block(now)
    if "error" in block:
        return {"error": str(block["error"])}
    if block.get("live") is not None:
        import compact_timing as ct
        block["live"].update(_usual_fresh(conn, ka, store.session_family(conn, session), ct.load()))
    return {"payload": block}


def _project_context(conn, ka, manager, now, m, seen, fixed):
    """One project's context size, its own clearing point and what a fresh start of it costs (D-603, D-608).
    Only what was measured in its own sessions: what compact_timing would take from the model instead (no
    request since the last clear, no clear yet) is left out."""
    import compact_timing as ct
    family = store.session_family(conn, manager)
    path = ka.transcript_path(family[-1], conn)
    if not path:
        raise RuntimeError("no transcript of the task-manager session")
    scan = ct.scan_cached(path)
    state = ct.context_state(scan, m, now, fixed, seen=seen)
    out = _usual_fresh(conn, ka, family, m)
    if ct.start_request(scan) is not None:
        out.update(context=state["context"], threshold=state["threshold"], amber_tokens=state["amber_tokens"])
        if out["context"] <= 0 or out["threshold"] <= 0:
            raise ValueError(f"a context of {out['context']} tokens with a clearing point of {out['threshold']}")
    if not state["fresh_estimated"]:
        if not 0 < state["fresh_cost"] <= 100:
            raise ValueError(f"a fresh start of {state['fresh_cost']}% of a session")
        out["fresh_cost"] = round(state["fresh_cost"], 2)
    return out


def _contexts(conn, ka, now):
    """_project_context of every project that has a task-manager chat; one that fails keeps its own error and
    the others stay (D-235)."""
    import compact_timing as ct
    m, seen = ct.load(), ct.context_sizes(conn)
    fixed = ka._compaction_settings()["compaction_threshold_tokens"]
    projects = []
    for t in store.task_managers(conn):
        if not t["session"]:
            continue
        try:
            entry = _project_context(conn, ka, t["session"], now, m, seen, fixed)
        except Exception as e:    # noqa: BLE001 - shown on that project's page
            entry = {"error": f"{type(e).__name__}: {e}"[:300]}
        projects.append(dict(entry, project_id=t["project_id"]))
    return {"payload": {"projects": projects}}


def _split(limits):
    """AFClaude's and the owner's part of the week, from the limits block (the quickview's numbers).
    Its "own" is AFClaude's sessions and its "user" the owner: named so here."""
    if limits is None:
        return {"payload": {"split": None}}
    return {"payload": {"split": {
        "status": limits.get("share_status"), "method": limits.get("share_method"),
        "afclaude_pct_week": limits.get("own_pct_week"), "owner_pct_week": limits.get("user_pct_week"),
        "as_of": limits.get("as_of")}}}


USUAL_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
USUAL_WEEKS = 8             # the weeks looked at
USUAL_MIN_DAYS = 28         # less history: not known yet
USUAL_SHARE = 0.5           # an hour is usual when the owner was active in it on this share of that weekday's dates


def usual_hours(rows, fires, zone, active):
    """When the owner usually uses Claude, by weekday and hour in `zone` (D-035: nothing else counts).
    rows: usage samples, oldest first; active(row, previous row, fires): the owner used Claude in it. An hour
    of a weekday is usual if active on at least USUAL_SHARE of the dates of that weekday that have samples.
    -> {mon: [[from minute, to minute], ...], ...}."""
    seen, used = {d: set() for d in range(7)}, {}
    prev = None
    for row in rows:
        at = store.parse_iso(row["at"]).astimezone(zone)
        seen[at.weekday()].add(at.date())
        if active(row, prev, fires):
            used.setdefault((at.weekday(), at.hour), set()).add(at.date())
        prev = row
    out = {}
    for d, name in enumerate(USUAL_DAYS):
        spans = []
        for h in range(24):
            if seen[d] and len(used.get((d, h), ())) >= USUAL_SHARE * len(seen[d]):
                if spans and spans[-1][1] == h * 60:
                    spans[-1][1] = (h + 1) * 60
                else:
                    spans.append([h * 60, (h + 1) * 60])
        out[name] = spans
    return out


def _usual(now):
    import schedule
    import telemetry
    import usage_model
    since = now - timedelta(weeks=USUAL_WEEKS)
    rows = []
    for line in telemetry.lines(usage_model.SAMPLES_FILE, since=since):
        r = json.loads(line) if line.strip() else None
        at = store.parse_iso(r.get("at")) if isinstance(r, dict) else None
        if at is not None and since <= at <= now:
            rows.append(r)
    rows.sort(key=lambda r: store.parse_iso(r["at"]))
    zone = schedule.load().tz
    days = (now - store.parse_iso(rows[0]["at"])).days if rows else 0
    usual = None
    if days >= USUAL_MIN_DAYS:
        usual = usual_hours(rows, usage_model.fire_times(), ZoneInfo(zone), usage_model.user_signal)
    return {"payload": {"usual": usual, "zone": zone, "days": days}}


def _runtime(conn):
    """Each live driven session: whether its tmux session runs, and what it does: saving (a compaction of it is
    running), working (a turn is running), waiting; done when tmux is gone. Unknown (None) with the reason when
    the check fails (advisory, D-239)."""
    import keepalive as ka
    comps = (ka.load_state().get("compactions") or {}).values()
    saving = {c.get(k) for c in comps if isinstance(c, dict) and c.get("status") == "running"
              for k in ("session", "new_session")}
    out = []
    for r in store.driven_sessions(conn, include_ended=False):
        if r["kind"] not in actions.DRIVEN_KINDS:
            continue
        sid = r["session_id"]
        one = {"session_id": sid, "kind": r["kind"], "project_id": r["project_id"], "tmux": r["tmux"],
               "alive": None, "state": None, "error": None}
        try:
            if not r["tmux"]:
                raise LookupError("no stored tmux name (driven_sessions)")
            one["alive"] = ka.tmux_has(r["tmux"])
            if not one["alive"]:
                one["state"] = "done"
            elif sid in saving:
                one["state"] = "saving"
            else:
                one["state"] = "waiting" if ka.session_idle(ka.transcript_path(sid, conn)) else "working"
        except Exception as e:    # noqa: BLE001 - this session's state is unknown and says why (D-239)
            one["error"] = f"{type(e).__name__}: {e}"[:300]
        out.append(one)
    return {"payload": {"sessions": out}}


_CLAUDE_VERSION = re.compile(r"Claude Code ([0-9]+(?:\.[0-9]+)+)")


def _disks():
    """Free and total bytes: AFClaude's data here, the host's Claude directory and repo (the kit's df; on the
    host itself the same figures read directly)."""
    import host
    import keepalive as ka
    import runner_state

    def local(place, path):
        u = shutil.disk_usage(path)
        return {"place": place, "free_bytes": u.free, "total_bytes": u.total}

    out = [local("data", runner_state.data_dir())]
    if not host.in_container():
        return out + [local("claude", os.path.dirname(ka.PROJECTS_DIR)),
                      local("projects", os.path.dirname(os.path.abspath(__file__)))]
    r = host.run_on_host(["df"], timeout=60)
    if r.returncode != 0:
        raise OSError(f"df on the host failed (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:200]}")
    doc = json.loads(r.stdout)
    return out + [{"place": place, "free_bytes": doc[k]["free_bytes"], "total_bytes": doc[k]["total_bytes"]}
                  for place, k in (("claude", "claude_dir"), ("projects", "repo"))]


def _host(conn):
    """Disk space, the database's size and the versions. The Claude version is the last host check's (no call)."""
    main = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    size = sum(os.path.getsize(p) for p in (main, main + "-wal") if os.path.exists(p))
    claude = next((m.group(1) for row in store.host_check_rows(conn) if row["name"] == "claude_version"
                   for m in [_CLAUDE_VERSION.search(str(row.get("detail") or ""))] if m), None)
    return {"payload": {"disks": _disks(), "database_bytes": size, "app_version": actions._code_version(),
                        "claude_version": claude}}


def _history(conn, now):
    """The moments the WAL archives can restore (rollback.ranges, the restoring code's own windows)."""
    import rollback
    main = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    got = rollback.ranges(os.path.dirname(os.path.abspath(main)), now)

    def iso(at):
        return None if at is None else at.strftime("%Y-%m-%dT%H:%M:%SZ")

    return {"payload": {"oldest": iso(got["oldest"]), "newest": iso(got["newest"]), "unreadable": got["unreadable"],
                        "gaps": [{"start": iso(a), "end": iso(b)} for a, b in got["gaps"]]}}


def _login(qv):
    """The signed-out card's words (owner_text.login_text), which depend on the host's own folders."""
    import claude_auth
    import owner_text
    if not claude_auth.state(qv.ka.USAGE_STATE_FILE).get("expired"):
        return {"payload": {"text": None}}
    commands = claude_auth.login_commands(qv.ka.USAGE_STATE_FILE)
    return {"payload": {"text": owner_text.login_text(commands) + "\n\n" + owner_text.LOGIN_CARD_END}}


def _holds(conn, now):
    """inbox.hold_until of every held message: it needs the schedule, sprints and the keep-alive's plan."""
    import inbox
    held = []
    for m in store.list_inbox(conn, "pending", limit=200):
        until = inbox.hold_until(m, None, now) if m["hold"] else None
        if until is not None:
            held.append({"id": m["id"], "until": until.strftime("%Y-%m-%dT%H:%M:%SZ")})
    return {"payload": {"held": held}}


def _due(rows, name, now):
    """A section with its own longer cadence (store.SNAPSHOT_CADENCE) is rebuilt when that has passed, or after
    a failure."""
    every, row = store.SNAPSHOT_CADENCE.get(name), rows.get(name)
    if every is None or row is None or row["state"] != "ok" or row["builder"] != BUILDER:
        return True
    at = store.parse_iso(row["computed_at"])
    return at is None or (now - at).total_seconds() >= every - 30     # -30: the job's own jitter


def build(conn, now):
    """-> {section: {"payload": dict} | {"error": text}} (actions.snapshot_put's `sections`), the sections due
    now. One
    section's failure (any exception in building it) is that section's error row; the others stay."""
    import export_quickview as qv        # the blocks, the pause and the Berlin formatting (host and container)
    import keepalive as ka
    out = {}
    rows = store.snapshot_rows(conn)

    def section(name, fn):
        if not _due(rows, name, now):
            return None
        try:
            out[name] = fn()
        except Exception as e:    # noqa: BLE001 - recorded as the section's error row, shown on the dashboard
            out[name] = {"error": f"{type(e).__name__}: {e}"}
        return out[name]

    u = ka.read_usage_cache()
    decision = {}
    if u:
        decision = ka.budget_eval(u, now, display=True)       # a display path never pauses (D-234/D-235)
    section("usage", lambda: _usage(qv, u, now, decision))
    d = decision if decision else None
    next_run = section("next_run", lambda: _wrap(qv.next_run_block(u, now, d)))
    section("threshold", lambda: _wrap(qv.threshold_block(now, d)))
    section("runner", lambda: _runner(qv, conn, now))
    section("eta", lambda: _eta(qv, conn, u, now))
    section("fill", lambda: _fill(qv, now, next_run))
    section("context", lambda: _context(qv, conn, ka, now))
    section("contexts", lambda: _contexts(conn, ka, now))
    section("review", lambda: _wrap(qv.next_review_block()))
    limits = section("limits", lambda: {"payload": {"limits": qv.limits_block()}})
    section("split", lambda: {"error": limits["error"]} if "error" in limits else _split(limits["payload"]["limits"]))
    section("usual", lambda: _usual(now))
    section("runtime", lambda: _runtime(conn))
    section("host", lambda: _host(conn))
    section("history", lambda: _history(conn, now))
    section("login", lambda: _login(qv))
    section("holds", lambda: _holds(conn, now))
    for name, sec in list(out.items()):      # the cap: an oversized payload is an error row too
        if "payload" in sec:
            n = len(json.dumps(sec["payload"], ensure_ascii=False, default=str).encode("utf-8"))
            if n > actions.SNAPSHOT_MAX:
                out[name] = {"error": f"payload of {n} bytes is over the {actions.SNAPSHOT_MAX} byte cap"}
    return out


def store_links(conn):
    """The claude.ai link of each running driven session, from the running-session registry into its row
    (actions.driven_link; docs/rc_server_mode.md 4.4): only a link that is new is written. A session without a
    Remote Control id is normal; an id of another shape is logged and not stored."""
    live = [r for r in store.driven_sessions(conn, include_ended=False) if r["kind"] in actions.DRIVEN_KINDS]
    if not live:
        return
    import keepalive as ka

    for r in live:
        sid = r["session_id"]
        bridge = ka.registry_bridge_id(sid)
        if bridge is None:
            continue
        if not actions.BRIDGE_ID_RE.match(bridge):
            print(f"status snapshot: the Remote Control id of {sid[:8]} has an unknown shape, no link stored",
                  file=sys.stderr)
        elif r["rc_url"] != actions.CLAUDE_LINK + bridge:
            actions.perform(conn, "driven.link", {"session_id": sid, "bridge_id": bridge}, actor=ACTOR, via="runner")


def run(conn=None, now=None, builder=build):
    """Build and write the snapshot once. -> a one-line note. A failing write raises (DB error)."""
    own = conn is None
    conn = store.connect() if own else conn
    try:
        now = now or datetime.now(timezone.utc)
        sections = builder(conn, now)
        actions.snapshot_put(conn, sections, builder=BUILDER, actor=ACTOR, via="runner",
                             computed_at=store.iso_ms(now))
        store_links(conn)                   # after the snapshot: a failure here leaves that written
    finally:
        if own:
            conn.close()
    bad = sorted(k for k, v in sections.items() if "error" in v)
    for k in bad:
        print(f"status snapshot: section {k} failed: {sections[k]['error']}", file=sys.stderr)
    return f"status snapshot: {len(sections)} section(s)" + (f", error in {', '.join(bad)}" if bad else "")


def main(argv=None):
    print(run())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
