#!/usr/bin/env python3
"""Weekly budget model "pacing" (stdlib only): a forecast-driven night gate, the original linear
rule as its fallback. The default of keepalive.budget_eval() (the usage_model setting: "pacing").

Goal: use the weekly limit with autonomous night work in FULL session windows, but only while the
week is predicted to end at or below the reserve threshold; then fill the last stretch right
before the reset to 100% (owner decision 04.10.2026).

Night gate (every decision; each session window of the night is re-checked, a run uses its session
window to the end):
    w             = the weekly % now
    run_cost      = the weekly % of the session window AFClaude would use: ratio x (100 - session %)
                    of the live session window, else ratio x 100 = full_session_cost (a fresh one)
    predicted_end = w + run_cost + forecast(now, weekly reset)
                    forecast = the user's other use + the owner's design chats from the
                    cleaned measure, pro rata (D-325, forecast_gate; below)
    RUN iff predicted_end <= threshold: budget for this run (headroom) = run_cost (one number:
    reason, --decide, the continue message, the quickview; ~ 1 session window). Otherwise no run
    (no partial runs); the next session window / night re-checks.
    threshold     = the reserve_threshold setting: "auto" (default) = one session window
                    left = 100 - full_session_cost from the measured ratio (dynamic_threshold), or a %
                    override in 50..99.
    The model has NO margin: the threshold is the only spare.
    No forecast (< MIN_FORECAST_HOURS of closed-week user data): the straight line: RUN iff
    w + run_cost <= threshold x the elapsed fraction of the week at tonight's window end.

Forecast (the predictor): (1 - budget_weight) x the rate forecast + budget_weight x the weekly
budget left. The rate forecast: the user's typical weekly-% rise per hour of the week (Berlin
weekday x hour) from the last 4 closed weekly cycles, each hour shrunk toward the mean rate
(shrink_hours pseudo-hours). The weekly budget: the user's typical weekly total (a closed cycle's
final weekly %, with a one-off reset the sum of its segments (cycle_totals), minus AFClaude's own
rise in it: its runs and the design chats; only cycles the
samples cover >= BUDGET_MIN_COVERAGE of) minus the user's use so far in the open cycle,
spread over the rest of it in the shape of the rate forecast. User-only: AFClaude's runs (the
recorded run rows, else a fire until the next prompt in an AFClaude session or the run going
idle) are left out. PREDICTOR_DEFAULTS, overridden by the user model's "predictor" object. Needs
>= MIN_FORECAST_HOURS (72) of covered hours, else the straight line above is used.

Abnormal periods (D-693: the setting usage_abnormal_periods, e.g. a usage promotion; read by
stage_eta.abnormal_periods, as the stage ETAs): for a time after one, the forecast learns from the last 4
closed weeks that overlap none (older ones fill in), and says so. While one is running, the time until its
end is forecast from all weeks as ever, the time after it from the normal weeks (Profile.until / .after).
In a week a period lies in, the part after it uses the rate forecast alone: the use so far is no measure
for the weekly budget. Without a normal week: after the period no forecast (the straight line), during it
the running measure for both parts; the source text says which.

Design chats (D-266, D-264): the owner's own chats with the task-manager outside runs count as
AFClaude usage, tracked as their own category. Usage outside runs is split per sample interval
by the weighted tokens of AFClaude's own sessions vs the other sessions (usage_sampler's
own_w_tokens / other_w_tokens, as stage_eta.py --split): the own part is design chats, the rest
(and a rise without local tokens: another device) is the user's other use. forecast_user() is
the other use only (the rates and the weekly budget above are fitted on it). Design chats already
used count as AFClaude's usage in the week's %, like a run (D-308). D-325: the night gate and the
last stretch add a forecast of the owner's future design chats again (forecast_gate =
forecast_user + forecast_design), so nights leave room for them: forecast_design() is their
steady weekly amount, the trailing mean per covered hour of the fitted closed weeks (D-264) of
the CLEANED measure (owner_design: without the night hours and, for run rows from before D-310,
the hours right after a run's recorded end, where AFClaude's own work was booked as chats;
review:2026-10-29 F2), spread evenly over the time left. stage_eta.py uses the same function
for the ETA's capacity (D-264/D-266).

Accuracy, computed in code: forecast_backtest() back-calculates the predictor's error from the
usage data (at every past night session-window start, the forecast fitted on the samples up to
it vs the user's real use until the reset); ratio_stats() gives the session/weekly ratio's
dispersion per session window (limit_ratio.py); threshold_info() puts both, the full-session cost
+- its uncertainty, the dynamic default and the active threshold together for the UI. Window-start
decisions are also logged (data/forecast_log.jsonl) and forecast_errors() scores them.

Last stretch: the final min(ceil(sessions_left), 2) x 5 h before the reset, sessions_left =
(100 - w) / (100 x ratio): budget T - w with T = the week target (D-368: last_stretch_target_pct,
default 99; it really aims for T and doesn't stop early), session cap 100% (last_mile_hours "auto";
a number overrides it, 0 = off). A week at or above T: HOLD until the weekly reset.

The week full by a set date (D-681, D-682; docs/full_by_date_design.md): while a goal is stored, a
week_goal.Aim (aim, top, reserve) stands in for "the weekly reset, up to the week target" above: before
the goal the forecast, the straight line and the last stretch run to the goal instead of the reset,
after it to the reset again; in both the threshold is lowered by the reserve and no run passes `top`
(= 100 - the reserve, at most the week target). Without a goal the Aim is the reset and nothing
changes. The reset stays the reset for the counter, the fit, the backtest and the stale checks.

Yield: only activity in NON-AFClaude sessions and a weekly-% rise without local turns (another
device) count as the user; the user's input to AFClaude sessions does not. A HOLD for the user
POSTPONES: recheck at last activity + idle_min (60). Unknown sampler data = active, recheck in
15 min. Not in the last stretch (D-259: it runs regardless of the owner's activity) unless
last_mile_yield is set; keepalive still never types into a session the owner is typing in or
holds (handle_fire's owner check). Fail-safes: unknown usage or
a stale reset time -> HOLD (recheck 15 min); exhausted -> HOLD.

ratio = weekly % per session % = limit_ratio.preferred_ratio() (the per-session-window estimate,
else the 15-min median), else 0.2 (conservative), and the reason says which.
"""
import json
import math
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import afclaude_config
import chat_run
import limit_ratio
import schedule
import runner_state
import store
import telemetry
import usage_stale
import week_goal

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = store.import_dir()     # AFCLAUDE_DATA, no default (D-180): importing this module needs it
SAMPLES_FILE = os.path.join(DATA_DIR, "samples.jsonl")
FORECAST_LOG = os.path.join(DATA_DIR, "forecast_log.jsonl")
FIRE_FILES = [  # (path, group, time field): AFClaude's own fires (start of an autonomous run)
    (os.path.join(DATA_DIR, "keepalive", "keepalive_state.json"), "handled", "at"),   # the DB (no repo-dir side file)
    (os.path.join(DATA_DIR, "dispatcher_state.json"), "sessions", "sent_at"),
    (os.path.join(DATA_DIR, "usage_review_state.json"), "runs", "at"),
]

WEEK = timedelta(days=7)
SESSION_H = afclaude_config.SESSION_LENGTH.total_seconds() / 3600
LAST_MILE_MAX_SESSIONS = 2
# the code defaults of the pacing_* settings (actions.SETTINGS; test_pacing checks they agree)
DEFAULTS = {"idle_min": 60.0, "min_gap": 1.0, "session_cap": 85.0, "last_mile_yield": False}
THRESHOLD_RANGE = (50.0, 99.0)
LAST_MILE_SESSION_CAP = 100.0
LAST_STRETCH_TARGET = 99.0       # the code default of last_stretch_target_pct (D-368; test_pacing checks it)
DEFAULT_RATIO = 0.2
RATIO_RANGE = (0.01, 1.0)
MIN_FORECAST_HOURS = 72.0        # covered hours of user data before the forecast is trusted
FIT_CYCLES = 4
# The cleaned design-chat measure (D-325, from the usage review of 29.10., review:2026-10-29 F2):
# the AFClaude sessions' share of the rise outside the runs leaks AFClaude's own work (a run row
# that ended before its workers did, a last-stretch night without a run row). The owner's chats
# are that share without the night hours (Berlin, [start, end) of DESIGN_NIGHT_HOURS) and without
# the DESIGN_AFTER_RUN after a run row's end when the row has no work_end (rows from before
# D-310; a row with one books its work tail to the run already).
# Known limitation: the night hours are fixed in Europe/Berlin (this owner's setup, the review's
# rule); a generic install should take them from the schedule's window_tz / night windows later.
DESIGN_NIGHT_HOURS = (23, 7)
DESIGN_AFTER_RUN = timedelta(hours=3)
RETRY = timedelta(minutes=15)
SAMPLE_MAX_AGE = timedelta(minutes=30)
ANCHOR_MAX_AGE = timedelta(minutes=30)
FIRE_SLACK = timedelta(minutes=2)
AUTO_MAX = timedelta(hours=10)
TAIL_BYTES = 512 * 1024              # activity: about the last 40 h
LONG_BYTES = 10 * 1024 * 1024        # ratio, forecast: about the last 4-5 weeks


# ------------------------------------------------------------------ params

def load_params():
    """-> (params, source text): the pacing settings pacing_idle_min, pacing_min_gap,
    pacing_session_cap, pacing_last_mile_yield (DB settings, else the code defaults; they were
    optional overrides in data/user_model.json until phase 2a imported them). Never raises."""
    try:
        return {**DEFAULTS, **afclaude_config.pacing_params()}, "settings"
    except Exception as e:   # noqa: BLE001 - the decision must not fail on its parameters
        return dict(DEFAULTS), f"defaults (settings unreadable: {type(e).__name__})"


# ------------------------------------------------------------------ samples

def _ts(s):
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=UTC)
    try:
        t = datetime.fromisoformat(str(s).replace(" ", "T").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _dict(x):
    return x if isinstance(x, dict) else {}


def _round_reset(t):
    """resets_at jitters by up to a second between fetches: round to the minute (+30 s, floor)."""
    t = _ts(t)
    return None if t is None else (t.astimezone(UTC) + timedelta(seconds=30)).replace(second=0, microsecond=0)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


_TAIL_CACHE = {}


def _file_sig(path, st):
    """Cache key for a file: mtime + size + its last bytes. mtime alone is too coarse (a
    same-size rewrite within a few ms keeps mtime_ns), which made tests read stale rows."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(st.st_size - 256, 0))
            tail = fh.read(256)
    except OSError:
        tail = b""
    return (st.st_mtime_ns, st.st_size, tail)


def tail_rows(path=None, max_bytes=TAIL_BYTES):
    """Rows of the end of the samples, oldest first: the DB for the live path (telemetry.py,
    D-161; cached while the table is unchanged), else the end of the side file (cached while the
    file is unchanged)."""
    path = path or SAMPLES_FILE
    sig = telemetry.signature(path)
    if sig is not None:
        hit = _TAIL_CACHE.get((path, max_bytes))
        if hit and hit[0] == sig:
            return hit[1]
        got = telemetry.db_lines(path, max_bytes=max_bytes)
        if got is not None:
            rows = _parse_rows(got)
            _TAIL_CACHE[(path, max_bytes)] = (sig, rows)
            return rows
    st = os.stat(path)
    key = _file_sig(path, st)
    hit = _TAIL_CACHE.get((path, max_bytes))
    if hit and hit[0] == key:
        return hit[1]
    with open(path, "rb") as fh:
        fh.seek(max(st.st_size - max_bytes, 0))
        chunk = fh.read()
    lines = chunk.split(b"\n")
    if st.st_size > max_bytes:
        lines = lines[1:]
    rows = _parse_rows(lines)
    _TAIL_CACHE[(path, max_bytes)] = (key, rows)
    return rows


def _parse_rows(lines):
    """JSON lines -> the rows with a sample time, sorted by it."""
    rows = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and _ts(r.get("at")):
            rows.append(r)
    rows.sort(key=lambda r: _ts(r["at"]))
    return rows


def _weekly(r):
    """The row's weekly meter; {} for a stale row (usage_stale: the /usage cache was not
    refreshed, the frozen % would fake a flat or jumping week)."""
    return _dict(usage_stale.row_usage(_dict(r)).get("weekly"))


def _count(d, key):
    """Non-negative count from a sampler field; anything malformed counts as activity (1)."""
    v = d.get(key) if isinstance(d, dict) else None
    if v is None:
        return 0
    if not _num(v):
        return 1
    return max(int(v), 0)


TURNS = ("assistant_turns", "subagent_turns")


def user_signal(row, prev):
    """True if this interval shows the user OUTSIDE AFClaude: activity in a non-AFClaude session
    (activity.other), or a weekly-% rise without local turns (another device / claude.ai; after
    a one-off reset the reading itself, limit_ratio.meter_rise). Prompts in AFClaude's own
    sessions (activity.own) do not count."""
    a = _dict(row.get("activity"))
    own, oth = _dict(a.get("own")), _dict(a.get("other"))
    if _count(oth, "human_prompts") or any(_count(oth, k) for k in TURNS):
        return True
    w, pw = _weekly(row).get("percent"), (_weekly(prev).get("percent") if prev else None)
    if not (_num(w) and _num(pw)) or any(_count(own, k) for k in TURNS):
        return False
    rr = _round_reset(_weekly(row).get("resets_at"))
    same = rr is not None and rr == _round_reset(_weekly(prev).get("resets_at"))
    return (limit_ratio.meter_rise(pw, w) if same else w - pw) > 0


def minutes_since_user(now, rows=None):
    """-> minutes since the last user activity, or None if unknown (no / stale / unreadable
    samples: the caller treats the user as active)."""
    try:
        rows = tail_rows() if rows is None else rows
        rows = [r for r in rows if isinstance(r, dict) and _ts(r.get("at"))]
        rows = [r for r in rows if _ts(r["at"]) <= now + timedelta(minutes=1)]
        if not rows or now - _ts(rows[-1]["at"]) > SAMPLE_MAX_AGE:
            return None
        for i in range(len(rows) - 1, -1, -1):
            try:
                hit = user_signal(rows[i], rows[i - 1] if i else None)
            except Exception:   # noqa: BLE001 - a malformed row counts as user activity
                hit = True
            if hit:
                return max((now - _ts(rows[i]["at"])).total_seconds() / 60, 0.0)
        return (now - _ts(rows[0]["at"])).total_seconds() / 60
    except Exception:   # noqa: BLE001
        return None


# ------------------------------------------------------------------ ratio, last stretch

def _ratio_snapshot(rows):
    """The latest limit_ratio snapshot (the sampler stores one in every row), else computed over
    the rows, else None."""
    if rows is None:
        try:
            rows = tail_rows(max_bytes=LONG_BYTES)
        except Exception:   # noqa: BLE001
            rows = []
    for r in reversed(rows):
        if isinstance(_dict(r).get("limit_ratio"), dict):
            return r["limit_ratio"]
    if rows:
        try:
            import limit_ratio
            return limit_ratio.compute(rows)
        except Exception:   # noqa: BLE001
            return None
    return None


def _ratio_pick(full):
    """-> (ratio, source text, kind "windows" | "15min_median" | "default")."""
    try:
        import limit_ratio
        pr = limit_ratio.preferred_ratio(full)
        v = pr.get("value")
        if pr.get("source") == "windows" and _num(v) and RATIO_RANGE[0] <= v <= RATIO_RANGE[1]:
            return float(v), f"per-session-window ratio, n={pr.get('n')} windows", "windows"
    except Exception:   # noqa: BLE001
        pass
    snap = _dict(_dict(full).get("ratio"))
    med = snap.get("median")
    if snap.get("status") == "ok" and _num(med) and RATIO_RANGE[0] <= med <= RATIO_RANGE[1]:
        return float(med), f"limit_ratio median, n={snap.get('n')}", "15min_median"
    why = (f"insufficient data, n={snap.get('n')}" if snap.get("status") == "insufficient_data"
           else "no limit_ratio data")
    return DEFAULT_RATIO, f"conservative default {DEFAULT_RATIO:g} (limit_ratio: {why})", "default"


def ratio_info(rows=None):
    """-> (weekly % per session %, source text): limit_ratio.preferred_ratio() (the
    per-session-window estimate, unbiased by the integer weekly %), else the 15-min median,
    else DEFAULT_RATIO (conservative: a shorter last stretch, a lower dynamic threshold)."""
    return _ratio_pick(_ratio_snapshot(rows))[:2]


def ratio_stats(rows=None):
    """The ratio the model uses and its dispersion across session windows (limit_ratio.py's
    per-window measurement, data/session_windows.jsonl): value, source, n, mean, stdev,
    weighted_stdev (the spread), intrinsic_stdev (the spread minus integer-rounding noise),
    se (standard error of the estimate), rounding_sd, p10 / p90. Fields are None when unknown."""
    full = _ratio_snapshot(rows)
    v, src, kind = _ratio_pick(full)
    rw = _dict(_dict(full).get("ratio_windows"))
    windows = kind == "windows"
    out = {"value": v, "source": src, "kind": kind,
           "n": rw.get("n") if windows else _dict(_dict(full).get("ratio")).get("n")}
    for k in ("mean", "median", "stdev", "weighted_stdev", "intrinsic_stdev", "se", "rounding_sd", "p10", "p90"):
        x = rw.get(k) if windows else None
        out[k] = float(x) if _num(x) else None
    return out


def full_session_cost(ratio):
    """Weekly % of one full session window (100 session %)."""
    return 100.0 * float(ratio)


def dynamic_threshold(ratio):
    """The default reserve threshold: one session window left = 100 - full_session_cost."""
    return min(max(100.0 - full_session_cost(ratio), THRESHOLD_RANGE[0]), THRESHOLD_RANGE[1])


def threshold_for(ratio, setting="auto"):
    """-> (threshold %, source text). setting "auto"/None = dynamic_threshold(ratio), else a %."""
    if setting in (None, "auto"):
        return dynamic_threshold(ratio), (f"dynamic: one session window left = 100 - "
                                          f"{full_session_cost(ratio):.1f}%")
    return float(setting), "override"


def sessions_left(weekly_pct, ratio, quota=100.0):
    """Full session windows of weekly quota left: (100 - w) / (100 x ratio). quota: 100 less a kept
    reserve (week_goal.Aim.quota, D-682)."""
    return max(quota - float(weekly_pct), 0.0) / (100.0 * ratio)


def last_mile_hours(weekly_pct, ratio, setting="auto", quota=100.0):
    """"auto": min(ceil(sessions_left), 2) x session length; a number overrides it (0 = off)."""
    if setting != "auto":
        return max(float(setting), 0.0)
    return min(math.ceil(sessions_left(weekly_pct, ratio, quota) - 1e-9), LAST_MILE_MAX_SESSIONS) * SESSION_H


def _elapsed(t, resets_at, aim):
    """The share of the way from the week's start to `aim` (the weekly reset, or a goal before it) at t, 0..1."""
    start = resets_at - WEEK
    return min(max((t - start) / (aim - start), 0.0), 1.0) if aim > start else 1.0


# ------------------------------------------------------------------ windows
# All window code is schedule.py (design §6): the session-window starts (D-202/D-203: the night
# gate is checked at the start of EACH session window inside a window, never in between), nights
# of different lengths or without a window (per-weekday window_days), DST nights (N x 5 h absolute).


def _b(t):
    if t is None:
        return "none (no window on any day)"
    return t.astimezone(BERLIN).strftime("%a %d.%m. %H:%M")


# ------------------------------------------------------------------ the predictor

def fire_times(files=None):
    out = []
    for path, group, field in (FIRE_FILES if files is None else files):
        try:
            st = runner_state.read_json(path)   # the DB for a live state path
        except (OSError, ValueError):
            continue
        g = st.get(group) if isinstance(st, dict) else None
        for h in (g.values() if isinstance(g, dict) else g if isinstance(g, list) else []):
            if isinstance(h, dict) and h.get(field) and not chat_run.no_fire(h):   # (a chat run's row still counts)
                t = _ts(h[field])
                if t:
                    out.append(t)
    return sorted(set(out))


def autonomous_spans(rows, fires):
    """[(start, end)]: from each fire to the next AFClaude-session prompt that is not the fire's
    own typed-in message (the user came back), or to the start of the first sample interval after
    the fire with no AFClaude turn at all (the run went idle, as keepalive.RUN_IDLE), at most
    AUTO_MAX. Everything outside these spans is user usage, including the owner's own chats with
    the task-manager session (D-018) and rises no local transcript explains. The fires' typed-in messages are
    counted by the first sample after them (samples are 15 min apart), so a sample's own prompts
    are reduced by the fires inside its interval first (usage_model.typed_by_fires); without
    that, every run ended at its first sample and its usage was fitted as the user's."""
    from usage_model import typed_by_fires
    spans = []
    for f in fires:
        end = f + AUTO_MAX
        prev_t = None
        for r in rows:
            t = _ts(r["at"])
            start, prev_t = _ts(r.get("since")) or prev_t or t - timedelta(minutes=15), t
            if t <= f + FIRE_SLACK:
                continue
            if t >= end:
                break
            act = r.get("activity")
            own = _dict(_dict(act).get("own"))
            if _count(own, "human_prompts") > typed_by_fires(own, fires, start, t):
                end = t
                break
            if start >= f and isinstance(act, dict) and "own" in act and not any(_count(own, k) for k in TURNS):
                end = start      # a whole sample interval without an AFClaude turn: the run is over
                break
        spans.append((f, end))
    return spans


def _how(t):
    lt = t.astimezone(BERLIN)
    return lt.weekday() * 24 + lt.hour


def run_rows():
    """AFClaude's recorded runs (run_metrics: the DB's usage.run rows, start..end). Read errors
    propagate (D-235): the decision then fails visibly instead of counting runs as the user."""
    import run_metrics
    return run_metrics.read_rows()


def fired_rows(runs):
    """The run rows without the runs the owner started in chat (by_owner, D-417): what the forecast
    is fitted on and scored against. Booked and shown, such a run is a run like any other
    (cycle_split); in the forecast it stays part of the owner's chats, so the nights go on leaving
    room for work ordered in chat (D-325; docs/chat_run_plan.md §4.1). A run AFClaude started goes on to the
    end of its own work here (its forecast_end and forecast_work_end, run_metrics.update), also where the booked
    row ends at the run the owner started meanwhile."""
    return [dict(r, end=r.get("forecast_end") or r.get("end"), work_end=r["forecast_work_end"]) if _dict(r).get("forecast_work_end") else r
            for r in runs or () if not _dict(r).get("by_owner")]


def run_spans(rows, fires, runs=None):
    """[(start, end)] of AFClaude's autonomous runs: the recorded runs (run_metrics rows, the
    split limit_ratio's week share uses), plus autonomous_spans() for the fires no run row covers.
    Without run rows the fire spans alone (the earlier definition). The fire spans alone end too
    early when a run's own start compaction or the test sessions it starts are counted as typed
    prompts, so the run's rise was fitted as the user's."""
    fallback = autonomous_spans(rows, fires)
    if not runs:
        return fallback
    import limit_ratio
    return limit_ratio.combine_spans(runs, fallback)


def _model_weight(model):
    """usage_sampler.model_weight (test_pacing checks they agree)."""
    m = (model or "").lower()
    return 3.0 if "opus" in m else 0.3 if "haiku" in m else 1.0


def own_other_tokens(row):
    """-> (own, other) weighted tokens of the row's sample interval: usage_sampler's own_w_tokens /
    other_w_tokens, or for rows from before those fields the same weighting
    (usage_sampler.weighted_tokens: model weight x (output + thinking)) of the row's activity."""
    own, oth = row.get("own_w_tokens"), row.get("other_w_tokens")
    if _num(own) and _num(oth):
        return float(own), float(oth)
    act = _dict(row.get("activity"))
    w = [sum(_model_weight(m) * ((_dict(tk).get("out") or 0) + (_dict(tk).get("think") or 0))
             for m, tk in _dict(_dict(act.get(who)).get("tokens")).items()) for who in ("own", "other")]
    return float(w[0]), float(w[1])


def _intervals(rows, fires, runs=None, spans=None):
    """-> [(t0, t1, weekly-% rise, auto, cycle, design, tail)] of consecutive samples in one weekly
    cycle (<= 1 h apart); auto = the interval overlaps an autonomous AFClaude run; design = the
    part of the rise outside a run that is the AFClaude sessions' (D-266): rise x own / (own +
    other) weighted tokens of the sample intervals in (t0, t1] (own_other_tokens; no local tokens:
    0, another device), 0 inside a run; tail = auto, but only a run's end..work_end tail covers it
    (limit_ratio.Spans.tails, D-310: the run's workers finishing, the owner chatting with the idle
    task-manager): its design share is the run's, the rest the owner's other use, as outside a run.
    Outside a run and its tails the design share is the owner's design chats. Across a one-off
    reset (the meter >= limit_ratio.RESET_DROP below the previous reading, same reset time) the
    meter restarted at 0: the rise is the reading after the drop. spans = the run spans if the
    caller has them (else run_spans())."""
    tok, acc = {}, [0.0, 0.0]
    for r in rows:                      # tokens of skipped (stale) rows go to the next kept one
        if not _ts(_dict(r).get("at")):
            continue
        o, x = own_other_tokens(r)
        acc[0], acc[1] = acc[0] + o, acc[1] + x
        if _num(_weekly(r).get("percent")):
            tok[id(r)], acc = tuple(acc), [0.0, 0.0]
    rows = [r for r in rows if _num(_weekly(r).get("percent")) and _ts(r.get("at"))]
    spans = run_spans(rows, fires, runs) if spans is None else spans
    tails = getattr(spans, "tails", ())
    out = []
    for p, c in zip(rows, rows[1:]):
        t0, t1 = _ts(p["at"]), _ts(c["at"])
        cyc = _round_reset(_weekly(c).get("resets_at"))
        if _round_reset(_weekly(p).get("resets_at")) != cyc or not timedelta(0) < t1 - t0 <= timedelta(hours=1):
            continue
        pw, cw = float(_weekly(p)["percent"]), float(_weekly(c)["percent"])
        dw = limit_ratio.meter_rise(pw, cw)
        hit = [(max(t0, a), min(t1, b)) for a, b in spans if a < t1 and t0 < b]
        auto = bool(hit)
        tail = auto and all(any(x <= a and b <= y for x, y in tails) for a, b in hit)
        own, oth = tok.get(id(c), (0.0, 0.0))
        design = 0.0 if auto and not tail or own + oth <= 0 else dw * own / (own + oth)
        out.append((t0, t1, dw, auto, cyc, design, tail))
    return out


def cycle_totals(rows):
    """-> {cycle: (total weekly %, the last reading's row)}: per weekly cycle, the sum of its
    segments' rises (§3.5 of docs/usage_split_plan.md): the last reading plus, for every one-off
    reset in it (a reading >= limit_ratio.RESET_DROP below the previous one), the reading before
    the drop. Without a one-off reset = the last reading, the cycle's final weekly %. Rows sorted
    by time; stale rows are skipped."""
    out, prev = {}, {}
    for r in rows:
        w = _weekly(r)
        c = _round_reset(w.get("resets_at"))
        if c is None or not _num(w.get("percent")) or not _ts(_dict(r).get("at")):
            continue
        wp = float(w["percent"])
        done = out.get(c, (0.0, None))[0] - (prev.get(c) or 0.0)   # the closed segments' sum
        if c in prev and limit_ratio.one_off_drop(prev[c], wp):
            done += prev[c]
        out[c], prev[c] = (done + wp, r), wp
    return out


def cycle_split(rows, spans, cycle):
    """pacing's three-way split of one weekly cycle's weekly % (D-266, D-221; _intervals, the
    numbers the forecast is fitted on): run = intervals overlapping an AFClaude run (one only a
    run's work tail covers: its design share, D-310), design = the owner's design chats outside
    runs, other = the rest (other sessions on this host, other
    devices: `other_unseen_pct` = the part in intervals with no local tokens). `total_pct` = the
    cycle's weekly % so far (cycle_totals, one-off resets summed); `uncovered_pct` = the part no
    interval covers (before the first reading, gaps > 1 h, a stale stretch). spans = the AFClaude
    run spans (limit_ratio.load_autonomous_spans); None = unknown: insufficient_data."""
    if cycle is None:
        return {"status": "insufficient_data", "method": "pacing", "reason": "no current weekly sample"}
    if spans is None:
        return {"status": "insufficient_data", "method": "pacing", "reason": "AFClaude run spans unavailable"}
    rows = sorted((r for r in rows if _ts(_dict(r).get("at"))), key=lambda r: _ts(r["at"]))
    run = design = other = unseen = 0.0
    tok, acc = {}, 0.0                  # local tokens per kept reading's interval, as _intervals
    for r in rows:
        acc += sum(own_other_tokens(r))
        if _num(_weekly(r).get("percent")):
            tok[_ts(r["at"])], acc = acc, 0.0
    n = 0
    for t0, t1, dw, auto, cyc, des, tail in _intervals(rows, [], spans=spans):
        if cyc != cycle:
            continue
        n += 1
        if auto and not tail:
            run += dw
            continue
        if tail:
            run += des
        else:
            design += des
        other += dw - des
        if dw > 0 and tok.get(t1, 0.0) <= 0:
            unseen += dw
    total = cycle_totals(rows).get(cycle, (0.0, None))[0]
    covered = run + design + other
    out = {"method": "pacing", "n_intervals": n, "run_pct": round(run, 2), "design_pct": round(design, 2),
           "other_pct": round(other, 2), "other_unseen_pct": round(unseen, 2), "total_pct": round(total, 2),
           "uncovered_pct": round(max(total - covered, 0.0), 2),
           "note": "pacing's split of the week (D-266): AFClaude = its runs + the design chats; other = "
                   "the owner's other use (other sessions on this host and other devices)"}
    if covered <= 0:
        return dict(out, status="insufficient_data", reason="no weekly % rise this cycle yet")
    return dict(out, status="ok", own_share=(run + design) / covered, other_share=other / covered)


def user_intervals(rows, fires, runs=None):
    """-> [(t0, t1, weekly-% rise outside AFClaude's runs)] of consecutive samples in one weekly
    cycle (<= 1 h apart), 0 inside an autonomous AFClaude run (run_spans; in a run's work tail its
    other use, D-310). Outside the runs = the user's other use + the owner's design chats
    (other_intervals: without the design chats) + the runs started in chat (fired_rows)."""
    return [(t0, t1, dw - d if tail else 0.0 if auto else dw)
            for t0, t1, dw, auto, _, d, tail in _intervals(rows, fires, fired_rows(runs))]


def other_intervals(rows, fires, runs=None):
    """-> [(t0, t1, the user's other weekly-% use)]: outside AFClaude's runs and without the
    owner's design chats (in a run's work tail: without its design share, the run's, D-310); what
    the night gate forecasts (forecast_user, D-308). In a run started in chat: as in a chat (fired_rows)."""
    return [(t0, t1, 0.0 if auto and not tail else dw - d)
            for t0, t1, dw, auto, _, d, tail in _intervals(rows, fires, fired_rows(runs))]


def design_intervals(rows, fires, runs=None):
    """-> [(t0, t1, design-chat weekly-% rise)] (D-266: the owner's chats with the task-manager
    outside runs and their work tails, _intervals' design part). A run started in chat is a run here
    (the booking, stage_eta's measured sessions); the forecast's measure is clean_design_intervals()."""
    return [(t0, t1, 0.0 if tail else d) for t0, t1, _, _, _, d, tail in _intervals(rows, fires, runs)]


def design_run_ends(runs):
    """The ends of the run rows without a work_end (pre-D-310 rows), sorted: the cleaned design
    measure drops the DESIGN_AFTER_RUN after each (D-325)."""
    return sorted(t for t in (_ts(_dict(r).get("end")) for r in runs or ()
                              if isinstance(r, dict) and not r.get("work_end")) if t)


def owner_design(t0, t1, d, ends):
    """The cleaned design measure of one interval (D-325): its design-chat rise d, or 0 when it
    ends in the night hours (DESIGN_NIGHT_HOURS, Berlin) or starts within DESIGN_AFTER_RUN after
    one of `ends` (design_run_ends): AFClaude's own work booked as chats (review:2026-10-29 F2)."""
    if d <= 0:
        return 0.0
    a, b = DESIGN_NIGHT_HOURS
    h = (t1 - timedelta(seconds=1)).astimezone(BERLIN).hour
    if (a <= h or h < b) if a > b else a <= h < b:
        return 0.0
    if any(e <= t0 < e + DESIGN_AFTER_RUN for e in ends):
        return 0.0
    return d


def clean_design_intervals(rows, fires, runs=None):
    """-> [(t0, t1, the owner's design chats, cleaned)]: design_intervals() through owner_design()
    (D-325), the measure the design-chat forecast is fitted on: chats and the runs started in them
    together (fired_rows)."""
    runs = fired_rows(runs)
    ends = design_run_ends(runs)
    return [(t0, t1, owner_design(t0, t1, d, ends)) for t0, t1, d in design_intervals(rows, fires, runs)]


# Predictor defaults (generic; the user model's "predictor" object overrides them per user):
#   shrink_hours: each hour-of-week slot's rate is shrunk toward the mean rate with this many
#       pseudo-hours, (rise + m x mean) / (hours + m). With a few weeks a slot holds a few hours
#       of data; unshrunk, one busy hour of one week became the forecast for that hour. The slot's
#       hours are weighted by halflife_weeks, so the pseudo-hours count against weighted hours
#       (the same value shrinks harder the faster the weights fall).
#   budget_weight: the forecast blends the rate forecast with the weekly budget: the user's
#       typical weekly total (final weekly % of a closed cycle - AFClaude's own rise in it) minus
#       what the user used so far this cycle. 0 = the rate forecast alone.
#   halflife_weeks: the closed cycles' weight halves with each week of real age (the newest closed
#       cycle weighs 1, one a week older 0.5 ** (1 / halflife_weeks), ...), in the rate profile and
#       the weekly budget; at least 0.1 (below that the weights underflow), a large value comes
#       close to an equal mean. A user's level can shift between project phases, and an equal
#       FIT_CYCLES-week mean lags such a shift by weeks (review:2026-12-02).
#   budget_lowers: how far the weekly budget may pull the forecast BELOW the rate forecast
#       (1 = fully, the blend as is; 0 = never: the budget only raises it). A user who already
#       used more than their typical week is in a heavy week, not about to stop (review:2026-12-02).
PREDICTOR_DEFAULTS = {"shrink_hours": 24.0, "budget_weight": 0.5, "halflife_weeks": 1.0, "budget_lowers": 0.0}
PREDICTOR_RANGES = {"shrink_hours": (0.0, 1000.0), "budget_weight": (0.0, 1.0), "halflife_weeks": (0.1, 52.0),
                    "budget_lowers": (0.0, 1.0)}
FINAL_MAX_GAP = timedelta(hours=1)     # a closed cycle's last reading this close to its reset = its final %
BUDGET_MIN_COVERAGE = 0.8              # a closed cycle's weekly total counts if samples cover this share of it:
                                       # the unsampled rest can't be split into other use / design chats (D-266)


def predictor_params(doc=None):
    """-> (params, source). doc = the user model (default: telemetry.read_user_model()); its
    optional "predictor" object overrides PREDICTOR_DEFAULTS. An invalid value raises
    ValueError (D-235: no silent fallback to the defaults)."""
    doc = telemetry.read_user_model() if doc is None else doc
    over = _dict(_dict(doc).get("predictor"))
    out = dict(PREDICTOR_DEFAULTS)
    for k, (lo, hi) in PREDICTOR_RANGES.items():
        if k in over:
            v = over[k]
            if not _num(v) or isinstance(v, bool) or not lo <= float(v) <= hi:
                raise ValueError(f"user model predictor.{k} = {v!r} is not a number in [{lo:g}, {hi:g}]")
            out[k] = float(v)
    return out, "user model" if any(k in over for k in PREDICTOR_RANGES) else "defaults"


class Profile(list):
    """The fitted forecast: 168 hour-of-week rates (a list, as before) plus the weekly-budget
    state forecast_user() blends in: week_total (the user's typical weekly total, None without
    a closed cycle with a final reading and enough sample coverage), cycle_end (the open cycle's reset), used (the user's
    use so far in it, at as_of), budget_weight; design_week (the owner's design chats' steady
    weekly %, cleaned, D-325; forecast_design), design_booked_week (the same uncleaned, for the
    info; both with the runs started in chat, fired_rows), design_weeks (the closed weeks it was
    measured over) and design_used (the open cycle's design chats so far, the runs started in them
    too: already in the weekly %, AFClaude's usage, D-308). All the
    rest is the user's OTHER use; design chats are separate (D-266). While an abnormal period runs (D-693):
    until = its end, after = the Profile for the time from then on (None: the same). weeks_note says in plain
    words which weeks were left out and why, "" for none."""
    week_total = None
    cycle_end = None
    as_of = None
    used = 0.0
    budget_weight = 0.0
    budget_lowers = 0.0
    design_week = 0.0
    design_booked_week = 0.0
    design_weeks = 0
    design_used = 0.0
    until = None
    after = None
    weeks_note = ""


def running_end(periods, now):
    """-> (the end of the abnormal period running at `now`, its reasons); periods that overlap or follow
    without a gap count as one. (None, []) outside one."""
    end, why = None, []
    for a, b, reason in sorted(periods):
        if a <= (end or now) < b:
            end = b
            why += [reason] if reason not in why else []
    return end, why


def fit_profile(rows, fires, now, runs=None, params=None, periods=None, after=False):
    """The user's typical weekly-% rise per hour of the week (168 Berlin weekday x hour slots,
    shrunk toward the mean rate) from the last FIT_CYCLES closed cycles, plus the weekly budget
    of the open cycle: the user's OTHER use (outside AFClaude's runs and the design chats). Plus
    the owner's design chats' steady weekly amount (D-264), from the cleaned measure (D-325,
    owner_design): 168 x their rise / the covered hours of the same closed cycles; the runs started
    in chat count as chats here (fired_rows). runs = run_metrics rows (default: none). params = predictor_params() (default: read them).
    periods = the abnormal periods (D-693; default: read them): outside a running one the weeks that
    overlap one are left out. after = the fit for the time after the running one (Profile.after).
    -> (Profile | None, info text)."""
    import stage_eta
    P = predictor_params()[0] if params is None else {**PREDICTOR_DEFAULTS, **params}
    rows = sorted((r for r in rows if _ts(_dict(r).get("at")) and _ts(r["at"]) <= now + timedelta(minutes=1)),
                  key=lambda r: _ts(r["at"]))
    runs = fired_rows(runs)
    iv = _intervals(rows, fires, runs)
    ends = design_run_ends(runs)
    periods = afclaude_config.abnormal_periods() if periods is None else periods
    weeks = sorted({x[4] for x in iv if x[4] is not None and x[4] <= now})
    until, running = running_end(periods, now)
    learn_normal = after or until is None
    closed = (stage_eta.normal_weeks([(c, c) for c in weeks], periods)[0] if learn_normal else weeks)[-FIT_CYCLES:]
    # the weeks left out since the oldest one used
    since = [(c, c) for c in weeks if len(closed) < FIT_CYCLES or c >= closed[0]]
    why = stage_eta.normal_weeks(since, periods)[1] if learn_normal else []
    note = ""
    if why:
        note = (f"{len(since) - len(closed)} week(s) left out, no measure of a normal week ({', '.join(why)})"
                + (f"; only {len(closed)} normal week(s) of {FIT_CYCLES} to learn from" if len(closed) < FIT_CYCLES else ""))
    hl = P["halflife_weeks"]
    # by real age (a week without samples doesn't make an older cycle count as newer); hl <= 0 is only
    # reachable through the params argument (the user model's range starts at 0.1): all the same
    weight = {c: 0.5 ** ((closed[-1] - c) / WEEK / hl) if hl > 0 else 1.0 for c in closed}
    hours, rise, design, booked, covered = [0.0] * 168, [0.0] * 168, 0.0, 0.0, 0.0
    for t0, t1, dw, auto, cyc, des, tail in iv:
        if cyc in weight:
            k, w, h = _how(t1 - timedelta(seconds=1)), weight[cyc], (t1 - t0).total_seconds() / 3600
            hours[k] += w * h
            rise[k] += w * (0.0 if auto and not tail else dw - des)
            covered += h      # the design chats stay a flat mean of the closed weeks (D-264): unweighted
            booked += 0.0 if tail else des
            design += 0.0 if tail else owner_design(t0, t1, des, ends)
    if covered < MIN_FORECAST_HOURS:
        return None, (f"too little user data for a forecast ({covered:.0f} h of closed weeks < "
                      f"{MIN_FORECAST_HOURS:g} h): the straight line" + (f"; {note}" if note else ""))
    mean, m = sum(rise) / sum(hours), P["shrink_hours"]
    rates = Profile((rise[k] + m * mean) / (hours[k] + m) if hours[k] + m > 0 else mean for k in range(168))
    rates.design_week, rates.design_weeks = 168.0 * design / covered, len(closed)
    rates.design_booked_week = 168.0 * booked / covered
    # the weekly budget: per closed cycle, its final weekly % (one-off resets summed) minus AFClaude's own rise in it
    # (its runs, the design share of their work tails and the design chats)
    ctot = cycle_totals(rows)     # a cycle with a one-off reset: the sum of its segments (§3.5)
    last = {c: r for c, (_, r) in ctot.items()}
    auto, cov = {}, {}
    for t0, t1, dw, a, cyc, des, tail in iv:
        cov[cyc] = cov.get(cyc, 0.0) + (t1 - t0) / WEEK
        if a or des:
            auto[cyc] = auto.get(cyc, 0.0) + (dw if a and not tail else des)
    totals = [(max(ctot[c][0] - auto.get(c, 0.0), 0.0), weight[c]) for c in closed
              if c in last and c - _ts(last[c]["at"]) <= FINAL_MAX_GAP and cov.get(c, 0.0) >= BUDGET_MIN_COVERAGE]
    info = (f"forecast from {len(closed)} closed week(s)" + (f" (half-life {hl:g} week(s))" if hl > 0 else "")
            + f", {covered:.0f} h, {sum(rise):.0f}% other user usage (weighted); "
            f"design chats {rates.design_week:.1f}%/week (cleaned, D-325; booked {rates.design_booked_week:.1f}%; "
            f"flat mean of {len(closed)} week(s), D-264)")
    open_c = sorted(c for c in last if c > now)
    if open_c:     # the design chats so far this week: in the weekly % already, as AFClaude's usage (D-308)
        c = min(open_c)
        rates.design_used = sum(des for _, _, _, _, cyc, des, tail in iv if cyc == c and not tail)
        info += f", {rates.design_used:.0f}% used this week (AFClaude's)"
    # a week an abnormal period lies in: its use so far says nothing about the rest's budget (D-693)
    mixed = learn_normal and bool(open_c) and not stage_eta.normal_weeks(
        [(c, c) for c in open_c[:1]], [p for p in periods if p[0] <= now])[0]
    if mixed:
        info += "; no weekly budget in a week that wasn't normal from its start"
    if totals and open_c and P["budget_weight"] > 0 and not mixed:
        c = min(open_c)
        r = last[c]
        rates.week_total = sum(t * w for t, w in totals) / sum(w for _, w in totals)
        rates.cycle_end, rates.as_of = c, _ts(r["at"])
        rates.used = max(ctot[c][0] - auto.get(c, 0.0), 0.0)
        rates.budget_weight, rates.budget_lowers = P["budget_weight"], P["budget_lowers"]
        info += (f"; weekly budget {rates.week_total:.0f}% (weighted mean of {len(totals)}), used {rates.used:.0f}%, "
                 f"weight {rates.budget_weight:g}")
    if not learn_normal:
        rates.until = until
        rates.after, _ = fit_profile(rows, fires, now, runs, P, periods, after=True)
        x = rates.after
        note = (f"until {_b(until)} ({', '.join(running)}) forecast as the last weeks were, after it "
                + (f"from {x.design_weeks} normal week(s): other use {sum(x):.0f}% + design chats {x.design_week:.0f}% a week"
                   + (f"; {x.weeks_note}" if x.weeks_note else "") if x is not None else
                   "the same way: there is no normal week to learn from yet"))
    rates.weeks_note = note
    return rates, info + (f"; {note}" if note else "")


def _rate_forecast(rates, a, b):
    tot, t = 0.0, a
    while t < b:
        nxt = min((t.astimezone(UTC) + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0), b)
        tot += rates[_how(t)] * (nxt - t).total_seconds() / 3600
        t = nxt
    return tot


def _parts(rates, a, b):
    """-> [(profile, from, to)]: [a, b) split at the end of a running abnormal period (Profile.until, D-693)."""
    until, after = getattr(rates, "until", None), getattr(rates, "after", None)
    if after is None or b <= until:
        return [(rates, a, b)]
    return ([(rates, a, until)] if a < until else []) + [(after, max(a, until), b)]


def forecast_user(rates, a, b):
    """Forecast of the user's OTHER weekly-% use in [a, b), without the design chats (D-266;
    forecast_design) (no margin: the threshold is the spare):
    the rate forecast, blended inside the open cycle with the weekly budget left
    (budget_weight x max(week_total - used, 0), spread over [as_of, cycle_end) in the shape of
    the rate forecast). Where the budget left is below the rate forecast, it pulls the forecast
    down only by budget_lowers x the difference (0: the budget only raises it). The time after a
    running abnormal period is forecast from the normal weeks (_parts)."""
    if rates is None or b <= a:
        return 0.0
    parts = _parts(rates, a, b)
    if len(parts) > 1 or parts[0][0] is not rates:
        return sum(forecast_user(*x) for x in parts)
    base = _rate_forecast(rates, a, b)
    wt, end, as_of = getattr(rates, "week_total", None), getattr(rates, "cycle_end", None), getattr(rates, "as_of", None)
    alpha = getattr(rates, "budget_weight", 0.0)
    if wt is None or end is None or as_of is None or not alpha:
        return base
    lo, hi = max(a, as_of), min(b, end)
    if hi <= lo:
        return base
    inside = _rate_forecast(rates, lo, hi)
    whole = _rate_forecast(rates, as_of, end)
    share = inside / whole if whole > 0 else (hi - lo) / (end - as_of)
    diff = max(wt - rates.used, 0.0) * share - inside
    return base + alpha * (diff if diff >= 0 else rates.budget_lowers * diff)


def forecast_design(rates, a, b):
    """Forecast of the owner's design chats' weekly % in [a, b) (D-325): their steady weekly amount
    design_week (fit_profile: the cleaned measure, owner_design) spread evenly over the time. The
    one design-chat forecast: the night gate and the last stretch add it (forecast_gate), and
    stage_eta.py counts it as AFClaude capacity (D-264/D-266). Pro rata, no blend with the week's
    amount left (backtest of 02.11. over the closed weeks' night starts: rmse 12.1 pro rata vs 12.0-12.6
    with the blend; pro rata has the smaller worst under-prediction)."""
    if rates is None or b <= a:
        return 0.0
    return sum(float(getattr(r, "design_week", 0.0) or 0.0) * ((y - x) / WEEK) for r, x, y in _parts(rates, a, b))


def forecast_gate(rates, a, b):
    """What the night gate and the last stretch add for [a, b) (D-325): the user's other use
    (forecast_user) + the owner's design chats (forecast_design). Design chats already used count
    as AFClaude's usage in the weekly % (D-308); stage_eta.py uses the same forecast."""
    return forecast_user(rates, a, b) + forecast_design(rates, a, b)


_PROFILE_CACHE = {}


def afclaude_weeks(rows, fires, now, runs=None):
    """-> [(cycle, AFClaude's weekly %)] of the closed cycles that were measured well enough (a final
    reading and BUDGET_MIN_COVERAGE of samples, as the weekly budget), oldest first: what AFClaude really
    got, its runs + the design chats (cycle_split's run + design; one-off resets summed). runs =
    run_metrics rows, all of them (also those the owner started in chat). The stage ETA's capacity."""
    rows = sorted((r for r in rows if _ts(_dict(r).get("at"))), key=lambda r: _ts(r["at"]))
    own, cov = {}, {}
    for t0, t1, dw, auto, cyc, des, tail in _intervals(rows, fires, runs):
        cov[cyc] = cov.get(cyc, 0.0) + (t1 - t0) / WEEK
        own[cyc] = own.get(cyc, 0.0) + (dw if auto and not tail else des)
    last = {c: r for c, (_, r) in cycle_totals(rows).items()}
    return [(c, own.get(c, 0.0)) for c in sorted(last)
            if c <= now and c - _ts(last[c]["at"]) <= FINAL_MAX_GAP and cov.get(c, 0.0) >= BUDGET_MIN_COVERAGE]


def fit_rows(now, weeks=FIT_CYCLES + 1):
    """The samples fit_profile() needs at `now`: the live DB's rows since FIT_CYCLES + 1 weeks
    (`weeks`) before it (the FIT_CYCLES closed cycles and the open one). A byte tail (LONG_BYTES) covered
    ~2.6 weeks by 02.11. as the rows grew, so the live forecast was fitted on 2 closed weeks, not
    FIT_CYCLES. Not the live DB (a side file): the LONG_BYTES tail, as before."""
    got = telemetry.db_lines(SAMPLES_FILE, since=now - weeks * WEEK)
    if got is None:
        return tail_rows(max_bytes=LONG_BYTES)
    return _parse_rows(got)


def fit_weeks(now, periods):
    """How many weeks back fit_profile() needs the samples: FIT_CYCLES + 1, plus the weeks the abnormal
    periods in that stretch can touch (left out, older ones fill in)."""
    weeks = FIT_CYCLES + 1
    for a, b, _ in sorted(periods, key=lambda p: p[1], reverse=True):
        if a < now and b > now - weeks * WEEK:
            weeks += math.ceil((min(b, now) - a) / WEEK) + 1
    return weeks


def profile(rows=None, now=None, fires=None, runs=None):
    """fit_profile() over fit_rows() (runs: the recorded runs, default run_rows()), cached while the samples, the runs,
    the predictor parameters and the abnormal periods are unchanged."""
    now = now or datetime.now(UTC)
    runs = run_rows() if runs is None else runs
    params, periods = predictor_params()[0], afclaude_config.abnormal_periods()
    if rows is not None:
        return fit_profile(rows, fire_times() if fires is None else fires, now, runs, params, periods)
    sig = telemetry.signature(SAMPLES_FILE)      # the DB for the live path (the file is frozen legacy)
    if sig is None:
        try:
            sig = _file_sig(SAMPLES_FILE, os.stat(SAMPLES_FILE))
        except OSError:
            return None, "no samples: the straight line"
    key = (SAMPLES_FILE, sig, now.replace(minute=0, second=0, microsecond=0),
           json.dumps(runs, sort_keys=True, default=str), tuple(sorted(params.items())), tuple(periods))
    if _PROFILE_CACHE.get("key") != key:
        _PROFILE_CACHE.update(key=key, val=fit_profile(fit_rows(now, fit_weeks(now, periods)),
                                                       fire_times() if fires is None else fires, now, runs, params, periods))
    return _PROFILE_CACHE["val"]


# ------------------------------------------------------------------ decision

def decide_core(weekly_pct, resets_at, now, msu, P=None, session_pct=None, session_resets_at=None,
                activity_known=True, ratio=DEFAULT_RATIO, lm_setting="auto", sched=None, threshold="auto",
                forecast=None, design=None, lm_target=LAST_STRETCH_TARGET, aim=None):
    """Pure decision. lm_target = the week target T of the last stretch (D-368). aim = the week_goal.Aim
    (D-681; its top is then T), None or one without a goal: the weekly reset. With a goal the result also has
    aim, goal, phase, top and reserve_pct. forecast = a function (a, b) -> the user's forecast other weekly % in [a, b),
    or None (no forecast: the straight line). design = the same for the owner's design chats
    (D-325: forecast_design, the cleaned measure), added to it (None: none added; design chats
    already used are in the weekly %, D-308). threshold =
    "auto"/None (dynamic_threshold(ratio)) or a %. sched = the schedule.Config (None: the
    settings). -> dict(go, headroom, target, mode, postpone, recheck_at, session_cap, reason,
    threshold, predicted_end, run_cost, forecast (other + design), forecast_other,
    forecast_design, ...)."""
    P = {**DEFAULTS, **(P or {})}
    sched = sched or schedule.load()
    thr, thr_src = threshold_for(ratio, threshold)
    d = {"go": False, "headroom": None, "target": None, "mode": None, "postpone": False, "recheck_at": None,
         "session_cap": P["session_cap"], "user_active": None, "ratio": ratio, "last_mile_h": None,
         "last_mile_start": None, "t0": None, "w0": None, "forecast": None, "forecast_other": None,
         "forecast_design": None, "run_cost": None,
         "full_session_cost": full_session_cost(ratio), "predicted_end": None, "threshold": thr,
         "threshold_source": thr_src}
    if weekly_pct is None or resets_at is None:
        return dict(d, postpone=True, recheck_at=now + RETRY,
                    reason=f"HOLD: weekly usage unknown (fail-safe), recheck {_b(now + RETRY)}")
    if resets_at <= now:
        return dict(d, postpone=True, recheck_at=now + RETRY,
                    reason=f"HOLD: weekly reset time already passed (stale usage data), recheck {_b(now + RETRY)}")
    w = float(weekly_pct)
    if w >= 100:
        return dict(d, headroom=0.0, target=100.0, recheck_at=resets_at,
                    reason=f"HOLD: weekly limit exhausted until {_b(resets_at)}; budget for this run +0.0%")
    A = aim if aim is not None else week_goal.Aim(resets_at, float(lm_target), 0.0, "none", resets_at)
    if A.active:
        d.update(aim=A.aim, goal=A.goal, phase=A.phase, top=A.top, reserve_pct=A.reserve_pct)
        if A.reserve_pct:
            thr, thr_src = max(thr - A.reserve_pct, 0.0), f"{thr_src}, less the {A.reserve_pct:.1f}% reserve"
            d.update(threshold=thr, threshold_source=thr_src)
    lm_h = last_mile_hours(w, ratio, lm_setting, A.quota)
    lm_start = A.aim - timedelta(hours=lm_h)
    d.update(last_mile_h=lm_h, last_mile_start=lm_start)
    s_live = session_pct is not None and session_resets_at is not None and session_resets_at > now
    active = (not activity_known) or (msu is not None and msu < P["idle_min"])   # idle from last + idle_min
    d["user_active"] = active

    if lm_h > 0 and now >= lm_start:
        T = float(A.top)
        head = max(T - w, 0.0)
        d.update(mode="last_mile", headroom=head, target=T, session_cap=LAST_MILE_SESSION_CAP)
        base = (f"last stretch (final {lm_h:g} h before the {A.name} {_b(A.aim)}"
                + (f" = min(ceil({sessions_left(w, ratio, A.quota):.2f}), {LAST_MILE_MAX_SESSIONS}) session windows"
                   if lm_setting == "auto" else "")
                + f"): week {w:.0f}% used, budget for this run +{head:.1f}% (up to the week target {T:g}%)")
        if w >= T:      # D-368: the week is filled; nothing more before the reset
            return dict(d, recheck_at=resets_at, reason=f"HOLD: week target reached ({w:.0f}% >= {T:g}%), "
                                                        f"next check at the weekly reset {_b(resets_at)}; {base}")
        cap, check_user = LAST_MILE_SESSION_CAP, P["last_mile_yield"]
    elif A.active and w >= A.top:       # filled up to the reserve: nothing more before the reset (D-683)
        return dict(d, mode="night", headroom=0.0, target=A.top, recheck_at=resets_at,
                    reason=f"HOLD: week target reached ({w:.0f}% >= {A.top:g}%, {A.reserve_pct:g}% kept free), next check "
                           f"at the weekly reset {_b(resets_at)}; budget for this run +0.0%")
    else:
        # the night gate: a full session window, only if the week still ends <= the threshold
        full = full_session_cost(ratio)
        if s_live:
            cost = ratio * max(100.0 - float(session_pct), 0.0)
            what = f"the rest of this session window ({float(session_pct):.0f}% used)"
        else:
            cost, what = full, "a full session window"
        cost = min(cost, A.limit - w)
        thr_txt = f"threshold {thr:.1f}% ({thr_src})"
        if forecast is not None:
            fo = forecast(now, A.aim)
            fd = design(now, A.aim) if design is not None else None
            fc = fo + (fd or 0.0)
            pred = w + cost + fc
            ok = pred <= thr
            use = (f"{fo:.1f}% forecast other user use" if fd is None else
                   f"{fo:.1f}% forecast other user use + {fd:.1f}% your design chats (D-325)")
            how = (f"predicted end {w:.0f}% now + {cost:.1f}% for {what} + {use} until the "
                   f"{'goal' if A.phase == 'before' else 'reset'} {_b(A.aim)} = {pred:.1f}% {'<=' if ok else '>'} {thr_txt}")
            d.update(forecast=fc, forecast_other=fo, forecast_design=fd, predicted_end=pred)
        else:
            cw = schedule.current_window(now, sched)
            end = min(max(cw.end if cw else now, now), A.aim)
            line = thr * _elapsed(end, resets_at, A.aim)
            pred = w + cost
            ok = pred <= line
            how = (f"straight line: {w:.0f}% now + {cost:.1f}% for {what} = {pred:.1f}% "
                   f"{'<=' if ok else '>'} {thr:.1f}% x elapsed at the window end {_b(end)} = {line:.1f}% "
                   f"({thr_src})")
            d.update(predicted_end=pred)
        head = cost if ok else 0.0
        d.update(mode="night", headroom=head, target=w + head, t0=now, w0=w, run_cost=cost)
        base = (f"week {w:.0f}% used; {how}; budget for this run +{head:.1f}% "
                f"(≈ {head / full:.1f} session windows)")
        if not ok or head <= P["min_gap"]:
            nxt = schedule.next_session_start(now, sched)     # D-202: the next session-window start re-checks
            why = "the week would end above the threshold" if not ok else "no room left"
            return dict(d, recheck_at=nxt, reason=f"HOLD: no run ({why}), next check at the session-window "
                                                  f"start {_b(nxt)}; {base}")
        cap, check_user = P["session_cap"], True
    if check_user and not activity_known:
        r = now + RETRY
        return dict(d, postpone=True, recheck_at=r,
                    reason=f"HOLD: user activity unknown (sampler data missing/stale), treated as active; "
                           f"postponed, recheck {_b(r)}; {base}")
    if check_user and active:
        r = now + timedelta(minutes=P["idle_min"] - msu)
        return dict(d, postpone=True, recheck_at=r,
                    reason=f"HOLD: user active {msu:.0f} min ago (yield); postponed to {_b(r)} "
                           f"(last activity + {P['idle_min']:g} min); {base}")
    if s_live and float(session_pct) >= cap:
        return dict(d, postpone=True, recheck_at=session_resets_at,
                    reason=f"HOLD: session guard, session {float(session_pct):.0f}% >= {cap:.0f}%; "
                           f"postponed to the session reset {_b(session_resets_at)}; {base}")
    return dict(d, go=True, reason=f"CONTINUE: {base}")


def decide(usage, now, params=None, rows=None, long_rows=None, msu=None, activity_known=None, fires=None):
    """Decision from a keepalive usage dict. rows = sampler rows for activity (default: the tail
    of data/samples.jsonl); long_rows for the ratio and the forecast (default: rows if given,
    else a longer tail)."""
    P, src = params or load_params()
    w = (usage or {}).get("weekly") or {}
    s = (usage or {}).get("session") or {}
    if long_rows is None:
        long_rows = rows
    if rows is None:
        try:
            rows = tail_rows()
        except Exception:   # noqa: BLE001 - no samples: unknown activity (HOLD)
            rows = []
    if activity_known is None:
        msu = minutes_since_user(now, rows)
        activity_known = msu is not None
    ratio, rsrc = ratio_info(long_rows)
    rates, fsrc = profile(long_rows, now, fires)
    resets_at = w.get("resets_at")
    fc = None if rates is None else (lambda a, b: forecast_user(rates, a, b))
    fd = None if rates is None else (lambda a, b: forecast_design(rates, a, b))     # D-325
    setting, tsrc = afclaude_config.reserve_threshold_setting()
    aim = afclaude_config.week_aim(resets_at, now, ratio) if resets_at is not None else None      # D-681
    d = decide_core(w.get("percent"), resets_at, now, msu, P, s.get("percent"), s.get("resets_at"),
                    activity_known, ratio, afclaude_config.last_mile_setting(), schedule.load(),
                    setting, fc, fd, afclaude_config.last_stretch_target(), aim)
    if setting != "auto":
        d["threshold_source"] = d["threshold_source"].replace("override", tsrc, 1)
        d["reason"] = d["reason"].replace("(override", f"({tsrc}")
    d.update(source=src, ratio_source=rsrc, forecast_source=fsrc)
    if d["headroom"] is not None:
        d["reason"] += f" [pacing: {fsrc}; ratio {ratio:.3g} ({rsrc})]"
    return d


# ------------------------------------------------------------------ next run (D-166)

NEXT_RUN_LABELS = {"now": "running now", "night": "night window", "last_stretch": "last stretch",
                   "postponed": "postponed after activity", "after_reset": "after the weekly reset", "sprint": "sprint",
                   "unknown": "unknown"}


def _bs(t):
    """Short Berlin time for one-line reasons: 'Thu 14:00'."""
    if t is None:
        return "none (no window on any day)"
    return t.astimezone(BERLIN).strftime("%a %H:%M")


def _last_stretch_start(w, aim, now, ratio, lm_setting, fc, quota=100.0):
    """Start of the last stretch before `aim` (the weekly reset, or a goal before it), with its length
    from the weekly % at its start (w + fc(now, start): the user's forecast use until then, or 0 = no more usage). None = off, or the week is used up."""
    h, seen = last_mile_hours(min(w, 100.0), ratio, lm_setting, quota), []
    while h not in seen:
        seen.append(h)
        wl = w + fc(now, max(aim - timedelta(hours=h), now))
        h2 = last_mile_hours(min(wl, 100.0), ratio, lm_setting, quota)
        if h2 == h:
            break
        if h2 in seen:      # 5 h <-> 10 h flip-flop: take the longer stretch (the earlier run)
            h = max(seen[seen.index(h2):])
            break
        h = h2
    return aim - timedelta(hours=h) if h > 0 else None


def _no_usage(a, b):
    return 0.0


START_DUE = schedule.CRON_STEP   # the cron runs --window-start every 30 min: a start is due that long


def next_run_core(weekly_pct, resets_at, now, ratio=DEFAULT_RATIO, forecast=None, threshold="auto",
                  lm_setting="auto", sched=None, current=None, session_pct=None, session_resets_at=None,
                  P=None, max_nights=8, active=None, deferred=None, slot_next=None, topup_at=None, aim=None):
    """When the next autonomous run will take place (pure): only what the runner will actually do
    (D-202). The runner checks the night gate only at each SESSION-WINDOW START inside the night
    window (schedule.py: 23:00 and 04:00 by default; nights of different lengths or without a
    window per window_days), so this walks the upcoming session-window starts until the weekly reset and evaluates the gate at each: predicted_end = w_start + run_cost
    + forecast(start, reset) <= threshold (the straight line without a forecast), as the real gate
    will at that time. The primary result assumes NO MORE USAGE (D-200): w_start = w now. The first
    start that passes is the next run; if none passes, the start of the last stretch before the reset
    (D-020, its length from w now); without one, the first session-window start after the reset.
    "expected" holds the same walk with the user's forecast use until each start
    (w_start = w + forecast(now, start)).
    "now" only when the runner runs at this moment: `active` (a run is going; truthy, e.g. the time
    of its fire), current = the decide() dict for now is a go inside the last stretch, or a go at a
    session-window start whose check is due now (within START_DUE of it). Between starts a passing
    gate is NOT "now" (e.g. 08:18: the next start). A postponed start (yield, D-018) is "postponed"
    to its recheck only while that is before postpone_deadline() (the next start of the night; a
    postponed start never runs past the window end), else the walk. deferred = the runner's pending
    postponed start (its recheck time), False = none, None = unknown (inferred from current).
    In the last stretch a postponed current is "postponed" (the last-stretch pass rechecks).
    slot_next = the runner's last-stretch slot state (keepalive.last_mile_next_slot()): a datetime
    = this slot already ran, the next slot starts then; False = the final slot already ran; None =
    the slot start is still due / unknown. A run ended at a limit is not continued at the reset
    (D-204), so in the last stretch "now" needs a due slot start (or `active`).
    topup_at = a pending last-stretch top-up (keepalive.last_stretch_topup_at(), D-368): the first
    time one could start after the slot's run stopped (a datetime, <= now = as soon as it has), None = none can
    follow / unknown. It is shown as a last-stretch start (not "running", D-224), before the next
    slot start.
    aim = the week_goal.Aim (D-681), None or one without a goal: the weekly reset. Before a goal the walk goes to
    the goal; when nothing starts by then, on to the reset with the rules after it.
    -> {at, kind, label, reason, predicted_end, threshold, last_stretch_at,
        expected: {at, kind, label, reason, predicted_end, last_stretch_at}}; kind in NEXT_RUN_LABELS."""
    P = {**DEFAULTS, **(P or {})}
    sched = sched or schedule.load()
    thr, _ = threshold_for(ratio, threshold)
    fc = forecast or _no_usage
    out = {"at": None, "kind": "unknown", "reason": None, "predicted_end": None, "threshold": thr,
           "last_stretch_at": None}

    def res(kind, at, reason, **kw):
        return dict(out, kind=kind, label=NEXT_RUN_LABELS[kind], at=at, reason=reason, **kw)

    def both(r, expected=None):
        e = expected or r
        r["expected"] = {k: e.get(k) for k in ("at", "kind", "label", "reason", "predicted_end",
                                               "last_stretch_at")}
        return r

    resets_at = _round_reset(resets_at)
    if weekly_pct is None or resets_at is None or resets_at <= now:
        return both(res("unknown", None, "weekly usage unknown or stale: no forecast of the next run"))
    w = float(weekly_pct)
    after = schedule.next_session_start(resets_at - timedelta(seconds=1), sched)
    if w >= 100:
        return both(res("after_reset", after, f"weekly limit used up until the reset {_bs(resets_at)}"))
    A = week_goal.Aim(resets_at, LAST_STRETCH_TARGET, 0.0, "none", resets_at)
    if aim is not None and aim.active:
        A = replace(aim, aim=aim.aim if aim.phase == "before" else resets_at, reset=resets_at)
        out["threshold"] = thr = max(thr - A.reserve_pct, 0.0)
    out["last_stretch_at"] = _last_stretch_start(w, A.aim, now, ratio, lm_setting, _no_usage, A.quota)
    cur = current or {}
    if active:
        since = f" (started {_bs(active)})" if isinstance(active, datetime) else ""
        return both(res("now", now, f"a run is going{since}", predicted_end=cur.get("predicted_end")))
    if A.active and w >= A.top:
        return both(res("after_reset", after, f"week target {A.top:g}% reached ({w:.0f}%): no run before the reset; "
                                              f"first session-window start after the reset {_bs(after)}"))
    frm = now                       # where the walk below begins
    if slot_next is False or isinstance(slot_next, datetime):
        # the current last-stretch slot already ran (D-204: no continue at a limit reset)
        nxt = (f"next slot start {_bs(slot_next)}" if isinstance(slot_next, datetime) and slot_next > now
               else "the normal rules after the goal" if A.phase == "before"
               else f"first session-window start after the reset {_bs(after)}")
        if isinstance(topup_at, datetime):    # D-368: the run stopped below the target, a top-up can follow
            at = max(topup_at, now)
            return both(res("last_stretch", at, f"this last-stretch slot's run is not going; a top-up start "
                                                f"can follow from {_bs(at)} while the week is below the target "
                                                f"(never after a limit, D-204); else {nxt}"))
        if isinstance(slot_next, datetime) and slot_next > now:
            return both(res("last_stretch", slot_next, f"this last-stretch slot already ran (no continue at a "
                                                       f"limit reset, D-204); {nxt}"))
        if A.phase != "before":
            return both(res("after_reset", after, f"the final last-stretch slot already ran (no continue at a "
                                                  f"limit reset, D-204); {nxt}"))
        A, frm, cur = A.after(), A.aim, {}      # the goal's last slot ran: what follows the goal
    why = str(cur.get("reason") or "").split(";")[0].replace("HOLD: ", "")

    def go_now(what):
        return both(res("now", now, f"{what}: budget +{float(cur.get('headroom') or 0):.1f}% "
                                    f"(up to {float(cur.get('target') or 0):.1f}%)",
                        predicted_end=cur.get("predicted_end")))

    def postponed(at, reason=None):
        r = res("postponed", at, reason or why, predicted_end=cur.get("predicted_end"))
        if "session guard" in r["reason"] or "unknown" in r["reason"]:
            r["label"] = "postponed (" + ("session guard" if "session guard" in r["reason"]
                                          else "activity unknown") + ")"
        return both(r)

    s0 = schedule.latest_session_start(now, sched) if cur.get("mode") == "night" else None
    if cur.get("mode") == "last_mile":
        if cur.get("go"):
            return go_now("last stretch")
        if cur.get("postpone") and cur.get("recheck_at"):
            return postponed(cur["recheck_at"])
        if cur.get("target") is not None and w >= float(cur["target"]):     # D-368: the week is filled
            return both(res("after_reset", after, f"week target {float(cur['target']):g}% reached ({w:.0f}%): "
                                                  f"no run before the reset; first session-window start after "
                                                  f"the reset {_bs(after)}"))
    elif s0 is not None:
        if cur.get("go") and now - s0 < START_DUE:
            return go_now(f"session-window start {_bs(s0)}, night gate passed")
        dl = schedule.postpone_deadline(s0, sched)
        pend = deferred if isinstance(deferred, datetime) else \
            (cur.get("recheck_at") if deferred is None and cur.get("postpone") else None)
        if pend is not None and pend < dl:
            if cur.get("go"):
                if now >= pend:
                    return go_now(f"postponed session-window start {_bs(s0)}, night gate passed")
                return postponed(pend, f"postponed session-window start {_bs(s0)}, recheck {_bs(pend)}")
            if cur.get("postpone") and cur.get("recheck_at") and cur["recheck_at"] < dl:
                return postponed(cur["recheck_at"])
        # otherwise no run before the next session-window start (a postponement past it is
        # skipped, D-202): the walk below
    full = full_session_cost(ratio)

    def walk(pre, A, frm):
        """The walk over the session-window starts from `frm` with pre(now, start) = the user's use until each."""
        end_name = "goal" if A.phase == "before" else "reset"
        lm = _last_stretch_start(w, A.aim, now, ratio, lm_setting, pre, A.quota)
        if lm is not None and frm >= lm:
            return res("last_stretch", frm, f"in the last stretch before the {end_name} {_bs(A.aim)}",
                       last_stretch_at=lm)
        first = None
        until = min(A.aim, lm or A.aim, now + timedelta(days=max_nights))
        for s, win in schedule.session_slots(frm if frm == now else frm - timedelta(microseconds=1), until, sched):
            ws = w + pre(now, s)
            if ws >= A.limit:
                break
            cost = full
            if session_pct is not None and session_resets_at is not None and _round_reset(session_resets_at) > s:
                cost = ratio * max(100.0 - float(session_pct), 0.0)
            cost = min(cost, A.limit - ws)
            if forecast is not None:
                pred, line = ws + cost + fc(s, A.aim), thr
                txt = f"predicted {pred:.1f}% {{}} {thr:.1f}%"
            else:
                line = thr * _elapsed(min(win.end, A.aim), resets_at, A.aim)
                pred = ws + cost
                txt = f"straight line {pred:.1f}% {{}} {line:.1f}% (threshold {thr:.1f}% x elapsed)"
            if first is None or pred < first[0]:
                first = (pred, txt)          # the closest start: the reason shows the best case
            if pred <= line and cost > P["min_gap"]:
                return res("night", s, txt.format("≤") + f" at {_bs(s)}", predicted_end=pred,
                           last_stretch_at=lm)
        head = first[1].format(">") + f" until {_bs(lm or A.aim)}" if first else \
            "no session-window start before " + ("the last stretch" if lm else "the reset")
        pe = first[0] if first else None
        if lm is not None:
            return res("last_stretch", lm, f"{head}; last stretch {_bs(lm)}", predicted_end=pe,
                       last_stretch_at=lm)
        if A.phase == "before":
            return walk(pre, A.after(), A.aim)
        return res("after_reset", after, f"{head}; no last stretch (off or the week used up); "
                                         f"first session-window start after the reset {_bs(after)}",
                   predicted_end=pe, last_stretch_at=lm)

    return both(walk(_no_usage, A, frm), walk(fc, A, frm))


def next_run(usage, now, decision=None, rows=None, fires=None, active=None, deferred=None, slot_next=None,
             topup_at=None, sprint=None):
    """next_run_core() from a keepalive usage dict with the live ratio, forecast and settings
    (as decide()); decision = the decide()/budget_eval() dict for now (computed if None); active /
    deferred / slot_next = the runner's state (keepalive.run_active(), keepalive.pending_deferral(),
    keepalive.last_mile_next_slot()). sprint = the open sprint as shown ({at, next, project, mode, end}, sprint plan
    §3.7; D-403): it runs outside the gate, so it replaces the walk (kind "sprint", its end condition as the reason,
    no `expected`)."""
    if sprint:
        return {"at": sprint.get("at"), "kind": "sprint", "label": NEXT_RUN_LABELS["sprint"], "reason": sprint["end"],
                "predicted_end": None, "threshold": None, "last_stretch_at": None, "expected": None,
                "sprint": {k: sprint.get(k) for k in ("next", "project", "mode")}, "forecast_source": None}
    w = (usage or {}).get("weekly") or {}
    s = (usage or {}).get("session") or {}
    if decision is None:
        decision = decide(usage, now, rows=rows, fires=fires)
    ratio, _ = ratio_info(rows)
    rates, fsrc = profile(rows, now, fires)
    fc = None if rates is None else (lambda a, b: forecast_gate(rates, a, b))     # D-325: + design chats
    setting, _ = afclaude_config.reserve_threshold_setting()
    P, _ = load_params()
    aim = afclaude_config.week_aim(w["resets_at"], now, ratio) if w.get("resets_at") is not None else None    # D-681
    d = next_run_core(w.get("percent"), w.get("resets_at"), now, ratio, fc, setting,
                      afclaude_config.last_mile_setting(), schedule.load(), decision,
                      s.get("percent"), s.get("resets_at"), P, active=active, deferred=deferred,
                      slot_next=slot_next, topup_at=topup_at, aim=aim)
    d["forecast_source"] = fsrc
    return d


def budget_text(d, weekly_pct=None):
    """The 'budget for this run' line of a continue message (the same number as the reason)."""
    if d.get("headroom") is None:
        return "budget unknown"
    where = (f"last stretch, up to {d['target']:g}%" if d.get("mode") == "last_mile" else
             f"one session window, up to {d['target']:.1f}%")
    now_txt = f"now {float(weekly_pct):.0f}%, " if weekly_pct is not None else ""
    sw = f" ≈ {d['headroom'] / (100.0 * d['ratio']):.1f} session windows" if d.get("ratio") else ""
    return f"budget for this run: about +{d['headroom']:.1f} weekly % ({now_txt}{where}){sw}"


# ------------------------------------------------------------------ forecast quality

def _r2(x):
    return round(x, 2) if _num(x) else None


def record_forecast(d, resets_at, path=None):
    """Log one window-start decision (the forecast from d["t0"], the decision time, to the
    reset) so forecast_errors() can score it later. forecast_user = the gate's whole forecast,
    forecast_other / forecast_design its parts (D-325; records of 29.10.-02.11., D-308: other use
    only, no forecast_design). until: the end the forecast ran to while a week goal is stored (D-681)."""
    if d.get("forecast") is None or d.get("t0") is None:
        return False
    rec = {"at": d["t0"].astimezone(UTC).isoformat(), "reset": _round_reset(resets_at).isoformat(),
           "w0": d["w0"], "forecast_user": round(d["forecast"], 2), "forecast_other": _r2(d.get("forecast_other")),
           "forecast_design": _r2(d.get("forecast_design")), "run_cost": _r2(d.get("run_cost")),
           "predicted_end": _r2(d.get("predicted_end")), "threshold": _r2(d.get("threshold")),
           "go": d.get("go"), "target": _r2(d.get("target")), "logged_at": datetime.now(UTC).isoformat()}
    if d.get("aim") is not None:
        rec["until"] = d["aim"].astimezone(UTC).isoformat()
    # the DB for the live path (a DB failure: the fallback file, §7.8), else a side file
    return telemetry.record("usage.forecast", json.dumps(rec), path or FORECAST_LOG, actor="runner:pacing")


def forecast_errors(rows, fires, now, path=None, runs=None):
    """Score the logged forecasts of closed weeks against the user's real use from the logged
    time to the reset, or to the week goal the forecast ran to (`until`, D-681)
    (runs: run_metrics rows for the AFClaude/user split, as the fit; default
    run_rows()): forecast_other vs the other use (other_intervals, D-308); an older record
    without it: forecast_user vs all use outside the runs (user_intervals).
    -> list of {at, forecast, actual, error} (error = forecast - actual)."""
    try:
        recs = [json.loads(x) for x in telemetry.lines(path or FORECAST_LOG) if x.strip()]
    except (OSError, ValueError):
        return []
    rows = sorted(rows, key=lambda r: _ts(r["at"]))
    runs = run_rows() if runs is None else runs
    iv_all, iv_other = user_intervals(rows, fires, runs), other_intervals(rows, fires, runs)
    out, seen = [], set()
    for r in recs:
        a, reset = _ts(r.get("at")), _ts(r.get("reset"))
        if not a or not reset or reset > now or (r["at"], r["reset"]) in seen:
            continue
        seen.add((r["at"], r["reset"]))
        end = _ts(r.get("until")) or reset
        fc, iv = ((r["forecast_other"], iv_other) if r.get("forecast_other") is not None
                  else (r["forecast_user"], iv_all))
        actual = sum(dw for t0, t1, dw in iv if t0 >= a and t1 <= end + timedelta(minutes=5))
        out.append({"at": r["at"], "forecast": fc, "actual": actual, "error": fc - actual})
    return out


# ------------------------------------------------------------------ model accuracy (for the UI)

MIN_BACKTEST_CLOSED = 7     # closed-horizon points (about a week of nights) before the error is "ok"


def forecast_backtest(rows, fires, now, sched=None, min_coverage=0.8, runs=None, params=None, periods=None):
    """Back-calculate the predictor's error from the usage data. At every past night
    session-window start t (the window start, + 5 h, ... inside the window) the profile fitted on
    the samples up to t (what the gate would have used: the closed cycles' rates and weekly
    budget, the use so far in this cycle; runs = run_metrics rows, default run_rows(); params and periods
    as fit_profile) forecasts the user's other use (forecast_user) until the weekly reset (for the
    open cycle: until now, a partial horizon); actual = the user's real other use over the same
    span (other_intervals: outside the runs, without the design chats, the definition the fit
    uses). The design chats the gate also adds (D-325) are scored beside it: design_predicted
    (forecast_design) vs design_actual (the cleaned measure, clean_design_intervals), and
    error_gate = the error of the sum. Spans the samples cover less than min_coverage are skipped.
    -> [{at, reset, end, closed, horizon_h, predicted, actual, error, design_predicted,
    design_actual, error_gate}], error = actual - predicted (> 0: the model under-predicted, the
    week ended higher)."""
    sched = sched or schedule.load()
    rows = sorted((r for r in rows or () if _ts(_dict(r).get("at"))), key=lambda r: _ts(r["at"]))
    cycles = sorted({c for c in (_round_reset(_weekly(r).get("resets_at")) for r in rows) if c is not None})
    params = predictor_params()[0] if params is None else params
    periods = afclaude_config.abnormal_periods() if periods is None else periods
    runs = run_rows() if runs is None else runs
    iv = other_intervals(rows, fires, runs)
    civ = clean_design_intervals(rows, fires, runs)
    step = timedelta(hours=SESSION_H)
    out = []
    for c in cycles:
        start, end = c - WEEK, min(c, now)
        if not any(_ts(r["at"]) <= start for r in rows) or fit_profile(
                [r for r in rows if _ts(r["at"]) <= start], fires, start, runs, params, periods)[0] is None:
            continue
        cyc_iv = [x for x in iv if x[0] >= start and x[1] <= c + timedelta(minutes=5)]
        for k, _ in schedule.session_slots(start - timedelta(microseconds=1), end, sched):
            if end - k >= step:
                span = [x for x in cyc_iv if x[0] >= k and x[1] <= end + timedelta(minutes=5)]
                hz = (end - k).total_seconds() / 3600
                if sum((x[1] - x[0]).total_seconds() for x in span) / 3600 >= min_coverage * hz:
                    rates = fit_profile([r for r in rows if _ts(r["at"]) <= k], fires, k, runs, params, periods)[0]
                    pred, act = forecast_user(rates, k, end), sum(x[2] for x in span)
                    dp = forecast_design(rates, k, end)
                    da = sum(d for t0, t1, d in civ if t0 >= k and t1 <= end + timedelta(minutes=5))
                    out.append({"at": k.astimezone(UTC).isoformat(), "reset": c.isoformat(),
                                "end": end.isoformat(), "closed": end == c, "horizon_h": round(hz, 1),
                                "predicted": pred, "actual": act, "error": act - pred,
                                "design_predicted": dp, "design_actual": da, "error_gate": act + da - pred - dp})
    return out


def error_stats(errs):
    """bias (mean error), sd, rmse, worst under-prediction, n of a forecast_backtest() list.
    status "ok" with >= MIN_BACKTEST_CLOSED closed-horizon points, else "preliminary" (or
    "insufficient_data" without any)."""
    e = [x["error"] for x in errs]
    n, closed = len(e), sum(1 for x in errs if x.get("closed"))
    out = {"n": n, "n_closed": closed, "bias": None, "sd": None, "rmse": None, "worst": None,
           "mean_horizon_h": None}
    if not n:
        return dict(out, status="insufficient_data",
                    note="no past decision point with a fitted forecast yet (needs a closed week before it)")
    mean = sum(e) / n
    out.update(bias=mean, rmse=(sum(x * x for x in e) / n) ** 0.5, worst=max(e),
               mean_horizon_h=sum(x["horizon_h"] for x in errs) / n,
               sd=(sum((x - mean) ** 2 for x in e) / (n - 1)) ** 0.5 if n >= 2 else None)
    if closed >= MIN_BACKTEST_CLOSED:
        return dict(out, status="ok", note="back-calculated at past night session-window starts")
    return dict(out, status="preliminary",
                note=f"only {closed} point(s) with a full horizon to the reset (< {MIN_BACKTEST_CLOSED}); "
                     f"the rest end at now; points of one week overlap (correlated)")


def _rnd(x, k=1):
    return round(x, k) if _num(x) else None


# The shown model error (D-684) is scored over the whole history, which takes about two minutes: the
# hourly usage-review job does it once a day (usage_review.refresh_model_error) and stores it in its
# state; everything that shows it only reads it. Display only: the gate uses no model error (D-141).
MODEL_ERROR_MAX_AGE = timedelta(days=3)


def score_model_error(now):
    """forecast_backtest() over all samples, the closed horizons only -> {"other": error_stats,
    "with_design": the same of the gate's sum (D-325)}; no closed week yet: "insufficient_data". Weeks that
    overlap an abnormal period don't count (D-693): left_out says how many and why. Raises on a failure."""
    import stage_eta
    rows, periods = _parse_rows(telemetry.lines(SAMPLES_FILE)), afclaude_config.abnormal_periods()
    bt = [x for x in forecast_backtest(rows, fire_times(), now, runs=run_rows(), periods=periods) if x["closed"]]
    weeks = sorted({_ts(x["reset"]) for x in bt})
    normal, why = stage_eta.normal_weeks([(c, c) for c in weeks], periods)
    bt = [x for x in bt if _ts(x["reset"]) in normal]
    left = {"left_out": f"{len(weeks) - len(normal)} week(s) left out, no measure of a normal week ({', '.join(why)})"} if why else {}
    return {"other": {**error_stats(bt), **left},
            "with_design": {**error_stats([dict(x, error=x["error_gate"]) for x in bt]), **left}}


def stored_model_error(now):
    """The stored score_model_error() -> (other, with_design), error_stats dicts with computed_at.
    status "unavailable" (never scored), "failed" (the last try did; older numbers stay, dated) or
    "stale" (older than MODEL_ERROR_MAX_AGE), each with a note that says so (D-235)."""
    empty = dict(error_stats([]), status="unavailable", computed_at=None)
    try:
        rec = (runner_state.read_json(os.path.join(DATA_DIR, "usage_review_state.json")) or {}).get("model_error")
    except FileNotFoundError:
        rec = None
    except (OSError, ValueError) as e:
        empty.update(status="failed", note=f"the stored model error can't be read ({type(e).__name__})")
        return empty, dict(empty)
    rec = rec or {}
    at = _ts(rec.get("computed_at"))
    me, mg = (dict(rec.get(k) or empty, computed_at=rec.get("computed_at")) for k in ("other", "with_design"))
    day = lambda t: t.astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")   # noqa: E731
    if rec.get("error"):
        status = "failed"
        note = f"scoring it failed ({rec['error']}); " + (f"the numbers are from {day(at)}" if at else "no numbers yet")
    elif not at:
        status, note = "unavailable", "not scored yet (the hourly usage-review job does it once a day)"
    elif now - at > MODEL_ERROR_MAX_AGE:
        status, note = "stale", f"out of date: last scored {day(at)}, more than {MODEL_ERROR_MAX_AGE.days} days ago"
    else:
        return me, mg
    me.update(status=status, note=note)
    return me, dict(mg, status=status, note=note)


def threshold_info(rows=None, fires=None, now=None, decision=None, runs=None):
    """Everything the threshold setting shows, computed in code: the session/weekly ratio +- its
    spread per session window, the full-session weekly cost +- its uncertainty, the predictor's
    back-calculated error (the stored one, stored_model_error), the uncertainty of the predicted week end, the
    dynamic default threshold (one session window left) and the active threshold and its source.
    decision = a decide() dict to add the current gate numbers ("now")."""
    now = now or datetime.now(UTC)
    live = rows is None         # the shown forecast is then the gate's own: profile(None) = fit_rows()
    if rows is None:
        try:
            rows = tail_rows(max_bytes=LONG_BYTES)
        except Exception:   # noqa: BLE001
            rows = []
    fires = fire_times() if fires is None else fires
    runs = run_rows() if runs is None else runs
    rs = ratio_stats(rows)
    ratio = rs["value"]
    cost = full_session_cost(ratio)
    intr, se, spread = rs["intrinsic_stdev"], rs["se"], rs["weighted_stdev"]
    cost_sd = 100.0 * ((intr or 0.0) ** 2 + (se or 0.0) ** 2) ** 0.5 if intr is not None or se is not None else None
    me, mg = stored_model_error(now)   # read only: never scored in a page, a tick or --decide
    try:
        logged = [x["actual"] - x["forecast"] for x in forecast_errors(rows, fires, now, runs=runs)]
    except Exception:   # noqa: BLE001
        logged = []
    rates, fsrc = profile(None if live else rows, now, fires, runs)
    setting, tsrc = afclaude_config.reserve_threshold_setting()
    dyn = dynamic_threshold(ratio)
    active = dyn if setting == "auto" else float(setting)
    goal = afclaude_config.week_goal()          # D-681: the reserve lowers the threshold until the reset
    aim = goal and week_goal.resolve(goal, goal.cycle_reset, now, ratio, afclaude_config.last_stretch_target())
    if aim and aim.active:
        active = max(active - aim.reserve_pct, 0.0)
    # the predicted end's spread: the whole forecast's error (other use + design chats) and the run's cost;
    # shown only, the gate keeps no margin (D-141)
    current = me["status"] in ("ok", "preliminary")   # an old or failed score gives no spread
    end_sd = ((mg["sd"] ** 2 + cost_sd ** 2) ** 0.5
              if current and mg["sd"] is not None and cost_sd is not None else None)
    out = {
        "ratio": {"value": _rnd(ratio, 4), "source": rs["source"], "kind": rs["kind"], "n": rs["n"],
                  "spread": _rnd(spread, 4), "stdev": _rnd(rs["stdev"], 4),
                  "intrinsic_stdev": _rnd(intr, 4), "se": _rnd(se, 4), "rounding_sd": _rnd(rs["rounding_sd"], 4),
                  "p10": _rnd(rs["p10"], 4), "p90": _rnd(rs["p90"], 4)},
        "full_session_cost": {"value": _rnd(cost), "sd": _rnd(cost_sd), "spread": _rnd(100 * spread if spread is not None else None),
                              "se": _rnd(100 * se if se is not None else None),
                              "note": "weekly % of one full session window = 100 x ratio; sd = per-session "
                                      "variation without integer-rounding noise (intrinsic) and the estimate's se"},
        "model_error": {**{k: _rnd(v) if isinstance(v, float) else v for k, v in me.items()},
                        "sign": "actual - predicted other user use (outside AFClaude's runs and design "
                                "chats) until the reset (> 0: under-predicted)",
                        "with_design": {k: _rnd(mg[k]) for k in ("bias", "sd", "rmse", "worst")},
                        "logged": {"n": len(logged), "bias": _rnd(sum(logged) / len(logged)) if logged else None}},
        "predicted_end_sd": _rnd(end_sd),
        # the gate's forecast per week (D-325): the user's other use (the rate profile) + the owner's
        # design chats (the cleaned measure, a flat weekly amount; booked = before cleaning)
        "forecast": {"source": fsrc, "other_week": _rnd(sum(rates)) if rates is not None else None,
                     "design_week": _rnd(rates.design_week) if rates is not None else None,
                     "design_booked_week": _rnd(rates.design_booked_week) if rates is not None else None,
                     "design_weeks": rates.design_weeks if rates is not None else 0,
                     "weeks_note": rates.weeks_note if rates is not None else ""},
        "threshold": {"active": _rnd(active), "source": "dynamic" if setting == "auto" else tsrc,
                      "dynamic_default": _rnd(dyn), "dynamic_default_sd": _rnd(cost_sd),
                      "override": None if setting == "auto" else float(setting),
                      "range": list(THRESHOLD_RANGE)},
    }
    if aim and aim.active:
        out["threshold"].update(reserve=_rnd(aim.reserve_pct), top=_rnd(aim.top), phase=aim.phase)
    if decision is not None:
        pe, thr = decision.get("predicted_end"), decision.get("threshold")
        out["now"] = {"mode": decision.get("mode"), "go": decision.get("go"),
                      "predicted_end": _rnd(pe), "threshold": _rnd(thr), "run_cost": _rnd(decision.get("run_cost")),
                      "forecast_user": _rnd(decision.get("forecast")),
                      "forecast_other": _rnd(decision.get("forecast_other")),
                      "forecast_design": _rnd(decision.get("forecast_design")),
                      "slack": _rnd(thr - pe) if _num(pe) and _num(thr) else None,
                      "slack_in_sd": _rnd((thr - pe) / end_sd, 2) if _num(pe) and _num(thr) and end_sd else None}
    return out


def threshold_lines(ti):
    """threshold_info() as a few text lines (keepalive.py --decide, python3 pacing.py)."""
    r, c, m, t = ti["ratio"], ti["full_session_cost"], ti["model_error"], ti["threshold"]
    f = ti.get("forecast") or {}
    w = m.get("with_design") or {}
    pm = lambda x: f" ± {x:g}" if x is not None else ""   # noqa: E731
    out = [f"ratio {r['value']:g}{pm(r['spread'])} (spread over {r['n']} session windows; {r['source']})",
           f"full session window = {c['value']:g}{pm(c['sd'])} weekly %",
           (f"model error ({m['status']}): bias {m['bias']:+g}, sd {m['sd'] if m['sd'] is not None else '?'}, "
            f"rmse {m['rmse']:g}, worst {m['worst']:+g} weekly %, n={m['n']} ({m['n_closed']} to the reset), "
            f"actual - predicted other user use"
            + (f"; with your design chats (D-325): bias {w['bias']:+g}, sd {w['sd'] if w['sd'] is not None else '?'}, "
               f"worst {w['worst']:+g}" if w.get("bias") is not None else "")
            + (f"; {m['note']}" if m["status"] in ("stale", "failed") else "")
            if m["n"] else f"model error: {m['note']}")
           + (f"; {m['left_out']}" if m.get("left_out") else ""),
           f"predicted week end ± {ti['predicted_end_sd']:g} weekly %" if ti["predicted_end_sd"] is not None
           else "predicted week end ± ? (too little data)",
           (f"forecast per week: other user use {f['other_week']:g}% + your design chats {f['design_week']:g}% "
            f"(cleaned, D-325; booked {f['design_booked_week']:g}%; mean of {f['design_weeks']} week(s)); the "
            f"gate adds both, the chats with the runs started in them (D-417), design chats already used count as "
            f"AFClaude's usage (D-308)" + (f"; {f['weeks_note']}" if f.get("weeks_note") else "")
            if f.get("other_week") is not None else f"forecast: {f.get('source')}"),
           f"threshold {t['active']:g}% ({t['source']}; dynamic default {t['dynamic_default']:g}%"
           f"{pm(t['dynamic_default_sd'])} = one session window left)"]
    if t.get("reserve"):
        out[-1] += f", lowered by the {t['reserve']:g}% kept free until the weekly reset (D-682)"
    n = ti.get("now")
    if n and n.get("predicted_end") is not None:
        out.append(f"now: predicted end {n['predicted_end']:g}% vs threshold {n['threshold']:g}% "
                   f"(slack {n['slack']:+g}%" + (f", {n['slack_in_sd']:+g} sd" if n.get("slack_in_sd") is not None
                                                 else "") + ")"
                   + (f"; until the {'goal' if t.get('phase') == 'before' else 'reset'}: other user use {n['forecast_other']:g}%"
                      if n.get("forecast_other") is not None else "")
                   + (f" + your design chats {n['forecast_design']:g}%"
                      if n.get("forecast_design") is not None else ""))
    return out


def budget_decision(usage, now):
    d = decide(usage, now)
    return d["go"], d["reason"]


def budget_headroom(usage, now):
    d = decide(usage, now)
    return d["headroom"], budget_text(d, ((usage or {}).get("weekly") or {}).get("percent"))


if __name__ == "__main__":     # quick look: python3 pacing.py
    import keepalive
    _now = datetime.now(UTC)
    _u = keepalive.read_usage_cache()
    _d = decide(_u, _now)
    print(load_params()[1], "| minutes since user:", minutes_since_user(_now), "| ratio:", ratio_info())
    print(_d["go"], _d["reason"])
    print(budget_text(_d, ((_u or {}).get("weekly") or {}).get("percent")))
    print("\n".join(threshold_lines(threshold_info(now=_now, decision=_d))))
