#!/usr/bin/env python3
"""The newest usable Claude model of each class (D-408, D-410): the one place that knows it.

    "Use the .6 models from now on and always automatically use higher .x models automatically." (D-408)
    "Y.x Jump is okay too, just not to a new class if models" (D-410)

A class (family) is opus, sonnet or haiku; AFClaude never moves from one to another and never adopts a class
it does not know. Within a class the newest version is the higher of SEED (what this code was built with) and
the one a check adopted, stored in the DB (runner state "models"). Versions compare as numbers, and an id
without a minor is x.0 (claude-opus-5 < claude-opus-5-5 < claude-opus-6).

Users: manager_launch.py (the task-manager's default and every project's own model setting), through it
keepalive.launch_for (every launch, the usage review's too). The Haiku calls keep the alias `haiku`, the only
model the host kit accepts for them; the alias moves with Claude Code itself.

The check (`check`, once a day inside the runner's `host_check` job) asks each class for its next versions with
one minimal real call each (keepalive.POKE_ARGV with the model's full id). A version exists only when the call
succeeded and its own `modelUsage` names that model; "not found" changes nothing (it costs nothing either);
anything else (a usage limit, the login, a timeout, an overload) is unknown and is asked again sooner. The
models your own sessions were answered by since the last days (the sampler's rows) are asked about first. An
installed host kit that only allows `--model haiku` refuses the call: then a model seen in real answers is
adopted on that evidence alone, and nothing else can be found. An adoption posts one notice for the owner.
A check never alerts and never pauses anything (its problems are lines in the job's log).

    python3 models.py          the newest models, their prices' source, the last check
    python3 models.py check    run the check now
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

import store

FAMILIES = ("opus", "sonnet", "haiku")
SEED = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5"}
# two digits at most: a dated id (claude-haiku-4-5-20251001) is no version of its own
MODEL_ID = re.compile(r"claude-(opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?")

COMPONENT = "models"               # runner state: newest {class: {model, at, how, noticed}}, check {at, next_at, n, results}
ACTOR = "runner:models"
CHECK_EVERY = timedelta(hours=24)
RETRY_AFTER = timedelta(hours=6)   # after a check with an unknown answer
SEEN_WINDOW = timedelta(days=3)    # how far back the sampler's rows are read for models that answered
CALL_TIMEOUT = 60.0
CHECK_BUDGET = 120.0               # seconds of one whole check (runner_jobs.TICK_CONSTANTS)
SOURCE = "models:adopted:"         # + the model: the notice's dedupe key

ANSWERED, NOT_FOUND, BLOCKED, UNKNOWN = "answered", "not found", "blocked", "unknown"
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


def candidates(model: str, turn: int) -> list[str]:
    """The versions after `model` a check asks for, highest first: the next minor and one other, a different one
    each check (the next major in its possible spellings; the minor after the next, as 5.0 -> 5.5 skipped some)."""
    got = parse(model)
    if got is None:
        raise ValueError(f"not a model id: {model!r}")
    family, (major, minor) = got
    others = (f"{major + 1}", f"{major + 1}-0", f"{major + 1}-1", f"{major}-{minor + 2}")
    return [f"claude-{family}-{others[turn % len(others)]}", f"claude-{family}-{major}-{minor + 1}"]


# ---------------------------------------------------------------- the newest model

def _state(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, str]]:
    """The stored state and the rows it was read from (the base of its save). A DB error raises."""
    import actions
    rows = store.retrying(lambda: store.state_rows(conn, COMPONENT), conn)
    return actions.state_unflatten(COMPONENT, rows), rows


def _newest_in(state: Mapping[str, Any], family: str) -> str:
    seed = SEED[family]
    got = (state.get("newest") or {}).get(family)
    if got is None:
        return seed
    model = got.get("model") if isinstance(got, dict) else None
    v, s = parse(model), parse(seed)
    if v is None or s is None or v[0] != family:
        raise ValueError(f"the stored newest {family} model is not usable: {got!r}")
    return str(model) if v[1] > s[1] else seed


def newest(conn: sqlite3.Connection, family: str) -> str:
    """The newest usable model of `family`. An unreadable DB or a stored value that is no model of the class
    raises (D-235): a launch is aborted, never started on a guess."""
    if family not in SEED:
        raise ValueError(f"unknown model class {family!r} ({'|'.join(FAMILIES)})")
    return _newest_in(_state(conn)[0], family)


def lift(conn: sqlite3.Connection, model: str) -> str:
    """`model`, or the newest of its class when that is a higher version (D-408: always the higher one)."""
    got = parse(model)
    if got is None:
        return model
    new = newest(conn, got[0])
    top = parse(new)
    return new if top is not None and top[1] > got[1] else model


# ---------------------------------------------------------------- the check

def classify(model: str, rc: int, stdout: str) -> tuple[str, str]:
    """(answer, detail) of one probe: ANSWERED only for a successful call whose modelUsage names `model`."""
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
    used = o.get("modelUsage")
    if isinstance(used, dict) and model in used:
        return ANSWERED, ""
    return NOT_FOUND, f"answered by {', '.join(sorted(used)) if isinstance(used, dict) and used else 'an unnamed model'}"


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
    for (payload,) in conn.execute("SELECT payload FROM usage_samples WHERE account_id=? AND ts>=?",
                                   (store.DEFAULT_ACCOUNT, since.strftime("%Y-%m-%dT%H:%M:%S"))):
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
    end = clock() + CHECK_BUDGET
    turn = int((state.get("check") or {}).get("n") or 0)
    real = seen(conn, now - SEEN_WINDOW)
    results: dict[str, str] = {}
    blocked = False
    adopted: list[tuple[str, str]] = []
    for family in FAMILIES:
        current = _newest_in(state, family)
        top = _version(current)
        new = {m for m in real if (parse(m) or ("",))[0] == family and _version(m) > top}
        for model in sorted(new | set(candidates(current, turn)), key=_version, reverse=True)[:3]:
            left = end - clock()
            if blocked:
                answer, detail = BLOCKED, ""
            elif left < 5:
                answer, detail = UNKNOWN, "no time left in this check"
            else:
                answer, detail = ask(model, min(CALL_TIMEOUT, left))
            blocked = blocked or answer == BLOCKED
            results[model] = answer + (f" ({detail})" if detail else "")
            if answer == ANSWERED or (answer == BLOCKED and model in new):
                state.setdefault("newest", {})[family] = {
                    "model": model, "at": now.isoformat(), "noticed": False, "before": current,
                    "how": "a call it answered" if answer == ANSWERED else "a session it answered"}
                adopted.append((model, current))
                break
    unknown = any(r.startswith(UNKNOWN) for r in results.values())
    state["check"] = {"at": now.isoformat(), "next_at": (now + (RETRY_AFTER if unknown else CHECK_EVERY)).isoformat(),
                      "n": turn + 1, "results": results}
    actions.state_save(conn, COMPONENT, state, base=base, actor=ACTOR, via="runner")
    _post_notices(conn)
    head = "; ".join(f"adopted {m} (was {b})" for m, b in adopted) or "nothing new"
    return f"models: {head}; " + ", ".join(f"{m}: {r}" for m, r in results.items())


def _version(model: str) -> Version:
    got = parse(model)
    if got is None:
        raise ValueError(f"not a model id: {model!r}")
    return got[1]


def _post_notices(conn: sqlite3.Connection) -> None:
    """The owner's notice of every adoption that has none yet (once per model: notice.post_once)."""
    import actions
    state, base = _state(conn)
    todo = [r for r in (state.get("newest") or {}).values() if not r.get("noticed")]
    for rec in todo:
        title, text = notice(rec["model"], rec["before"])
        actions.perform(conn, "notice.post_once", {"title": title, "text": text, "source": SOURCE + rec["model"]},
                        actor=ACTOR, via="runner")
        rec["noticed"] = True
    if todo:
        actions.state_save(conn, COMPONENT, state, base=base, actor=ACTOR, via="runner")


def tick() -> str:
    """The daily check inside the runner's host_check job: any problem is one log line, never a failure of the
    job (which would pause automation), and the next hourly run tries again."""
    try:
        conn = store.connect()
        try:
            return check(conn)
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - the newest known model stays in use; nothing depends on this check
        return f"models: the check failed, tried again next hour: {type(e).__name__}: {e}"[:400]


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import compact_timing
    ap = argparse.ArgumentParser(description="The newest usable Claude model of each class (D-408).")
    ap.add_argument("cmd", nargs="?", choices=("show", "check"), default="show")
    args = ap.parse_args(argv)
    conn = store.connect()
    try:
        if args.cmd == "check":
            print(check(conn, force=True))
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
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
