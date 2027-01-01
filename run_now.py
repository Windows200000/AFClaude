#!/usr/bin/env python3
"""run_now.py: the run-now requests (phase 3b S5, docs/phase3b_plan.md §2 "Run-now", §5 S5).

A request is an action_requests row (request.add: `tasks.py run-now work|continue|review`, MCP
afclaude_request; owner-only until phase 5a's roles, D-184/D-190), which then wakes the runner.
The runner runs each open one as the keyed run `request <id>` (runner.JOBS "request": wake-driven,
its 60-s sleep as the backstop; on_interrupt "fail": a restart during a request fails it, D-257)
in its child runner_jobs.py, which calls run(key) here. The handler decides it and records the
outcome through request.start / request.finish (actor runner:request, audited: what the
requester sees, D-154/D-256):
  work_on_now   the project's task-manager continued now with the continue prompt (+ the held inbox
                messages and notes, like a start): no window, budget, session stop or D-274 timing
                (D-153); the preflight, the session lock and the owner check still apply
                (keepalive._start_session), and its limit (D-204: refused). A run already going, or an
                open sprint of the project (also one that waits for its start message or the extra
                reset: it does the starting, D-403): refused. A project without a task-manager yet: its
                first start (keepalive._first_start -> create_task_manager, D-281), as at a start.
  continue_now  one stalled session through the dispatcher's continue path (dispatcher.continue_now:
                the D-206 preflight, its reset), no decision row needed.
  review_now    a one-off full usage review without the quota gate (usage_review.review_now).
  proposal_review  phase 5a A5 (D-194): the runner's own request (request.wake, from the inbox job) to wake a
                task-manager for an agent's proposal: as work_on_now (the rules of a waking owner message,
                D-186: no window or budget gate, the preflight applies), its start's message bringing the
                waiting proposal notices (inbox.held_insert); refused while automation is paused (install-wide
                or the project's: the wake is automation, and a failed one pauses, so no wake loop follows) and
                while a sprint keeps every other start back (D-405/D-422: the notice waits, inbox_worker.proposal_wake).
  sprint_start / sprint_stop  sprint mode (docs/sprint_plan.md §3.1; D-403, D-405): open or close the project's sprint
                row (actions sprint.start / sprint.end), the outcome "recorded". Nothing is typed here: the runner's
                sprint job (keepalive.plan_sprint_act) sends the start message once the task-manager is idle, then keeps
                it warm. A start is refused while a sprint is open, automation is paused (install-wide or the project's:
                unlike a run-now, a sprint is long-running automation, D-405), the project has no task-manager session,
                the week is at its target already (a week goal's reserve lowers it, D-683), or sprint mode is off (actions.SPRINT_READY). It reads the usage
                live and stores the week's normal reset in the row (the end rules, S3, need it).
An expired Claude login is neither (D-685): the handler answers WAITS, nothing is recorded on the request, and the runner runs
it again once the sign-in works (runner._plan_requests).
Refused (it can't run now) is not a failure. What a request says to its requester is in plain words, without ids or
internals (D-263: the owner reads it on the dashboard); the technical side goes to the log. A failure alerts AND pauses automation (D-282, for now:
a pre-release step makes it alert-only, design §13): the handler's own paths report it (fail_stop),
and one that did not is reported here. A crash records the request failed, then raises (the runner
reports it). Run-now runs while automation is paused (D-282), install-wide or the project's.
A started run-now is an ordinary run: its fire record in the keepalive state (`handled`, key
`request:<id>`) is what run end (D-224), fill-up (D-212) and compaction (D-238) read; it is not
counted against the night's start cap (MAX_FIRES_PER_WINDOW) and touches no start's dedup key.
"""
import contextlib
import json
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import failstop  # noqa: E402
import keepalive as ka  # noqa: E402
import schedule  # noqa: E402
import sprint  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
JOB = "request"                 # runner.JOBS / runner_jobs: the job's name; its run key is the request id
ACTOR = "runner:request"
VIA = "runner"
WAITS = claude_auth.WAITS       # an outcome, and run()'s note then: the Claude login has expired, the request stays open


class _Args:
    """keepalive's start arguments for a run-now: armed (the runner's starts are)."""
    arm = True
    now = False


def state_key(request_id):
    """The request's record key in the keepalive state's `handled` (a run's fire record)."""
    return f"request:{request_id}"


def _target(conn, req):
    """The request's project -> (its task-manager registry row, None), or (None, the refusal)."""
    pid = int(req["target"])
    tm = next((t for t in store.task_managers(conn) if int(t["project_id"]) == pid), None)
    if tm is not None:
        return tm, None
    p = store.get_project(conn, pid)
    ka.log(f"request #{req['id']}: project #{pid} is not in the task-manager registry")
    return None, (f"{p['name']} has no task-manager, so nothing can be started for it" if p
                  else "this project does not exist any more")


def _sprint_going(row, name):
    """Why the project `name` is not started beside its open sprint `row`, in plain words."""
    if row["status"] == "waiting_extra_reset":
        return f"the sprint of {name} waits for your extra reset: it goes on by itself once you used it"
    if failstop.paused(project=int(row["project_id"])).get("paused"):
        return f"a sprint of {name} is open but paused: it goes on by itself once automation is resumed"
    if not ka._sprint_parts(row["id"]).get("started"):
        return f"a sprint of {name} is just starting: its first message goes out as soon as the session is free"
    return f"a sprint of {name} is going, it keeps the work going by itself"


SPRINT_WAITS = "a sprint is going: an agent's proposal waits until it is over"


def work_on_now(conn, req, now, why=None, rule="D-153", proposal_wake=False):
    """-> (outcome, detail, session id). See the module doc. why / rule: what the start says it is
    (proposal_review's own words); proposal_wake: the start
    yields to a sprint opened while it waits for the session's lock."""
    pid = int(req["target"])
    tm, no = _target(conn, req)
    if tm is None:
        return "refused", no, None
    sp = store.open_sprint(conn) if actions.SPRINT_READY else None
    if sp is not None and int(sp["project_id"]) == pid:
        ka.log(f"request #{req['id']}: sprint #{sp['id']} is {sp['status']}")
        return "refused", _sprint_going(sp, tm["name"]), tm["session"]
    key = state_key(req["id"])
    why = why or f"run-now request #{req['id']}"
    reason = f"{why} by {req['actor']} ({rule}: no window, budget or timing gate)"
    stall = {"uuid": key, "timestamp": now, "run_now": True, "prompt": "continue",
             "budget": "run-now: no budget gate (D-153)",
             "project": {"project_id": pid, "name": tm["name"], "why": why},
             # right before it is typed: a start refused before that leaves an ended sprint its end message
             "sending": lambda msg: ka.drop_ended_sprint(ka.current_session(tm["session"])),
             "proposal_wake": proposal_wake}
    st = ka.load_state()
    if getattr(st, "unavailable", False):
        raise RuntimeError("the keepalive state could not be read from the database")
    if key in st["handled"]:
        raise RuntimeError(f"{key} is in the keepalive state already: decided before, not started twice")
    night = schedule.night(now)
    sid = tm["session"]
    if sid is None:          # D-281: the project's first start creates its task-manager
        started = ka._first_start(dict(tm, why=why), stall, reason, st, _Args(), key, night)
    else:
        since = ka.run_active(sid, now, st)
        if since:
            return "refused", f"{tm['name']} is running already, since {ka.berlin(since)}", sid
        action, detail, s = ka.stall_status(sid, now)
        if action == "WAIT_RESET":
            ka.log(f"request #{req['id']}: {sid[:8]}: {detail} (D-204)")
            return "refused", f"{tm['name']} is at its usage limit until {ka.berlin(s['reset'])}", sid
        if action == "NO_TRANSCRIPT":
            raise RuntimeError(f"the task-manager {sid[:8]} of {tm['name']} has no transcript")
        started = ka._start_session(sid, None, stall, reason, st, _Args(), key, night)
    if started == ka.LOGIN_WAITS:
        return WAITS, "", sid
    h = st["handled"].get(key) or {}
    res = h.get("result")
    sid = h.get("session") if h.get("session") not in (None, "-") else sid
    if res == "continued-in-place":
        return "started", ka.tmux_name(sid), sid
    if res == ka.SPRINT_SKIP:      # only a proposal wake: a sprint opened while it waited for the lock
        return "refused", SPRINT_WAITS, sid
    if res == "preflight-failed" and h.get("held"):
        ka.log(f"request #{req['id']}: the owner holds the session {sid[:8]} ({(h.get('problems') or ['?'])[0]})")
        return "refused", f"the session of {tm['name']} is open or in use somewhere: close it there, or go on in it", sid
    if res == "no-reply-within-timeout":
        ka.log(f"request #{req['id']}: {sid[:8]}: {res}")
        return "failed", f"{tm['name']} was started but didn't answer within {ka.VERIFY_TIMEOUT.total_seconds() / 60:g} minutes", sid
    detail = h.get("error") or "; ".join(h.get("problems") or [])
    return "failed", f"{res or 'not decided'}: {detail}".rstrip(": "), sid


def continue_now(conn, req, now):
    import dispatcher
    sid = req["target"]
    outcome, detail = dispatcher.continue_now(conn, sid, now, req["id"])
    return outcome, detail, sid


def review_now(conn, req, now):
    import usage_review
    ok, sid, tmux = usage_review.review_now(now, req["id"])
    return ("started", tmux, sid) if ok else ("failed", "the usage review could not be started", sid)


def proposal_review(conn, req, now):
    """Phase 5a A5: wake the project's task-manager for an agent's proposal (see the module doc)."""
    p = failstop.paused(project=int(req["target"]))
    if p.get("paused"):
        ka.log(f"request #{req['id']}: automation is paused ({p.get('reason') or 'no reason given'}): no wake (D-332)")
        return "refused", "automation is paused: an agent's proposal waits until it is resumed", None
    tm, _ = _target(conn, req)
    held = ka.sprint_hold(now, tm and tm["session"])
    if held is not None:
        ka.log(f"request #{req['id']}: {held[0]}")
        return "refused", SPRINT_WAITS, None
    return work_on_now(conn, req, now, why=f"proposal review request #{req['id']} (an agent's proposal)",
                       rule="D-194/D-186", proposal_wake=True)


def sprint_start(conn, req, now):
    """Sprint mode: open the project's sprint row (see the module doc). -> ("recorded", note, session id)."""
    pid = int(req["target"])
    tm, no = _target(conn, req)
    if tm is None:
        return "refused", no, None
    if not actions.SPRINT_READY:            # request.add refuses it too: a row from before
        return "refused", "sprint mode can't be started yet", tm["session"]
    cur = store.open_sprint(conn)
    if cur is not None:
        other = store.get_project(conn, int(cur["project_id"]))
        ka.log(f"request #{req['id']}: sprint #{cur['id']} is {cur['status']}")
        return "refused", (f"a sprint of {other['name'] if other else 'another project'} is "
                           + ("waiting for your extra reset" if cur["status"] == "waiting_extra_reset" else "going")
                           + ": only one sprint at a time"), tm["session"]
    p = failstop.paused(project=pid)
    if p.get("paused"):
        ka.log(f"request #{req['id']}: automation is paused ({p.get('reason') or 'no reason given'})")
        return "refused", "automation is paused: resume it first, then start the sprint", tm["session"]
    if not tm["session"]:
        return "refused", f"{tm['name']} has never been started: start the project first, then its sprint", None
    usage = ka.fresh_usage(now, force=True)
    if usage is None and ka.usage_waits_login():
        return WAITS, "", tm["session"]
    if usage is None:                       # reported (alert + pause) by fresh_usage
        return "failed", "the usage could not be read, so the sprint was not started", tm["session"]
    r = sprint.reading_from_usage(usage, now)
    if r.week_pct is None or r.week_reset is None or r.week_reset <= now:
        ka.log(f"request #{req['id']}: the usage reading has no weekly % or no reset time ahead: {r}")
        return "refused", "the usage doesn't show how full the week is or when it resets, and a sprint needs both", tm["session"]
    aim = ka.week_aim(r.week_reset, now)
    if r.week_pct >= aim.top:
        kept = f", because {aim.held:g}% stays free for you until the weekly reset" if aim.held else ""     # D-683
        return "refused", (f"the week is already at {r.week_pct:g}% (the target is {aim.top:g}%{kept}): there is nothing "
                           "to fill"), tm["session"]
    params = json.loads(req["params"]) if req.get("params") else {}
    row = actions.perform(conn, "sprint.start", {"project": pid, "mode": params.get("mode"),
                                                 "stop_pct": params.get("stop_pct"), "session_id": tm["session"],
                                                 "weekly_reset_at": ka._round_reset(r.week_reset).isoformat()},
                          actor=ACTOR, via=VIA)
    full = f"{aim.top:g}% full ({aim.held:g}% stays free for you)" if aim.held else "full"
    until = f"until the week is {full}" + (", then once more after your extra reset" if row["mode"] == "extra_reset" else "")
    return "recorded", f"sprint opened, {until}", tm["session"]


def sprint_stop(conn, req, now):
    """Sprint mode: end the project's open sprint (the owner's stop). -> ("recorded", note, session id)."""
    pid = int(req["target"])
    cur = store.open_sprint(conn)
    if cur is None or int(cur["project_id"]) != pid:
        p = store.get_project(conn, pid)
        return "refused", f"{p['name'] if p else 'this project'} has no sprint to stop", None
    params = json.loads(req["params"]) if req.get("params") else {}
    why = "owner stop" + (f": {params['reason']}" if params.get("reason") else "")
    actions.perform(conn, "sprint.end", {"sprint_id": cur["id"], "reason": why}, actor=ACTOR, via=VIA)
    return "recorded", f"sprint ended ({why})", cur["session_id"]


HANDLERS = {"work_on_now": work_on_now, "continue_now": continue_now, "review_now": review_now,
            "proposal_review": proposal_review, "sprint_start": sprint_start, "sprint_stop": sprint_stop}


@contextlib.contextmanager
def _counting_reports():
    """Counts failstop.fail calls made inside (a handler path that reported its failure itself; an expired login is
    none, D-685)."""
    seen = []
    orig = failstop.fail

    def spy(*a, **kw):
        out = orig(*a, **kw)
        if not (isinstance(out, dict) and out.get("waits_login")):
            seen.append(a[1] if len(a) > 1 else kw.get("subject"))
        return out
    failstop.fail = spy
    try:
        yield seen
    finally:
        failstop.fail = orig


def _run_id(conn, key):
    """The runner's run of this request (the running `request <key>` row), or None."""
    rows = [r for r in store.key_runs(conn, JOB, key) if r["status"] == "running"]
    return max(int(r["id"]) for r in rows) if rows else None


def describe(req):
    return f"run-now request #{req['id']} ({req['kind']}{' ' + str(req['target']) if req['target'] else ''})"


def run(key, now=None):
    """Decide the open request `key` (its id) and record the outcome. -> the result note. A crash
    is recorded as failed and raised (the runner reports it: alert + pause, D-282)."""
    conn = store.connect()
    try:
        req = store.retrying(lambda: store.get_request(conn, int(key)), conn)
        if req is None:
            raise RuntimeError(f"request #{key} does not exist")
        if req["status"] != "open":
            raise RuntimeError(f"request #{key} is {req['status']}, not open: not decided twice")
        run_id = _run_id(conn, str(key))
        what = describe(req)
        ka.log(f"{what} by {req['actor']}: deciding it (run {run_id})")
        with _counting_reports() as reported:
            try:
                outcome, detail, sid = ((WAITS, "", None) if req["kind"] != "sprint_stop" and ka.login_waits(what) else
                                        HANDLERS[req["kind"]](conn, req, now or datetime.now(UTC)))
            except Exception as e:
                actions.perform(conn, "request.finish", {"request_id": req["id"], "status": "failed",
                                                         "reason": f"{type(e).__name__}: {e}", "run_id": run_id},
                                actor=ACTOR, via=VIA)
                raise
        if outcome == WAITS and not reported:
            ka.log(f"{what}: {WAITS}, it stays open")
            return WAITS
        if outcome == WAITS:            # something else failed beside the login: that is no wait
            outcome, detail = "failed", str(reported[0])
        if outcome in ("started", "delivered", "recorded"):
            # "delivered": a message into a live rc thread, no tmux session started (D-288): a note;
            # "recorded": a sprint row written, nothing started (S1): its note
            who = ({"tmux": detail} if outcome == "started" else {"note": detail} if outcome == "recorded"
                   else {"note": f"message delivered to rc thread {detail}"})
            actions.perform(conn, "request.start", {"request_id": req["id"], **who, "run_id": run_id,
                                                    "session_id": sid}, actor=ACTOR, via=VIA)
        else:
            actions.perform(conn, "request.finish", {"request_id": req["id"], "status": outcome,
                                                     "reason": detail or outcome, "run_id": run_id},
                            actor=ACTOR, via=VIA)
        note = f"{what}: {outcome} ({detail})"
        ka.log(note)
        if outcome == "failed" and not reported:      # D-282: every failed run-now alerts and pauses
            failstop.fail("run_now", f"{what} failed", detail or "", log=ka.log, alert=lambda s, b="": ka.alert(s, b))
        return note
    finally:
        conn.close()
