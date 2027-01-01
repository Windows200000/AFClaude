#!/usr/bin/env python3
"""The newest usable Claude model of each class (D-408, D-410): the one place that knows it.

    "Use the .6 models from now on and always automatically use higher .x models automatically." (D-408)
    "Y.x Jump is okay too, just not to a new class if models" (D-410)

A class (family) is opus, sonnet or haiku; AFClaude never moves from one to another and never adopts a class
it does not know. Within a class the newest version is the higher of SEED (what this code was built with) and
the one a check adopted, stored in the DB (runner state "models"). Versions compare as numbers, and an id
without a minor is x.0 (claude-opus-5 < claude-opus-5-5 < claude-opus-6).

Users: manager_launch.py (the task-manager's default and every project's own model setting), through it
keepalive.launch_for (every launch, the usage review's too, and what `opus` / `sonnet` mean inside the session, so its
subagents use the newest versions as well: `aliases`). The Haiku calls keep the alias `haiku`, which moves with Claude
Code itself.

The check (`check`, once a day inside the runner's `host_check` job) asks each class for its next versions with
one minimal real call each (keepalive.POKE_ARGV with the model's full id): the next minor and the next major every
time, the other minors of both majors in turn (all of them within a week, `candidates`). A version exists only when
the call succeeded and its own `modelUsage` has output of that model; "not found" changes nothing (it costs nothing
either); anything else (a usage limit, the login, a timeout, an overload) is unknown and is asked again sooner. The
newer models sessions were answered by in the last days (the sampler's rows) are asked about in the same check, the
highest version of a class first. An installed host kit older than version 14 allows only `--model haiku` and refuses the call: then a
model seen in real answers is adopted on that evidence alone, and nothing else can be found. An adoption posts one
notice for the owner. A check never alerts and never pauses anything (its problems are lines in the job's log);
after TROUBLE_AFTER without one usable answer the owner gets one notice (a refusing kit does not count).

`forget` is the way back from an adopted version that was withdrawn or does not work (the audited action
models.forget): the class returns to the version before it, and that id is never adopted again. A project setting
that names a forgotten version runs on the newest one too (`lift`).

    python3 models.py          the newest models, their prices' source, the last check
    python3 models.py check    run the check now
    python3 models.py forget CLASS   back to the version before the adopted one, for good
"""
from __future__ import annotations

import importlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import claude_auth  # noqa: E402
import store

FAMILIES = ("opus", "sonnet", "haiku")
SEED = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5"}
# two digits at most: a dated id (claude-haiku-4-5-20251001) is no version of its own
MODEL_ID = re.compile(r"claude-(opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?")

COMPONENT = "models"               # runner state: newest {class: {model, at, how, noticed, before}}, forgotten {id: {at, by}},
                                   # check {at, next_at, n, pos {class: n}, results}, trouble {since, why} | None
ACTOR = "runner:models"
CHECK_EVERY = timedelta(hours=24)
RETRY_AFTER = timedelta(hours=6)   # after a check with an unknown answer
SEEN_WINDOW = timedelta(days=3)    # how far back the sampler's rows are read for models that answered
CALL_TIMEOUT = 60.0
CHECK_BUDGET = 120.0               # seconds of one whole check (runner_jobs.TICK_CONSTANTS)
SOURCE = "models:adopted:"         # + the model: the notice's dedupe key
TROUBLE_AFTER = timedelta(days=7)  # without a usable answer: one notice for the owner
TROUBLE_SOURCE = "models:trouble:"  # + when it began
TURNS = 3                          # candidates per class and check besides the two asked every time
SEEN_MAX = 2                       # seen models per class and check, the highest

ANSWERED, NOT_FOUND, BLOCKED, UNKNOWN = "answered", "not found", "blocked", "unknown"
BERLIN = ZoneInfo("Europe/Berlin")
USABLE = (ANSWERED, NOT_FOUND)
NO_TIME = "no time left in this check"
Version = tuple[int, int]
Probe = Callable[[str, float], tuple[str, str]]


# ---------------------------------------------------------------- ids

def parse(model: object) -> Optional[tuple[str, Version]]:
    """(class, (major, minor)) of a full model id, None for anything else (an alias, a dated id, another class)."""
    m = MODEL_ID.fullmatch(model) if isinstance(model, str) else None
    return (m[1], (int(m[2]), int(m[3] or 0))) if m else None


def label(model: str) -> str:
    """The name people know a model by: claude-opus-5-6 -> Claude Opus 5.6."""
    got = parse(model)
    if got is None:
        return model
    family, (major, minor) = got
    return f"Claude {family.capitalize()} {major}" + (f".{minor}" if minor else "")


def candidates(model: str) -> tuple[list[str], list[str]]:
    """The versions after `model` a check asks for: (every time, in turn): the next minor and the bare next major;
    the other minors up to +9 and the next major's 0 to 9 (new versions skip numbers: 5 -> 5.5, 4.5 -> 5.5)."""
    got = parse(model)
    if got is None:
        raise ValueError(f"not a model id: {model!r}")
    family, (major, minor) = got
    always = (f"{major}-{minor + 1}", f"{major + 1}")
    rest = [f"{major}-{minor + i}" for i in range(2, 10)] + [f"{major + 1}-{i}" for i in range(10)]
    return [f"claude-{family}-{v}" for v in always], [f"claude-{family}-{v}" for v in rest]


# ---------------------------------------------------------------- the newest model

def _state(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, str]]:
    """The stored state and the rows it was read from (the base of its save). A DB error raises."""
    import actions
    rows = store.retrying(lambda: store.state_rows(conn, COMPONENT), conn)
    return actions.state_unflatten(COMPONENT, rows), rows


def _forgotten(state: Mapping[str, Any], model: object) -> bool:
    """Was this version forgotten, in either spelling (claude-opus-6 = claude-opus-6-0)?"""
    return parse(model) in [parse(m) for m in state.get("forgotten") or {}]


def _newest_in(state: Mapping[str, Any], family: str) -> str:
    seed = SEED[family]
    got = (state.get("newest") or {}).get(family)
    if got is None:
        return seed
    model = got.get("model") if isinstance(got, dict) else None
    v, s = parse(model), parse(seed)
    if v is None or s is None or v[0] != family:
        raise ValueError(f"the stored newest {family} model is not usable: {got!r}")
    return str(model) if v[1] > s[1] and not _forgotten(state, model) else seed


def newest(conn: sqlite3.Connection, family: str) -> str:
    """The newest usable model of `family`. An unreadable DB or a stored value that is no model of the class
    raises (D-235): a launch is aborted, never started on a guess."""
    if family not in SEED:
        raise ValueError(f"unknown model class {family!r} ({'|'.join(FAMILIES)})")
    return _newest_in(_state(conn)[0], family)


def aliases(conn: sqlite3.Connection) -> dict[str, str]:
    """ka_resume.sh's options for what the CLI's aliases stand for in a launched session (D-408): without them
    `opus` / `sonnet` are Claude Code's own versions, which may be older than the adopted ones."""
    return {f"{family}-model": newest(conn, family) for family in ("opus", "sonnet")}


def lift(conn: sqlite3.Connection, model: str) -> str:
    """`model`, or the newest of its class when that is at least as high (D-408: always the higher one) or `model`
    was forgotten."""
    got = parse(model)
    if got is None:
        return model
    state = _state(conn)[0]
    new = _newest_in(state, got[0])
    return new if _version(new) >= got[1] or _forgotten(state, model) else model


def adopted(conn: sqlite3.Connection, model: str) -> Optional[str]:
    """The class of `model` when it is the adopted version in use (not the built-in one), else None."""
    got = parse(model)
    return got[0] if got and model != SEED[got[0]] and newest(conn, got[0]) == model else None


def forget(state: dict[str, Any], family: object, by: str) -> tuple[str, str]:
    """Take the adopted model of `family` out of `state` for good (the action models.forget) -> (it, the one in use
    now): the version before it, or the built-in one."""
    if not isinstance(family, str) or family not in SEED:
        raise ValueError(f"unknown model class {family!r} ({'|'.join(FAMILIES)})")
    model = _newest_in(state, family)
    if model == SEED[family]:
        raise ValueError(f"nothing to forget: {family} runs on the built-in {model}, no newer version was adopted")
    before, at = state["newest"][family].get("before"), store.now_iso()
    state["forgotten"][model] = {"at": at, "by": by}
    del state["newest"][family]
    v = parse(before)
    if v and v[0] == family and v[1] > _version(SEED[family]) and not _forgotten(state, before):
        state["newest"][family] = {"model": before, "at": at, "noticed": True, "before": SEED[family],
                                   "how": f"{model} was forgotten"}
    return model, _newest_in(state, family)


# ---------------------------------------------------------------- the check

def classify(model: str, rc: int, stdout: str) -> tuple[str, str]:
    """(answer, detail) of one probe: ANSWERED only for a successful call with output of exactly `model`."""
    try:
        o = json.loads(stdout or "")
    except ValueError:
        o = None
    if not isinstance(o, dict):
        return UNKNOWN, f"rc {rc}, no JSON result"
    if o.get("api_error_status") == 404:
        return NOT_FOUND, ""
    if rc != 0 or o.get("is_error") is not False:
        return UNKNOWN, " ".join(str(o.get("result") or f"rc {rc}").split())[:160]
    usage = o.get("modelUsage")
    used = [str(m) for m, u in (usage.items() if isinstance(usage, dict) else ()) if _output(u) > 0]
    if model in used:
        return ANSWERED, ""
    return (NOT_FOUND, f"answered by {', '.join(sorted(used))}") if used else (UNKNOWN, "an answer that names no model")


def _output(usage: object) -> int:
    n = usage.get("outputTokens") if isinstance(usage, dict) else None
    return n if type(n) is int else 0


def probe(model: str, timeout: float) -> tuple[str, str]:
    """One minimal real call to `model` -> classify()'s answer; BLOCKED when the installed host kit does not
    allow it. An answered call's usage is recorded for the usage split (keepalive.record_poke)."""
    host: Any = importlib.import_module("host")
    ka: Any = importlib.import_module("keepalive")
    at = datetime.now(timezone.utc)
    argv = [model if a == "haiku" else a for a in ka.POKE_ARGV]
    try:
        r = host.run_on_host(argv, input=ka.POKE_PROMPT, cwd=host.repo_dir(), env=ka.SCRUBBED_ENV, timeout=timeout)
    except host.HostKitError:
        return BLOCKED, "the installed host kit allows this call only for Haiku"
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return UNKNOWN, f"{type(e).__name__}: {e}"[:160]
    answer, detail = classify(model, r.returncode, r.stdout or "")
    if answer == ANSWERED:
        ka.record_poke(at, json.loads(r.stdout), kind="model_check")
    return answer, detail


def seen(conn: sqlite3.Connection, since: datetime) -> set[str]:
    """The model ids that really answered since then: the sampler's rows (output tokens by model, all sessions)
    and AFClaude's own calls without a transcript (the window pings, the Haiku alias's current version)."""
    import actions
    out: set[str] = set()
    for payload in store.telemetry_payloads(conn, "usage_samples", since=since.strftime("%Y-%m-%dT%H:%M:%S")):
        activity = json.loads(payload).get("activity") or {}
        for who in activity.values():
            out |= {m for m, t in ((who or {}).get("tokens") or {}).items() if t.get("out")}
    pings = actions.state_unflatten("keepalive", store.state_rows(conn, "keepalive")).get("window_pings") or {}
    for rec in pings.values():
        call = rec.get("call") if isinstance(rec, dict) else None
        if isinstance(call, dict) and str(call.get("at") or "") >= since.isoformat():
            out |= {m for m, t in (call.get("models") or {}).items() if t.get("output")}
    return {m for m in out if parse(m)}


def _due(state: Mapping[str, Any], now: datetime) -> bool:
    at = (state.get("check") or {}).get("next_at")
    return not at or datetime.fromisoformat(at) <= now


def notice(model: str, before: str) -> tuple[str, str]:
    """(title, text) of the owner's notice about an adopted model (plain words, D-345/D-347)."""
    import compact_timing
    new, old, family = label(model), label(before), (parse(model) or ("", (0, 0)))[0].capitalize()
    base = compact_timing.price_base(model)
    price = ""
    if base is None:
        price = "AFClaude has no price for it yet, so its usage is missing from the usage split for now. "
    elif base != model:
        a, b = parse(model), parse(base)
        price = (f"Its price is an assumption carried over from {label(base)}"
                 + (", an earlier generation that may well have cost something else"
                    if a and b and a[1][0] != b[1][0] else "")
                 + "; the split of your usage into AFClaude's work and yours relies on it until the real price is "
                   "entered. ")
    use = ("AFClaude's small helper calls follow Claude Code's own choice of Haiku." if family == "Haiku" else
           f"AFClaude's sessions that run on {family} use it from their next start; a running session keeps its model.")
    return (f"AFClaude now uses {new}",
            f"{new} is available on your account and answered a real request, so it replaces {old}, as you asked for "
            f"newer versions of the same class.\nWhat it means: {use} {price}\n"
            "What you can do: tell the task-manager if you see worse results with it"
            + (", or give it the real price." if price else "."))


def check(conn: sqlite3.Connection, now: Optional[datetime] = None, *, force: bool = False,
          ask: Optional[Probe] = None, clock: Callable[[], float] = time.monotonic) -> str:
    """One check, when due (module doc). -> a line for the job's log."""
    import actions
    now = now or datetime.now(timezone.utc)
    ask = ask or probe
    state, base = _state(conn)
    if not force and not _due(state, now):
        return "models: no check due"
    if claude_auth.is_expired():
        return f"models: {claude_auth.WAITS}"        # D-685: no call can answer, and that says nothing about a model
    end = clock() + CHECK_BUDGET
    last = state.get("check") or {}
    turn, pos = int(last.get("n") or 0), dict(last.get("pos") or {})
    real = seen(conn, now - SEEN_WINDOW)
    results: dict[str, str] = {}
    blocked = False
    took: list[tuple[str, str]] = []
    first = turn % len(FAMILIES)          # so a budget that runs out does not always hit the same class
    for family in FAMILIES[first:] + FAMILIES[:first]:
        current = _newest_in(state, family)
        top = _version(current)
        new = set(sorted((m for m in real if (parse(m) or ("",))[0] == family and _version(m) > top
                          and not _forgotten(state, m)), key=_version, reverse=True)[:SEEN_MAX])
        always, rest = candidates(current)
        at = int(pos.get(family) or 0)
        turns = [rest[(at + i) % len(rest)] for i in range(TURNS)]
        ask_for = {m for m in new | set(always) | set(turns) if not _forgotten(state, m)}
        for model in sorted(ask_for, key=_version, reverse=True):
            left = end - clock()
            if blocked:
                answer, detail = BLOCKED, ""
            elif left < 5:
                answer, detail = UNKNOWN, NO_TIME
            else:
                answer, detail = ask(model, min(CALL_TIMEOUT, left))
            blocked = blocked or answer == BLOCKED
            results[model] = answer + (f" ({detail})" if detail else "")
            if answer == ANSWERED or (answer == BLOCKED and model in new):
                state.setdefault("newest", {})[family] = {
                    "model": model, "at": now.isoformat(), "noticed": False, "before": current,
                    "how": "a call it answered" if answer == ANSWERED else "a session it answered"}
                took.append((model, current))
                break
        if any(results.get(m, "").startswith(USABLE) for m in ask_for):
            # past the ones that were asked; the service being down or the time running out skips none
            while turns and (turns[0] not in ask_for or NO_TIME not in results.get(turns[0], NO_TIME)):
                turns.pop(0)
                at += 1
            pos[family] = at % len(rest)
    unknown = any(r.startswith(UNKNOWN) for r in results.values())
    state["check"] = {"at": now.isoformat(), "next_at": (now + (RETRY_AFTER if unknown else CHECK_EVERY)).isoformat(),
                      "n": turn + 1, "pos": pos, "results": results}
    fine = blocked or any(r.startswith(USABLE) for r in results.values())
    _trouble(state, None if fine else next(iter(results.values()), "nothing was asked"), now)
    actions.state_save(conn, COMPONENT, state, base=base, actor=ACTOR, via="runner")
    _post_notices(conn, now)
    head = "; ".join(f"adopted {m} (was {b})" for m, b in took) or "nothing new"
    return f"models: {head}; " + ", ".join(f"{m}: {r}" for m, r in results.items())


def _version(model: str) -> Version:
    got = parse(model)
    if got is None:
        raise ValueError(f"not a model id: {model!r}")
    return got[1]


def _trouble(state: dict[str, Any], why: Optional[str], now: datetime) -> None:
    """Note since when no check got a usable answer (None = this one did, or the host kit refused it)."""
    since = (state.get("trouble") or {}).get("since") or now.isoformat()
    state["trouble"] = {"since": since, "why": why} if why else None


def trouble_notice(since: str) -> tuple[str, str]:
    day = datetime.fromisoformat(since).astimezone(BERLIN)
    return ("AFClaude can't look for new Claude models",
            f"Since {day.day}.{day.month}. none of the daily checks for newer versions of Claude got a usable answer.\n"
            "What it means: everything keeps running on the versions in use now, but a newer one would not be noticed. "
            "AFClaude keeps trying.\n"
            "What you can do: ask the task-manager to find out why the check fails.")


def _post_notices(conn: sqlite3.Connection, now: datetime) -> None:
    """The owner's notice of every adoption that has none yet (once per model: notice.post_once), and the one about
    checks that got no usable answer for TROUBLE_AFTER (once per stretch)."""
    import actions
    state, base = _state(conn)
    since = (state.get("trouble") or {}).get("since")
    if since and now - datetime.fromisoformat(since) >= TROUBLE_AFTER:
        title, text = trouble_notice(since)
        actions.perform(conn, "notice.post_once", {"title": title, "text": text, "source": TROUBLE_SOURCE + since},
                        actor=ACTOR, via="runner")
    todo = [r for r in (state.get("newest") or {}).values() if not r.get("noticed")]
    for rec in todo:
        title, text = notice(rec["model"], rec["before"])
        actions.perform(conn, "notice.post_once", {"title": title, "text": text, "source": SOURCE + rec["model"]},
                        actor=ACTOR, via="runner")
        rec["noticed"] = True
    if todo:
        actions.state_save(conn, COMPONENT, state, base=base, actor=ACTOR, via="runner")


def _failed(conn: sqlite3.Connection, why: str, now: datetime) -> None:
    """A check that broke off counts as one without a usable answer."""
    import actions
    state, base = _state(conn)
    _trouble(state, why, now)
    actions.state_save(conn, COMPONENT, state, base=base, actor=ACTOR, via="runner")
    _post_notices(conn, now)


def tick() -> str:
    """The daily check inside the runner's host_check job: any problem is a log line (and, when it lasts, one notice
    for the owner), never a failure of the job (which would pause automation); the next hourly run tries again."""
    try:
        conn = store.connect()
        try:
            try:
                return check(conn)
            except Exception as e:   # noqa: BLE001 - noted, then reported below
                _failed(conn, f"{type(e).__name__}: {e}"[:160], datetime.now(timezone.utc))
                raise
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - the newest known model stays in use; nothing depends on this check
        return f"models: the check failed, tried again next hour: {type(e).__name__}: {e}"[:400]


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import compact_timing
    ap = argparse.ArgumentParser(description="The newest usable Claude model of each class (D-408).")
    ap.add_argument("cmd", nargs="?", choices=("show", "check", "forget"), default="show")
    ap.add_argument("family", nargs="?", metavar="CLASS", help=f"forget: {'|'.join(FAMILIES)}")
    args = ap.parse_args(argv)
    if (args.cmd == "forget") != bool(args.family):
        ap.error("forget needs a class, the other commands take none")
    conn = store.connect()
    try:
        if args.cmd == "check":
            print(check(conn, force=True))
        if args.cmd == "forget":
            import actions
            import identity
            w = identity.cli_identity(conn)
            try:
                r = actions.perform(conn, "models.forget", {"family": args.family}, actor=w.actor, via="cli",
                                    autonomous=w.autonomous, session=w.session)
            except ValueError as e:      # refused (the role, the class, nothing adopted)
                print(f"error: {e}", file=sys.stderr)
                return 1
            print(f"{r['forgotten']} is forgotten: {args.family} is {r['model']} from the next start of a session")
        state = _state(conn)[0]
        for family in FAMILIES:
            model = _newest_in(state, family)
            base = compact_timing.price_base(model)
            print(f"{family}: {model}, price " + ("missing" if base is None else "known" if base == model
                                                  else f"preset from {base}"))
        last = state.get("check") or {}
        print(f"last check: {last.get('at') or 'none yet'}, next: {last.get('next_at') or 'the next hourly run'}")
        for m, r in (last.get("results") or {}).items():
            print(f"  {m}: {r}")
        if state["forgotten"]:
            print(f"forgotten, never adopted again: {', '.join(sorted(state['forgotten']))}")
        if state.get("trouble"):
            print(f"no usable answer since {state['trouble']['since']}: {state['trouble']['why']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
