"""Fill-up runs (owner decision D-212): use the last percentages of an AFClaude session window.

The task-manager stops cleanly at the session_stop_pct setting (default 95%, D-014), so a run
leaves the rest of its session window unused. D-212 (owner, verbatim): "While stopping at 95 was a
rule, i think, from the session fill time and session to week ratio, dynamically calculate time it
takes to fill the last percentages (wether set to 95 or 90 or whatever). Then do a fillup run at
t = reset - calculated_time*factor. Set factor default to 110%, but keep editable and allow option
to disable".

As implemented ("reset" = the SESSION reset of the session window the run used):
    remaining  = 100 - session % (after the run ended early)
    rate       = median session-%/h of the recent runs (run_metrics, data/afclaude_runs.jsonl),
                 else DEFAULT_RATE
    time       = remaining / rate
    start      = session reset - time x fillup_factor (default 1.10)
    weekly cost = remaining x the session-to-week ratio (pacing.ratio_info / limit_ratio)
The keep-alive watcher plans and fires it once per session window (dedup key fillup-<reset>).
D-202 says runs begin only at session-window starts: the fill-up is the owner's explicit
exception (D-212); it continues a run's own session window, it never opens a new one.

Not when: fillup_enabled is false; automation_paused; the run reached the session limit (D-204);
the reset is outside the night window and not in the last stretch; the next session-window start
fires (its planned time, D-274: keepalive.planned_next_start) strictly before the reset by more
than the fill-up duration (that start would itself use this same session window, so a separate
fill-up is unneeded) -- a start at or after the reset opens a
NEW session window and does not excuse the fill-up (D-219); the weekly cost exceeds what is left
of the run's budget; the owner is active (D-018: wait for idle, but never past the reset); too
close to the reset.

decide() is pure; keepalive.fillup_pass() gathers its inputs and fires through handle_fire.

Run timing (D-274/D-275), the same rate model for the normal runs. D-274 (owner, verbatim): "Change
it so normal windows alao start at about windowend-filluptim*1.5 or similar and make it explicit to
not stop until an hour of next window, if immediately after, so no context reread if 2 runs in same
night". The gate (D-141) still decides WHETHER a session window runs; run_start() decides WHEN:
    remaining  = the session % the run can use before the session window's end: 100 - session % of
                 a live session window that lasts to that end, else 100 (a fresh one opens with the
                 run), at most the run's weekly budget / the session-to-week ratio
    rate       = start_rate: the busy fill rate, else (no run of an hour measured yet) fill_rate
    start      = window end - remaining / rate x run_start_factor (default 1.5), not before the
                 session-window start or now (factor 0: at the session-window start, as before)
chained() says whether the next start follows a run immediately (D-274's "2 runs in same night"):
it is due within CHAIN_GAP of the run's end and the session window the run uses resets by then, so
the run is told to keep going about an hour into it (the prompt cache stays warm) and that start
continues the run at once instead of starting late (keepalive.run_timing).

Last-stretch pace (D-389, owner: "pace ursepd correctly to reach 99% just b4 weekly reset"):
last_stretch_pace() turns the weekly % still to fill (the week target - weekly %) and the time to
the weekly reset - PACE_AIM_BEFORE into weekly %/h, and compares it with a typical past run (the
same median rate x the session-to-week ratio); keepalive.last_stretch_pace_text words it for the
continue message and --decide, and the task-manager throttles its worker load by it.

The busy fill rate (busy_rate) answers another question than fill_rate: how fast a window fills while many
workers run. fill_rate takes whole runs, with their pauses and the pacing that spreads a run over its window on
purpose (D-309); busy_rate takes each run's best 60 minutes (best_hour). The dashboard shows it, and run_start
times the normal runs by it (start_rate; the owner, 25.12.: "Definitely start later"). The fill-up and the last
stretch's pace keep fill_rate: the few % of a fill-up are one short stretch that begins with the context's re-read,
and last_stretch_pace compares with a typical whole run.
"""
from __future__ import annotations

import re
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

import chat_run

UTC = timezone.utc
DEFAULT_RATE = 60.0                     # session-%/h without run data
RECENT_RUNS = 10                        # the rate is the median over this many recent runs with a rate
BUSY_SPAN = 60.0                        # best_hour: minutes of a run's busiest stretch
BUSY_MIN_SPAN = 50.0                    # a stretch this long still counts, at its own length: a run that starts an hour
#                                         before its window's end has its last reading a few minutes short of the hour
BUSY_READINGS = 4                       # readings in those minutes: the sampler's alone (every 15 min) are enough,
#                                         fewer (a hole in the readings) could be one jump of the whole-% meter
BUSY_MIN_RISE = 1.0                     # session-%/h: below it the run used nothing measurable (run_metrics.MIN_DELTA)
MIN_LEFT = timedelta(minutes=1)         # no fill-up this close to the reset (a 3% fill-up starts ~3 min before)
MIN_REMAINING = 1.0                     # session % worth a fill-up
BUDGET_SLACK = 1.0                      # weekly % (the weekly meter is an integer)
FIRE_SLACK = timedelta(minutes=5)       # a run fired this long before the window opened still used it
SESSION_LENGTH = timedelta(hours=5)     # afclaude_config.SESSION_LENGTH
RUN_RESULTS = ("continued-in-place", "no-reply-within-timeout")   # keepalive.RUN_RESULTS
KEY_PREFIX = "fillup-"
TEST_PREFIX = "fillup-test-"
CHAIN_GAP = timedelta(minutes=15)       # D-274: a start this close to a run's end follows it immediately
CACHE_HOUR = timedelta(hours=1)         # the prompt cache's lifetime: a chained run goes on this long
# D-389: the last stretch aims to reach the week target this long before the weekly reset: the
# task-manager steers by the pace watch's lines (D-698) on a whole-% weekly meter, and the work in flight after its last
# check still lands; 15 min absorbs that without missing the target, and is "just before" the reset
PACE_AIM_BEFORE = timedelta(minutes=15)
SESSION_RESERVE = 5.0                   # D-309: session % kept for the task-manager's keep-warm turns
_BUDGET_RE = re.compile(r"budget for this run \+?(?:about \+)?([\d.]+)")


def _ts(x: Any) -> Optional[datetime]:
    if isinstance(x, datetime):
        return x
    if not isinstance(x, str) or not x:
        return None
    try:
        t = datetime.fromisoformat(x.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _num(x: Any) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def round_reset(t: datetime) -> datetime:
    """resets_at jitters by milliseconds between fetches: round to the minute."""
    r = t.astimezone(UTC) + timedelta(seconds=30)
    return r.replace(second=0, microsecond=0)


def key(reset: datetime) -> str:
    """Dedup key: one fill-up per session window (per session reset)."""
    return KEY_PREFIX + round_reset(reset).isoformat()


def test_key(reset: datetime) -> str:
    return TEST_PREFIX + round_reset(reset).isoformat()


def fill_rate(rows: Sequence[Any], n: int = RECENT_RUNS) -> tuple[float, str]:
    """-> (session-%/h, source): the median rate of the last n runs that have one, else DEFAULT_RATE. The
    runs started in chat don't count (docs/chat_run_plan.md step 3): the owner's orders set how much works
    at once, and this rate also times the fill-up and paces the last stretch. A
    sprint's runs don't either (D-403, sprint plan §3.7: not a night run's pace)."""
    rated = [r for r in rows if isinstance(r, dict) and not chat_run.is_chat(r) and r.get("kind") != "sprint"
             and (_num(r.get("rate_pct_per_h")) or 0) > 0]
    rated.sort(key=lambda r: str(r.get("start") or ""))
    rates = [float(r["rate_pct_per_h"]) for r in rated[-n:]]
    if not rates:
        return DEFAULT_RATE, f"default {DEFAULT_RATE:g} %/h (no measured runs)"
    return float(statistics.median(rates)), f"median of the last {len(rates)} runs"


def _stretches(row: Mapping[str, Any]) -> list[list[tuple[float, float]]]:
    """A run row's readings as [(minutes since its start, session %)], cut into stretches the session % only rises
    in: its start value and trajectory, then each part of the work that went on after its end ("resumed",
    run_metrics.resumed_work). A drop is a new session window or a reset meter; broken entries are left out."""
    start, resumed = _num(row.get("session_start_pct")), row.get("resumed")
    parts: list[Any] = [row.get("trajectory"), *(resumed if isinstance(resumed, list) else [])]
    out: list[list[tuple[float, float]]] = []
    for i, part in enumerate(parts):
        pts = [(0.0, start)] if i == 0 and start is not None else []
        for x in part if isinstance(part, list) else []:
            t, pct = (_num(x[0]), _num(x[1])) if isinstance(x, (list, tuple)) and len(x) >= 2 else (None, None)
            if t is not None and pct is not None and t >= 0:
                pts.append((t, pct))
        cur: list[tuple[float, float]] = []
        for p in sorted(pts, key=lambda p: p[0]):
            if cur and p[1] < cur[-1][1]:
                out.append(cur)
                cur = []
            cur.append(p)
        if cur:
            out.append(cur)
    return out


def _pct_at(pts: Sequence[tuple[float, float]], t: float) -> float:
    """The session % at minute t of a stretch, linear between its readings."""
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t <= t1:
            return p1 if t1 <= t0 else p0 + (p1 - p0) * max(t - t0, 0.0) / (t1 - t0)
    return pts[-1][1]


def best_hour(row: Mapping[str, Any]) -> Optional[float]:
    """The session-%/h of a run's best BUSY_SPAN minutes inside one stretch, or None: the run is too short
    (BUSY_MIN_SPAN) or has too few readings (BUSY_READINGS). The best window starts or ends at a reading, as the
    session % runs straight between them."""
    best: Optional[float] = None
    for pts in _stretches(row):
        first, last = pts[0][0], pts[-1][0]
        span = min(BUSY_SPAN, last - first)
        if span < BUSY_MIN_SPAN:
            continue
        for lo in {x for t, _ in pts for x in (t, t - span)}:
            lo = min(max(lo, first), last - span)
            if sum(lo - 1e-6 <= t <= lo + span + 1e-6 for t, _ in pts) >= BUSY_READINGS:
                rate = (_pct_at(pts, lo + span) - _pct_at(pts, lo)) * 60 / span
                best = rate if best is None else max(best, rate)
    return best


def busy_rate(rows: Sequence[Any], n: int = RECENT_RUNS) -> tuple[Optional[float], int]:
    """-> (session-%/h, runs): how fast a session window fills while many workers run: the median of the best hours of
    the last n runs that have one, None without any. Runs started in chat count (D-417); a sprint's don't
    (D-403, as in fill_rate), nor does a run that is still going."""
    best: list[float] = []
    for r in sorted((r for r in rows if isinstance(r, dict) and r.get("kind") != "sprint" and not r.get("ongoing")),
                    key=lambda r: _ts(r.get("start")) or datetime.min.replace(tzinfo=UTC), reverse=True):
        rate = best_hour(r)
        if rate is not None and rate >= BUSY_MIN_RISE:
            best.append(rate)
            if len(best) == n:
                break
    return (float(statistics.median(best)) if best else None), len(best)


def start_rate(rows: Sequence[Any]) -> tuple[float, str]:
    """-> (session-%/h, source) for run_start: busy_rate, else fill_rate. A run paced over its window (D-309)
    measures the pacing, not how fast it could fill: with fill_rate, x 1.5 was longer than the window and no run
    ever started late (D-274)."""
    busy, n = busy_rate(rows)
    return fill_rate(rows) if busy is None else (busy, f"busiest hour, median of the last {n} runs")


def fill_time(remaining: float, rate: float) -> timedelta:
    return timedelta(hours=max(remaining, 0.0) / rate) if rate > 0 else timedelta(0)


def start_time(reset: datetime, remaining: float, rate: float, factor: float) -> datetime:
    """THE formula (D-212): reset - remaining / rate x factor."""
    return reset - fill_time(remaining, rate) * factor


def run_budget(rec: Mapping[str, Any]) -> Optional[float]:
    """The weekly % the run was granted: the fire record's budget_pct, else parsed from its reason."""
    b = _num(rec.get("budget_pct"))
    if b is not None:
        return b
    m = _BUDGET_RE.search(str(rec.get("reason") or ""))
    return float(m.group(1)) if m else None


def window_run(handled: Mapping[str, Any], reset: datetime,
               length: timedelta = SESSION_LENGTH) -> Optional[tuple[str, dict[str, Any]]]:
    """The latest run (a real fire, not a fill-up, or one started in chat, D-417) inside the session window
    that resets at `reset`. A chat run was granted no budget: decide() takes the current headroom."""
    best: Optional[tuple[str, dict[str, Any]]] = None
    best_at: Optional[datetime] = None
    for k, rec in handled.items():
        if (not isinstance(rec, dict) or k.startswith(KEY_PREFIX) or rec.get("result") not in RUN_RESULTS):
            continue
        at = _ts(rec.get("at"))
        if at is None or not reset - length - FIRE_SLACK <= at < reset:
            continue
        if best_at is None or at > best_at:
            best, best_at = (k, rec), at
    return best


def _weekly_at_fire(rec: Mapping[str, Any]) -> Optional[float]:
    u = rec.get("usage")
    if not isinstance(u, dict) or not isinstance(u.get("weekly"), dict):
        return None
    return _num(u["weekly"].get("percent"))


def plan(reset: datetime, session_pct: float, rows: Sequence[Any], factor: float, ratio: float) -> dict[str, Any]:
    """The numbers of a fill-up (pure): remaining, rate, time, start, weekly cost."""
    remaining = max(100.0 - session_pct, 0.0)
    rate, src = fill_rate(rows)
    t = fill_time(remaining, rate)
    return {"reset": reset, "remaining": remaining, "rate": rate, "rate_src": src, "factor": factor,
            "time_min": t.total_seconds() / 60, "start": reset - t * factor, "ratio": ratio,
            "cost": remaining * ratio}


def decide(*, now: datetime, session_pct: Optional[float], session_reset: Optional[datetime],
           weekly_pct: Optional[float], handled: Mapping[str, Any], rows: Sequence[Any], ratio: float,
           enabled: bool, factor: float, paused: bool, run_active: bool, limit_hit: bool,
           in_night: bool, in_last_stretch: bool, next_start: Optional[datetime],
           user_active: bool, user_recheck: Optional[datetime],
           budget_fallback: Callable[[], Optional[float]],
           week_target: Optional[float] = None, week_cap: Optional[float] = None) -> dict[str, Any]:
    """The fill-up decision for the current session window (pure). week_target: in the last
    stretch, the weekly % it fills to (D-368, last_stretch_target_pct): the fill-up's weekly cost
    must also fit below it. week_cap: the weekly % no fill-up may pass, at night either (a stored week goal's top,
    so that its reserve stays free, D-682, D-683). -> dict status (off | none | skip | wait | hold | done | fire), reason,
    key, recheck_at and the plan numbers (plan())."""
    if not enabled:
        return {"status": "off", "reason": "fillup_enabled is off"}
    if session_reset is None or session_reset <= now or session_pct is None:
        return {"status": "none", "reason": "no live session window"}
    k = key(session_reset)
    if k in handled:
        return {"status": "done", "key": k, "reason": "this session window's fill-up was already handled"}
    run = window_run(handled, session_reset)
    if run is None:
        return {"status": "none", "key": k, "reason": "no AFClaude run in this session window"}
    out: dict[str, Any] = {"key": k, "run": run[0], **plan(session_reset, session_pct, rows, factor, ratio)}

    def res(status: str, reason: str, recheck: Optional[datetime] = None) -> dict[str, Any]:
        return dict(out, status=status, reason=reason, recheck_at=recheck)
    if limit_hit or session_pct >= 100:
        return res("skip", "the run reached the session limit (D-204: nothing continues after it)")
    if not in_night and not in_last_stretch:
        return res("skip", "the session reset is outside the night window and not in the last stretch")
    if out["remaining"] < MIN_REMAINING:
        return res("skip", f"only {out['remaining']:.0f}% left in this session window")
    if next_start is not None and next_start < session_reset:
        duration = timedelta(minutes=out["time_min"])
        if session_reset - next_start > duration:
            # that start happens early enough in THIS window that it would use up the
            # remaining % itself; a start at/after the reset opens a new window instead
            # and never excuses the fill-up (D-219).
            return res("skip", f"the session-window start at {next_start.isoformat()} continues this window anyway")
    budget = run_budget(run[1])
    w0 = _weekly_at_fire(run[1])
    spent = (weekly_pct - w0) if budget is not None and weekly_pct is not None and w0 is not None else 0.0
    if budget is None:
        budget, spent = budget_fallback(), 0.0
    out.update(budget=budget, spent=spent)
    if budget is None or out["cost"] > budget - spent + BUDGET_SLACK:
        return res("skip", f"weekly cost {out['cost']:.1f}% exceeds what is left of the run's budget "
                           f"({'unknown' if budget is None else f'{budget - spent:.1f}%'})")
    if in_last_stretch and week_target is not None and weekly_pct is not None \
            and out["cost"] > week_target - weekly_pct + BUDGET_SLACK:
        return res("skip", f"weekly cost {out['cost']:.1f}% exceeds what is left to the week target "
                           f"{week_target:g}% ({week_target - weekly_pct:.1f}%, D-368)")
    if week_cap is not None and weekly_pct is not None and out["cost"] > week_cap - weekly_pct:
        return res("skip", f"weekly cost {out['cost']:.1f}% exceeds what is left to the week goal's {week_cap:g}% "
                           f"({week_cap - weekly_pct:.1f}%, D-683)")
    if run_active:
        return res("wait", "the run is still going", now + timedelta(minutes=1))
    if now < out["start"]:
        return res("wait", "planned", out["start"])
    if session_reset - now < MIN_LEFT:
        return res("skip", "too close to the session reset")
    if paused:
        return res("hold", "automation_paused", now + timedelta(minutes=1))
    if user_active:
        if user_recheck is not None and user_recheck < session_reset - MIN_LEFT:
            return res("hold", "the owner is active (D-018 yield)", user_recheck)
        return res("skip", "the owner is active and idle only after the reset (D-018: not postponed past it)")
    return res("fire", "due")


def decide_test(*, now: datetime, test: Mapping[str, Any], handled: Mapping[str, Any],
                paused: bool) -> dict[str, Any]:
    """The --plan-fillup-test entry (owner live test): fire at its start, bypassing the run /
    window / budget conditions; still dedup, automation_paused (and in the caller db_paused,
    preflight). -> dict status (wait | hold | done | expired | fire)."""
    k = str(test.get("key") or "")
    start, reset = _ts(test.get("start")), _ts(test.get("reset"))
    base = {"key": k, "start": start, "reset": reset, "remaining": test.get("remaining"), "test": True}
    if not k or start is None or reset is None:
        return dict(base, status="expired", reason="broken test entry")
    if k in handled:
        return dict(base, status="done", reason="test fill-up already handled")
    if now >= reset:
        return dict(base, status="expired", reason="the session reset has passed")
    if now < start:
        return dict(base, status="wait", reason="planned (TEST)", recheck_at=start)
    if paused:
        return dict(base, status="hold", reason="automation_paused", recheck_at=now + timedelta(minutes=1))
    return dict(base, status="fire", reason="due (TEST)")


def run_start(*, now: datetime, window_start: datetime, window_end: datetime, session_pct: Optional[float],
              session_reset: Optional[datetime], rows: Sequence[Any], factor: float, ratio: Optional[float],
              headroom: Optional[float]) -> dict[str, Any]:
    """D-274 (pure): when a normal run starts in the session window [window_start, window_end):
    window_end - remaining / rate x factor, not before window_start or now. -> dict start, end,
    remaining, rate, rate_src, time_min, factor, src (where `remaining` comes from), resets_inside
    (a live session window resets inside this one, before window_end - CHAIN_GAP: a chained start
    would only find its rest) and reason (one line for the log / progress note)."""
    live = session_reset is not None and session_pct is not None and session_reset > now
    resets_inside = bool(live and session_reset is not None and session_reset < window_end - CHAIN_GAP)
    if live and not resets_inside:
        remaining, src = max(100.0 - float(session_pct or 0.0), 0.0), "left of the live session window"
    else:
        remaining, src = 100.0, "a fresh session window"
    if headroom is not None and ratio and ratio > 0 and headroom / ratio < remaining:
        remaining, src = max(headroom / ratio, 0.0), "the run's weekly budget"
    rate, rate_src = start_rate(rows)
    t = fill_time(remaining, rate)
    start = max(window_end - t * factor, window_start, now) if factor > 0 else max(window_start, now)
    return {"start": start, "end": window_end, "remaining": remaining, "src": src, "rate": rate,
            "rate_src": rate_src, "time_min": t.total_seconds() / 60, "factor": factor,
            "resets_inside": resets_inside,
            "reason": (f"~{remaining:.0f}% ({src}) at {rate:.1f} %/h ({rate_src}) = {t.total_seconds() / 60:.0f} min"
                       f" x {factor:g} before the session window's end")}


def last_stretch_pace(*, now: datetime, weekly_pct: Optional[float], weekly_reset: Optional[datetime],
                      target: float, ratio: float, rows: Sequence[Any], session_pct: Optional[float] = None,
                      session_reset: Optional[datetime] = None) -> dict[str, Any]:
    """D-389 (pure): the pace of the last stretch, so the week reaches its target (D-368) just
    before the weekly reset: fill = target - weekly %, aim = the reset - PACE_AIM_BEFORE, pace =
    fill / the hours to the aim (weekly %/h). load = pace / a typical past run's weekly %/h
    (fill_rate's median session-%/h x the session-to-week ratio). state: "pace", "reached" (the
    week is at the target), "late" (the aim has passed, the target not reached: full load), or
    "unknown" (no weekly reading). session_short: the live session window can't hold the pace up
    to its own reset or the aim without going past 100 - SESSION_RESERVE (D-204/D-309)."""
    rate, rate_src = fill_rate(rows)
    run_weekly = rate * ratio
    p: dict[str, Any] = {"state": "unknown", "target": float(target), "weekly_pct": weekly_pct,
                         "reset": weekly_reset, "aim": None, "fill": None, "hours": None, "pace": None,
                         "run_rate": rate, "rate_src": rate_src, "ratio": ratio, "run_weekly": run_weekly,
                         "load": None, "session_short": False}
    if weekly_pct is None or weekly_reset is None:
        return p
    fill = max(float(target) - float(weekly_pct), 0.0)
    aim = weekly_reset - PACE_AIM_BEFORE
    hours = (aim - now).total_seconds() / 3600
    p.update(aim=aim, fill=fill, hours=hours)
    if fill <= 0:
        return dict(p, state="reached", pace=0.0, load=0.0)
    if hours <= 0:
        return dict(p, state="late")
    pace = fill / hours
    p.update(state="pace", pace=pace, load=pace / run_weekly if run_weekly > 0 else None)
    if session_pct is not None and session_reset is not None and session_reset > now and ratio > 0:
        until = (min(session_reset, aim) - now).total_seconds() / 3600
        p["session_short"] = float(session_pct) + pace / ratio * until > 100.0 - SESSION_RESERVE
    return p


def chained(*, run_end: datetime, claude_reset: datetime, next_start: Optional[datetime]) -> bool:
    """D-274 (pure): the next start follows the run that ends at run_end immediately: it is due
    within CHAIN_GAP of that end, and the session window the run uses (resetting at claude_reset)
    resets by then, so that start gets a fresh session window and continues the run at once."""
    return (next_start is not None and abs(next_start - run_end) <= CHAIN_GAP
            and claude_reset <= next_start + CHAIN_GAP)
