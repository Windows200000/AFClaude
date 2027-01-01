#!/usr/bin/env python3
"""compact_timing.py: when to compact the task-manager session, and what its context costs
(D-237, D-238; docs/dashboard_design/05_runners.md §5.5).

Every request of a Claude Code session re-sends the whole conversation. Within the prompt cache's
lifetime (1 hour for the main conversation on a subscription) that is a cheap cache read; the
first request after a longer break re-writes the whole context into the cache (a "re-read"),
which costs ~25x as much per token. So a big context is expensive mainly through re-reads, and
the time to compact it is while the cache is still warm (D-238):
  (a) when a keep-alive run ends (D-224), and
  (b) after IDLE_AFTER (50 min) without a request, shortly before the cache expires (this also
      covers the owner's daytime chats),
  (c) during a run (D-307), at an idle point once the context passed the threshold (mid_run_hold:
      its loop and owner guards),
each only if the context is at or above the threshold: the session's own clearing point
(clearing_point, D-608/D-701, below), or a fixed size the owner set (compaction_threshold_tokens,
"auto" by default); it replaced the fixed 150k of D-307 and D-238's computed break-even, which stays
as information (the quickview, the records). Below it, no compaction ("maybe
compacting isn't necessary at all after just questions"). keepalive.compaction_pass() runs the
triggers in the watcher; this module holds the pure parts: the cost model, the transcript
reading, the break-even and the decision, and the quickview's context block (D-237).

The cost model (a telemetry record, kind usage.cost_model, table cost_model; written only by the
audited action cost_model.set): session-% per 1M tokens of the reference model (Opus 5.5) per
token kind (cache read, cache write, uncached input, output), weekly-% per session-%, the cache
lifetime and the compaction's token sizes. Without a stored model the built-in one is used: the
calibration of the compaction evaluation (14.10.2026: a regression of the 15-minute /usage
samples on the transcript tokens, R² 0.92; three single re-reads checked against the measured
jump). `python3 compact_timing.py fit [--store]` re-fits it from the samples and the transcripts
(the monthly usage review runs it); `model` prints the one in use.

Break-even (tokens). Resetting a context of C tokens now (the whole flow, D-328: the save turn,
/clear, the first turn after it; all while the cache is warm) costs
    cost(C) = n·C·r              (the save turn's requests read the context from the cache, n ≈ SAVE_READS)
            + H·o                (the hand-off the session writes, output)
            + B·w                (the new session's context, B tokens, written into the cache)
(the /clear itself is a local command: no request) and saves, at the next re-read after a break,
(C − B)·w (re-reading B instead of C). It pays off from the first later re-read on when
(C − B)·w ≥ cost(C), i.e. from
    C* = (H·o + 2·B·w) / (w − n·r)
r, w, o: the model's cache-read / cache-write / output weights; B: the context the new session
starts with (system prompt, tools, rules and the hand-off message; built-in 45k, `fit` measures
it), H: the hand-off turn's output (~2k). Under /compact the flow also wrote a summary (~12k
output) and counted one read only. The break-even is information: it weighs one later re-read after a
break, not the work in between.

The clearing point (tokens; D-701: a simple calculation until each project's own inputs are measured,
D-608). Between two clears the context grows from S (the session's start: its first request) by g per
request. One cycle of N requests costs the clear itself, F (S written and read at the start, the save
turn's writes and its hand-off), n reads of the full context in the save turn, and the reads of the
grown context in between. Per request that is smallest when the context has grown by
    room = sqrt(2·g·H / r),   H = F + n·r·S        ->  point = S + room
S and how much of it was written come from the transcript, r, w and o from the stored cost model; g, n
and the save turn's sizes are constants measured on 1.1.2027 (GROWTH_PER_REQUEST, CLEAR_SAVE_*). The
curve is flat around it. Not counted: what has to be read again after a clear, and worse work in a long
context.

The cap (point_cap): Claude Code compacts a session by itself at a size that depends on its version and the model
(Opus 5.6: about 167k under 2.1.312, about 365k under 2.1.358). Above it there would be neither a hand-off nor a
/clear, so the point is at most AUTO_MARGIN below the lowest automatic compaction seen for the session's model and
Claude Code version, and at most UNSEEN_CAP while no context above SEEN_ENOUGH was seen for the two. What was seen,
subagents included, is remembered in the DB (context_sizes): the usage sampler, which reads every new transcript line
anyway, notes it (SizeTally); `python3 compact_timing.py sizes --read` reads all transcripts once, for what was
written before the sampler noted it.

Transcript conventions (keepalive.iter_entries reads the file): a request is an assistant entry
with `message.usage` (deduplicated by requestId: a request's content blocks are separate entries);
its context = input + cache_creation + cache_read tokens; a re-read is a request with a context
of at least REREAD_MIN_TOKENS whose cache_creation is at least REREAD_FRACTION of its context
(D-237). A prompt is a non-sidechain user entry with text (not a tool result); an owner prompt is
one with origin kind "human" that is not a keep-alive message (KEEPALIVE_PREFIXES: those are
typed into tmux too); the rule lives in owner_words.py, which decision writes use as well.
"""
from __future__ import annotations

import glob
import json
import math
import os
import sqlite3
import statistics
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import models  # noqa: E402  (model ids and their versions)
import owner_words  # noqa: E402  (the prefix list and the owner-prompt rule)
import store  # noqa: E402
import txsource  # noqa: E402  (AFCLAUDE_READERS=bridge: the transcripts through the host kit)
import worker_carry  # noqa: E402  (D-340: a carried worker's copy is not counted again)

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
KIND = "usage.cost_model"
SCHEMA = "afclaude.cost_model/1"
SIZES = "context_sizes"             # the runner_state component of context_sizes()
REFERENCE_MODEL = "claude-opus-5-5"
REREAD_MIN_TOKENS = 40_000          # a smaller context is never counted as a re-read
REREAD_FRACTION = 0.8               # cache_creation >= this x the context = a re-read (D-237)
IDLE_AFTER = timedelta(minutes=50)  # D-238 (b): compact after this long without a request
SEND_MARGIN = timedelta(minutes=3)  # the save prompt must go out at least this long before the cache expires
RUN_END_SLACK = timedelta(seconds=5)
CLEAR_MARK = "<command-name>/clear</command-name>"   # the first user entry of a transcript after /clear
# The clearing point's constants, measured on 1.1.2027 in 14 transcripts of the AFClaude task-manager
GROWTH_PER_REQUEST = 3_000          # tokens the context grows per request (2.5k to 4.6k)
CLEAR_SAVE_REQUESTS = 5             # requests from the save prompt to the /clear (4 to 8), each reads the context
CLEAR_SAVE_WRITE = 8_000            # tokens they write into the cache
CLEAR_SAVE_OUTPUT = 5_000           # tokens they answer (the hand-off and the work around it)
# The bounds: below 125k a clear comes every few requests; 225k is the top of the range found best on 1.1.2027, above it
# the curve is flat (at most 1% cheaper per request) while a longer context works worse
POINT_MIN, POINT_MAX = 125_000, 225_000
# The cap under Claude Code's own compaction (point_cap)
AUTO_MARGIN = 15_000                # the save turn and the /clear must fit below it (CLEAR_SAVE_REQUESTS x GROWTH_PER_REQUEST)
SEEN_ENOUGH = 200_000               # a model and version seen above this are not held by a 200k window
UNSEEN_CAP = 150_000                # until then: below the lowest compaction of a 200k window (164k, 22.-24.12.2026)
SAVE_READS = 3                      # the save turn reads the whole context about this often (02.11.: ~3 of ~228k)
MID_RUN_GAP = timedelta(minutes=20)          # D-418: no mid-run clear this soon after the last /clear
MID_RUN_OWNER_QUIET = timedelta(minutes=10)  # ... nor this soon after the owner's last message
MID_RUN_UNCHECKED = "no mid-run compaction checked"   # decide()'s default: a run holds it
INBOX_PREFIX = owner_words.INBOX_PREFIX      # the owner's dashboard message delivered into the session
KEEPALIVE_PREFIXES = owner_words.KEEPALIVE_PREFIXES   # owner_words.py holds the owner-prompt rule (phase 4b Q2)

# USD per 1M tokens: (input, 5-min cache write, 1-hour cache write, cache read, output). The
# prices the evaluation's calibration used (14.10.2026); a fit converts every model's tokens to
# API dollars with them, and the weights of a non-reference model are the reference weights
# scaled by these ratios. A newer version missing here takes the price of the version before it in its class
# (D-408; price_base, shown as "preset from"), until its own row is added; any other model fails the fit.
PRICES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 5.0, 8.0, 0.2, 20.0),
    "claude-opus-5": (5.0, 6.25, 10.0, 0.5, 25.0),
    "claude-sonnet-5-5": (2.0, 2.5, 4.0, 0.1, 10.0),
    "claude-sonnet-5": (2.0, 2.5, 4.0, 0.2, 10.0),
    "claude-haiku-5-5": (0.1, 0.125, 0.2, 0.01, 0.5),
    "claude-haiku-4-5-20251001": (1.0, 1.25, 2.0, 0.1, 5.0),
}
P_IN, P_W5, P_W1H, P_READ, P_OUT = range(5)

BUILTIN: dict[str, Any] = {
    "schema": SCHEMA,
    "source": "built-in: the compaction evaluation of 2026-10-14 (15-min /usage samples vs transcript tokens)",
    "fitted_at": "2026-10-14T12:00:00+00:00",
    "reference_model": REFERENCE_MODEL,
    # session-% per 1M tokens of the reference model
    "weights": {"cache_read": 0.61, "cache_write": 15.3, "input": 12.2, "output": 61.0},
    "weekly_per_session": 0.157,
    "cache_ttl_min": 60,
    # base: the context the new session starts with after a /clear (system prompt, tools, rules, the
    # hand-off message; 02.11.'s 24k after a /compact held a summary): measured by `fit` (the first
    # request after each reset). summary_tokens: only an old stored model's; nothing uses it (D-328).
    "compaction": {"base_tokens": 45_000, "handoff_tokens": 2_000},
    "fit": {"n": 206, "r2": 0.92, "const_pct": 1.3},
}
WEIGHT_KEYS = ("cache_read", "cache_write", "input", "output")
COMPACTION_KEYS = ("base_tokens", "handoff_tokens")


class FitError(ValueError):
    """The samples or transcripts don't support a fit (too few intervals, a bad fit, an unpriced model)."""


# ---------------------------------------------------------------- the cost model

def _positive(x: object, what: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)) or float(x) <= 0:
        raise ValueError(f"the cost model's {what} must be a positive number, got {x!r}")
    return float(x)


def validate(doc: object) -> dict[str, Any]:
    """The checked model document (a copy). ValueError if a field is missing or not usable."""
    if not isinstance(doc, Mapping):
        raise ValueError("the cost model is a JSON object")
    d: dict[str, Any] = json.loads(json.dumps(dict(doc)))
    if d.get("schema") != SCHEMA:
        raise ValueError(f"the cost model's schema must be {SCHEMA!r}, got {d.get('schema')!r}")
    if d.get("reference_model") not in PRICES:
        raise ValueError(f"the cost model's reference_model must be a priced model, got {d.get('reference_model')!r}")
    w = d.get("weights")
    c = d.get("compaction")
    if not isinstance(w, dict) or not isinstance(c, dict):
        raise ValueError("the cost model needs 'weights' and 'compaction' objects")
    for k in WEIGHT_KEYS:
        _positive(w.get(k), f"weights.{k}")
    for k in COMPACTION_KEYS:
        _positive(c.get(k), f"compaction.{k}")
    _positive(d.get("weekly_per_session"), "weekly_per_session")
    _positive(d.get("cache_ttl_min"), "cache_ttl_min")
    if float(w["cache_write"]) <= float(w["cache_read"]):
        raise ValueError("the cost model's cache write weight must be above its cache read weight")
    return d


def builtin() -> dict[str, Any]:
    return validate(BUILTIN)


def load(conn: Optional[sqlite3.Connection] = None) -> dict[str, Any]:
    """The model in use: the stored one (the DB's cost_model record), else the built-in one
    (marked by its `source`). A DB that can't be read, or a stored model that isn't valid,
    raises (store.DBError / ValueError): never a silent fall back to the built-in one."""
    own = conn is None
    c = store.connect() if conn is None else conn
    try:
        row = store.retrying(lambda: c.execute("SELECT payload FROM cost_model WHERE account_id=? AND doc_key='model'",
                                               (store.DEFAULT_ACCOUNT,)).fetchone(), c)
    finally:
        if own:
            c.close()
    if row is None:
        return builtin()
    return validate(json.loads(row[0]))


def store_model(doc: Mapping[str, Any], actor: str | None = None, via: str = "cli") -> dict[str, Any]:
    """Replace the stored model (the audited action cost_model.set). Raises store.DBError / ValueError."""
    import actions
    import identity
    conn = store.connect()
    try:
        actor = actor or identity.cli_identity(conn).actor
        out: dict[str, Any] = actions.perform(conn, "cost_model.set", {"doc": dict(doc)}, actor=actor, via=via)
        return out
    finally:
        conn.close()


def price_base(model: str) -> Optional[str]:
    """The model whose PRICES row prices `model`: itself, else (a preset, D-408/D-410) the highest version below
    it in its class; None = no price."""
    if model in PRICES:
        return model
    got = models.parse(model)
    if got is None:
        return None
    lower = [(p[1], m) for m in PRICES if (p := models.parse(m)) and p[0] == got[0] and p[1] < got[1]]
    return max(lower)[1] if lower else None


def preset_prices(ids: Iterable[str]) -> dict[str, str]:
    """{model: the model its price is taken from} of the ids priced by a preset (price_base)."""
    return {m: b for m in sorted(set(ids)) if (b := price_base(m)) is not None and b != m}


def _price(model: str) -> tuple[float, float, float, float, float]:
    base = price_base(model)
    if base is None:
        raise FitError(f"no price for model {model!r} in compact_timing.PRICES (add it)")
    return PRICES[base]


def per_token(m: Mapping[str, Any], model: Optional[str] = None) -> dict[str, float]:
    """session-% per token by kind for `model` (default: the reference model): the reference
    weights scaled by the API price ratios (a 5-minute cache write by its own price)."""
    ref = _price(str(m["reference_model"]))
    p = _price(model) if model and model != m["reference_model"] else ref
    w = m["weights"]
    return {"read": float(w["cache_read"]) * p[P_READ] / ref[P_READ] / 1e6,
            "write_1h": float(w["cache_write"]) * p[P_W1H] / ref[P_W1H] / 1e6,
            "write_5m": float(w["cache_write"]) * p[P_W5] / ref[P_W1H] / 1e6,
            "input": float(w["input"]) * p[P_IN] / ref[P_IN] / 1e6,
            "output": float(w["output"]) * p[P_OUT] / ref[P_OUT] / 1e6}


def break_even(m: Mapping[str, Any]) -> int:
    """C* in tokens (see the module doc): (H·o + 2·B·w) / (w − n·r)."""
    k = per_token(m)
    c = m["compaction"]
    return int(round((float(c["handoff_tokens"]) * k["output"] + 2 * float(c["base_tokens"]) * k["write_1h"])
                     / (k["write_1h"] - SAVE_READS * k["read"])))


def clearing_point(m: Mapping[str, Any], start: int, written: int) -> int:
    """The context size from which the session is cleared (the module doc's formula), within POINT_MIN..POINT_MAX:
    `start`: the context of its first request, `written`: how much of that went into the cache (the rest was
    read from it). ValueError for a start that can't be one (D-235)."""
    if start <= 0 or not 0 <= written <= start:
        raise ValueError(f"no clearing point from a start of {start} tokens, {written} of them written")
    k = per_token(m)
    clear = (written * k["write_1h"] + (start - written) * k["read"]
             + CLEAR_SAVE_WRITE * k["write_1h"] + CLEAR_SAVE_OUTPUT * k["output"]
             + CLEAR_SAVE_REQUESTS * start * k["read"])
    room = math.sqrt(2 * GROWTH_PER_REQUEST * clear / k["read"])
    return max(POINT_MIN, min(POINT_MAX, int(round(start + room))))


def size_key(model: str, version: str) -> str:
    """The context_sizes entry of a model under a Claude Code version."""
    return f"{model} {version}"


def point_cap(seen: Mapping[str, Mapping[str, int]], model: str, version: str) -> Optional[tuple[int, str]]:
    """(the highest clearing point that stays below Claude Code's own compaction, why), None when nothing caps it
    (the module doc). `seen`: context_sizes()."""
    who = f"{model} under Claude Code {version or '(unknown version)'}"
    got = seen.get(size_key(model, version), {})
    caps = []
    if got.get("auto"):
        caps.append((max(0, got["auto"] - AUTO_MARGIN), f"Claude Code compacted {who} by itself at {got['auto'] / 1000:.0f}k"))
    if got.get("high", 0) <= SEEN_ENOUGH:
        caps.append((UNSEEN_CAP, f"{who} was not seen above {SEEN_ENOUGH / 1000:.0f}k yet"))
    return min(caps) if caps else None


def context_sizes(conn: Optional[sqlite3.Connection] = None) -> dict[str, dict[str, int]]:
    """What was seen per model and Claude Code version (size_key): {"high": the largest context of a request, "auto":
    the lowest automatic compaction, missing when there was none}. A DB that can't be read raises."""
    import actions
    own = conn is None
    c = store.connect() if conn is None else conn
    try:
        rows = store.retrying(lambda: store.state_rows(c, SIZES), c)
    finally:
        if own:
            c.close()
    out: dict[str, dict[str, int]] = actions.state_unflatten(SIZES, rows)["pairs"]
    return out


def note_sizes(pairs: Mapping[str, Mapping[str, int]], actor: str, via: str) -> dict[str, dict[str, int]]:
    """Remember what was seen (actions.context_sizes_note) -> the entries that changed."""
    import actions
    conn = store.connect()
    try:
        return store.retrying(lambda: actions.context_sizes_note(conn, pairs, actor=actor, via=via), conn)
    finally:
        conn.close()


class SizeTally:
    """Collects `pairs` (context_sizes' shape) from transcript entries, file by file in order. A compaction's entry
    names no model: it takes that of the request before it, else of the next one (`open`: path -> [version, tokens]
    of the compactions whose file had no request yet; the caller keeps it between its partial reads)."""
    def __init__(self, open_: Optional[dict[str, list[Any]]] = None) -> None:
        self.pairs: dict[str, dict[str, int]] = {}
        self.open: dict[str, list[Any]] = {} if open_ is None else open_
        self._path = self._model = ""

    def _auto(self, model: str, version: str, tokens: int) -> None:
        d = self.pairs.setdefault(size_key(model, version), {"high": 0})
        d["auto"] = min(tokens, d.get("auto", tokens))

    def add(self, path: str, e: Mapping[str, Any]) -> None:
        if path != self._path:
            self._path, self._model = path, ""
        got = request_of(e)
        if got:
            r = got[1]
            self._model = r.model
            d = self.pairs.setdefault(size_key(r.model, r.version), {"high": 0})
            d["high"] = max(d["high"], r.context)
            if path in self.open:
                version, tokens = self.open.pop(path)
                self._auto(r.model, version, tokens)
        auto = auto_compaction(e)
        if auto and self._model:
            self._auto(self._model, _version(e), auto)
        elif auto:
            self.open[path] = [_version(e), auto]


def read_sizes(projects_dir: str) -> dict[str, dict[str, int]]:
    """SizeTally over every transcript under `projects_dir` in full (the one-off of `sizes --read`)."""
    t = SizeTally()
    for path, _ in _transcripts(projects_dir):
        for e in _iter_entries(path):
            t.add(path, e)
    return t.pairs


def compaction_cost(m: Mapping[str, Any], context: float) -> float:
    """Session-% the whole warm flow of a `context`-token session costs (the module doc's cost(C)):
    the save turn (n reads of the context, the hand-off written), the /clear (local, free) and the
    first turn after it (the new context written into the cache)."""
    k = per_token(m)
    c = m["compaction"]
    return (SAVE_READS * context * k["read"] + float(c["handoff_tokens"]) * k["output"]
            + float(c["base_tokens"]) * k["write_1h"])


def reread_cost(m: Mapping[str, Any], tokens: float) -> float:
    """Session-% a full re-read (cache write) of `tokens` costs."""
    return tokens * per_token(m)["write_1h"]


def weekly(m: Mapping[str, Any], session_pct: float) -> float:
    return session_pct * float(m["weekly_per_session"])


# ---------------------------------------------------------------- the transcript

def _iter_entries(path: str) -> Iterator[dict[str, Any]]:
    """keepalive.iter_entries (the keep-alive's transcript reader; keepalive.py is untyped)."""
    import keepalive
    fn: Callable[[str], Iterable[dict[str, Any]]] = getattr(keepalive, "iter_entries")
    for e in fn(path):
        if isinstance(e, dict):
            yield e


def _ts(value: object) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _int(x: object) -> int:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def first_activity(path: str) -> Optional[datetime]:
    """The time of the transcript's first user or assistant entry (D-218's age test reads only the
    head), None when it has none yet. A read failure raises."""
    for e in _iter_entries(path):
        if e.get("type") in ("user", "assistant"):
            t = _ts(e.get("timestamp"))
            if t is not None:
                return t
    return None


def ran_before_window(first: Optional[datetime], window_start: datetime) -> bool:
    """D-218's "longer than one session length" test for a session that isn't a task-manager
    (docs/phase3c_plan.md §3.2): its conversation had activity (`first`, first_activity) before the
    current session window started (`window_start`: its reset - one session length). No activity:
    False. Aware times, so a DST night changes nothing."""
    return first is not None and first < window_start


@dataclass
class Request:
    ts: datetime
    model: str
    input: int = 0
    write: int = 0          # cache_creation_input_tokens
    write_5m: int = 0       # ... of it with the 5-minute lifetime
    read: int = 0           # cache_read_input_tokens
    output: int = 0
    version: str = ""       # Claude Code's

    @property
    def context(self) -> int:
        return self.input + self.write + self.read

    @property
    def reread(self) -> bool:
        return self.context >= REREAD_MIN_TOKENS and self.write >= REREAD_FRACTION * self.context

    def cost(self, m: Mapping[str, Any]) -> dict[str, float]:
        """Session-% by part: write (all cache writes), read, input, output."""
        k = per_token(m, self.model)
        return {"write": (self.write - self.write_5m) * k["write_1h"] + self.write_5m * k["write_5m"],
                "read": self.read * k["read"], "input": self.input * k["input"], "output": self.output * k["output"]}

    def dollars(self) -> dict[str, float]:
        """API dollars by part (the fit's features): read, write, io (input + output)."""
        p = _price(self.model)
        return {"read": self.read * p[P_READ] / 1e6,
                "write": ((self.write - self.write_5m) * p[P_W1H] + self.write_5m * p[P_W5]) / 1e6,
                "io": (self.input * p[P_IN] + self.output * p[P_OUT]) / 1e6}


@dataclass
class Prompt:
    ts: datetime
    kind: str               # owner | inbox (the owner's dashboard message) | keepalive | summary | other


@dataclass
class Scan:
    requests: list[Request] = field(default_factory=list)
    prompts: list[Prompt] = field(default_factory=list)
    compactions: list[datetime] = field(default_factory=list)   # resets: compact_boundary and /clear times
    clears: list[datetime] = field(default_factory=list)        # ... of them the /clear ones
    autos: list[tuple[datetime, int]] = field(default_factory=list)   # ... Claude Code's own: (time, tokens before)


def _version(e: Mapping[str, Any]) -> str:
    v = e.get("version")
    return v if isinstance(v, str) else ""


def auto_compaction(e: Mapping[str, Any]) -> Optional[int]:
    """The context's tokens before it when the entry is a compaction Claude Code did by itself, else None."""
    meta = e.get("compactMetadata")
    if e.get("type") != "system" or e.get("subtype") != "compact_boundary" or not isinstance(meta, dict) \
            or meta.get("trigger") != "auto":
        return None
    return _int(meta.get("preTokens"))


def request_of(e: Mapping[str, Any]) -> Optional[tuple[str, Request]]:
    """(dedup key, Request) for an assistant entry carrying usage, else None."""
    if e.get("type") != "assistant":
        return None
    msg = e.get("message")
    if not isinstance(msg, dict):
        return None
    u = msg.get("usage")
    model = msg.get("model")
    ts = _ts(e.get("timestamp"))
    if not isinstance(u, dict) or not isinstance(model, str) or model == "<synthetic>" or ts is None:
        return None
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    assert isinstance(cc, dict)
    write = _int(u.get("cache_creation_input_tokens"))
    r = Request(ts=ts, model=model, input=_int(u.get("input_tokens")), write=write,
                write_5m=min(write, _int(cc.get("ephemeral_5m_input_tokens"))),
                read=_int(u.get("cache_read_input_tokens")), output=_int(u.get("output_tokens")),
                version=_version(e))
    key = e.get("requestId") or msg.get("id") or e.get("uuid") or ts.isoformat()
    return str(key), r


_text = owner_words.prompt_text
prompt_kind = owner_words.prompt_kind


def scan(path: str) -> Scan:
    """The main session's requests, prompts and resets (sidechain entries are skipped; a subagent
    writes its own transcript). A reset is a compact_boundary (a /compact, Claude Code's own or an
    earlier keep-alive's) or the `/clear` entry a session cleared by the keep-alive starts its new
    transcript with (D-328). OSError if the file can't be read."""
    reqs: dict[str, Request] = {}
    out = Scan()
    for e in _iter_entries(path):
        if e.get("isSidechain"):
            continue
        e = owner_words.queued_prompt(e) or e       # typed while a turn was running
        t = e.get("type")
        if t == "assistant":
            got = request_of(e)
            if got:
                key, r = got
                old = reqs.get(key)
                if old is None or r.output >= old.output:
                    reqs[key] = r
        elif t == "user":
            text = _text(e)
            ts = _ts(e.get("timestamp"))
            raw = (e.get("message") or {}).get("content") if isinstance(e.get("message"), dict) else None
            if ts is not None and isinstance(raw, str) and raw.lstrip().startswith(CLEAR_MARK):
                out.compactions.append(ts)
                out.clears.append(ts)
            if text is not None and ts is not None and not text.startswith("[Request interrupted"):
                out.prompts.append(Prompt(ts, prompt_kind(e, text)))
        elif t == "system" and e.get("subtype") == "compact_boundary":
            ts = _ts(e.get("timestamp"))
            if ts:
                out.compactions.append(ts)
                auto = auto_compaction(e)
                if auto is not None:
                    out.autos.append((ts, auto))
    out.requests = sorted(reqs.values(), key=lambda r: r.ts)
    out.prompts.sort(key=lambda p: p.ts)
    out.compactions.sort()
    out.clears.sort()
    out.autos.sort()
    return out


_CACHE: dict[str, tuple[tuple[float, int], Scan]] = {}


def scan_cached(path: str) -> Scan:
    """scan(), re-read only when the file changed (the watcher looks every minute)."""
    import keepalive
    fn: Callable[[str], str] = getattr(keepalive, "refresh")    # bridge mode: bring the mirror up to date
    path = fn(path)
    st = os.stat(path)
    sig = (st.st_mtime, st.st_size)
    hit = _CACHE.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    s = scan(path)
    _CACHE[path] = (sig, s)
    return s


# ---------------------------------------------------------------- the context now

AMBER_BEFORE = 25_000      # D-618: the context (and D-684 the next message's cost) turns amber this far before the point


def context_limits(m: Mapping[str, Any], point: int) -> dict[str, Any]:
    """Where the context size and the next message's re-read cost turn amber and red (D-618, D-684):
    red at `point` (the clearing point), amber AMBER_BEFORE before it; the costs are reread_cost() of
    those two sizes, no percent of their own (D-430)."""
    amber = max(0, point - AMBER_BEFORE)
    return {"amber_tokens": amber, "red_tokens": point,
            "amber_cost": reread_cost(m, amber), "red_cost": reread_cost(m, point)}


def context_level(tokens: float, limits: Mapping[str, Any]) -> str:
    """"red" / "amber" / "ok" for a context of `tokens` (context_limits); the cost of re-reading it
    has the same level, reread_cost() grows with the size."""
    return "red" if tokens >= limits["red_tokens"] else "amber" if tokens >= limits["amber_tokens"] else "ok"


def start_request(s: Scan) -> Optional[Request]:
    """The session's first request since its last reset (a /clear, a compaction): what it started with. None
    before there is one."""
    since = s.compactions[-1] if s.compactions else None
    return next((r for r in s.requests if since is None or r.ts > since), None)


def fresh_start_cost(s: Scan, m: Mapping[str, Any]) -> tuple[float, bool]:
    """(session-%, estimated): what starting fresh after a /clear costs (D-700, D-603): the session's own first
    request after its last clear that has one, its tokens written to the cache, read from it and new ones (no
    output, as in reread_cost). Without one the model's base_tokens as a cache write by the last request's model
    (the reference one before any request), estimated."""
    for since in reversed(s.clears):
        first = next((r for r in s.requests if r.ts > since), None)
        if first:
            c = first.cost(m)
            return c["write"] + c["read"] + c["input"], False
    k = per_token(m, s.requests[-1].model if s.requests else None)
    return int(m["compaction"]["base_tokens"]) * k["write_1h"], True


# "Cost after clear" (D-700) turns amber and red relative to the project's own usual cost, the median of its
# earlier clears (the median ignores a single odd one); no percent of a session is fixed (it moves with the
# start list and the weights). 1.25 leaves the ordinary scatter (a few percent) green, 1.5 is a step like the
# one a much longer start list makes.
FRESH_AMBER = 1.25
FRESH_RED = 1.5
USUAL_CLEARS = 10          # the usual cost: the median of at most this many earlier clears
USUAL_MIN = 3              # fewer: no usual cost yet, no colour


def usual_fresh(paths: Iterable[Optional[str]], m: Mapping[str, Any]) -> dict[str, Any]:
    """fresh_clears / fresh_usual / fresh_amber / fresh_red (session-%; None below USUAL_MIN clears) from the
    transcripts of a project's earlier sessions, newest first (None: a session without one, not counted; one
    that was never cleared isn't either). An unreadable transcript raises (D-235)."""
    costs: list[float] = []
    for path in paths:
        if len(costs) >= USUAL_CLEARS:
            break
        if path:
            cost, estimated = fresh_start_cost(scan_cached(path), m)
            if not estimated:
                costs.append(cost)
    usual = statistics.median(costs) if len(costs) >= USUAL_MIN else None
    return {"fresh_clears": len(costs), "fresh_usual": None if usual is None else _r(usual),
            "fresh_amber": None if usual is None else _r(usual * FRESH_AMBER),
            "fresh_red": None if usual is None else _r(usual * FRESH_RED)}


def context_state(s: Scan, m: Mapping[str, Any], now: datetime, threshold: Optional[int] = None, *,
                  seen: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
    """The context the next message re-sends and how long the cache holds it:
    context (tokens: the last request's context + its reply; after a compaction with no request
    since, the model's base_tokens, `estimated`), last_request_at, cache_expires_at, minutes_left,
    warm, reread_cost / weekly (session-% / weekly-% a re-read of it costs), break_even,
    start (the context of the first request since the last reset; without one yet the model's base_tokens:
    nothing is due then), threshold (the compaction trigger: the clearing_point of that start, or `threshold`, a
    fixed size the owner set; either at most point_cap of the last request's model and version, from `seen`:
    context_sizes()), uncapped and capped (what it would be, and why it is lower; capped None: it isn't) and above (at
    or above it); level and the colour limits (context_level,
    context_limits), fresh_cost / fresh_weekly / fresh_estimated (fresh_start_cost)."""
    be = break_even(m)
    fresh_cost, fresh_estimated = fresh_start_cost(s, m)
    fresh = {"fresh_cost": fresh_cost, "fresh_weekly": weekly(m, fresh_cost), "fresh_estimated": fresh_estimated}
    first = start_request(s)
    base = int(m["compaction"]["base_tokens"])
    start, written = (first.context, first.write) if first else (base, base)
    uncapped = clearing_point(m, start, written) if threshold is None else int(threshold)
    cap = point_cap(seen, s.requests[-1].model, s.requests[-1].version) if s.requests else None
    thr, why = cap if cap is not None and cap[0] < uncapped else (uncapped, None)
    limits = dict(context_limits(m, thr), uncapped=uncapped, capped=why)
    if not s.requests:
        return {"context": None, "last_request_at": None, "break_even": be, "start": start, "threshold": thr,
                "above": False, "level": None, **limits, **fresh}
    last = s.requests[-1]
    ctx, estimated = last.context + last.output, False
    if s.compactions and s.compactions[-1] > last.ts:
        ctx, estimated = base, True
    expires = last.ts + timedelta(minutes=float(m["cache_ttl_min"]))
    cost = reread_cost(m, ctx)
    return {"context": ctx, "estimated": estimated, "last_request_at": last.ts, "cache_expires_at": expires,
            "minutes_left": max(0.0, (expires - now).total_seconds() / 60), "warm": now < expires,
            "reread_cost": cost, "reread_weekly": weekly(m, cost), "break_even": be, "start": start, "threshold": thr,
            "above": ctx >= thr, "level": context_level(ctx, limits), **limits,
            "compaction_cost": compaction_cost(m, ctx), **fresh}


@dataclass
class Decision:
    due: bool
    trigger: Optional[str]      # run-end | idle | mid-run (when due)
    reason: str
    key: Optional[str] = None   # the attempt's dedup key: the last request's time
    missed: bool = False        # above the threshold, but the cache expired before a compaction


def decide(now: datetime, state: Mapping[str, Any], *, run_using: bool, run_ended: bool,
           busy: Optional[str], mid_run_hold: Optional[str] = MID_RUN_UNCHECKED,
           never_below: Optional[str] = None) -> Decision:
    """The triggers (D-238, D-307) on the context state (context_state). run_using: a keep-alive
    run still uses the session (keepalive.run_active); run_ended: the latest run is over and the
    session's last prompt was the run's, not the owner's (keepalive.run_ended); busy: why the
    session can't take a message now (a turn running, a subagent working; while a run uses the
    session only a running turn: a mid-run compaction goes on while background subagents work,
    D-307), else None;
    mid_run_hold: while a run uses the session, why it may not be compacted mid-run
    (mid_run_hold()), None = it may; never_below: never_below()'s reason, which holds the other triggers too
    (D-418: a clear that leaves the context above the point would only repeat). Order: no requests, below the
    threshold, a run using it (a
    mid-run compaction if neither mid_run_hold, busy nor the cache stop it, else held), never_below, busy, the
    cache (about to be) expired, then run-end (at once) or idle (IDLE_AFTER since the last
    request). missed: the cache expired before a compaction, also while the session was busy or a run that
    could have been compacted mid-run used it."""
    last = state.get("last_request_at")
    if state.get("context") is None or not isinstance(last, datetime):
        return Decision(False, None, "no request in the transcript yet")
    key = f"compact-{last.astimezone(UTC).isoformat()}"
    ctx, thr = int(state["context"]), int(state["threshold"])
    if ctx < thr:
        return Decision(False, None, f"context {ctx / 1000:.0f}k below the threshold {thr / 1000:.0f}k: "
                                     "no compaction (D-307)", key)
    expires = state["cache_expires_at"]
    if run_using:
        why = mid_run_hold or busy or (f"the prompt cache expires too soon ({expires.astimezone(BERLIN):%H:%M})"
                                       if now >= expires - SEND_MARGIN else None)
        if why is None:
            return Decision(True, "mid-run", f"the context passed the threshold {thr / 1000:.0f}k during the run "
                                             "(D-307)", key)
        return Decision(False, None, "a keep-alive run is using the session"
                        + ("" if why == MID_RUN_UNCHECKED else f" (no mid-run compaction: {why})"), key,
                        missed=not mid_run_hold and now >= expires)
    if never_below or busy:
        return Decision(False, None, never_below or str(busy), key, missed=not never_below and now >= expires)
    if now >= expires - SEND_MARGIN:
        return Decision(False, None, f"the prompt cache expired{'' if now >= expires else ' too soon'} "
                                     f"({expires.astimezone(BERLIN):%H:%M}): a compaction now would re-read the "
                                     "context first, so none", key, missed=True)
    if run_ended:
        return Decision(True, "run-end", "the run ended (D-224)", key)
    idle = now - last
    if idle >= IDLE_AFTER:
        return Decision(True, "idle", f"idle {idle.total_seconds() / 60:.0f} min, the cache expires "
                                      f"{expires.astimezone(BERLIN):%H:%M}", key)
    return Decision(False, None, f"idle {idle.total_seconds() / 60:.0f} min: compacts at "
                                 f"{(last + IDLE_AFTER).astimezone(BERLIN):%H:%M} if still idle", key)


def never_below(s: Scan, threshold: int) -> Optional[str]:
    """D-418: why clearing the session again would only repeat (no request since its last reset of any kind was
    below the threshold), else None."""
    if not s.compactions:
        return None
    last = s.compactions[-1]
    if any(r.ts > last and r.context < threshold for r in s.requests):
        return None
    return f"the context has not been below the threshold since the compaction at {last.astimezone(BERLIN):%H:%M}"


def mid_run_hold(s: Scan, now: datetime, threshold: int) -> Optional[str]:
    """D-307: why the session may not be cleared mid-run now, else None. The loop guards: not within
    MID_RUN_GAP of the /clear its transcript starts with (D-328, D-418: a compaction by Claude Code
    itself doesn't count, the next one would only come before our clear again), and only once the
    context has grown past the threshold anew since its last reset of any kind (never_below); and not while the owner chats
    (their typed or dashboard message within MID_RUN_OWNER_QUIET: the owner holds the conversation)."""
    if s.clears and now - s.clears[-1] < MID_RUN_GAP:
        return (f"cleared at {s.clears[-1].astimezone(BERLIN):%H:%M}, not again before "
                f"{(s.clears[-1] + MID_RUN_GAP).astimezone(BERLIN):%H:%M}")
    repeat = never_below(s, threshold)
    if repeat:
        return repeat
    chat = [p.ts for p in s.prompts if p.kind in ("owner", "inbox")]
    if chat and now - chat[-1] < MID_RUN_OWNER_QUIET:
        return f"the owner wrote {max(0.0, (now - chat[-1]).total_seconds()) / 60:.0f} min ago"
    return None


def last_prompt_kind(s: Scan, since: Optional[datetime] = None) -> Optional[str]:
    ps = [p for p in s.prompts if since is None or p.ts >= since]
    return ps[-1].kind if ps else None


# ---------------------------------------------------------------- the quickview block (D-237)

def turns(s: Scan) -> list[tuple[Prompt, list[Request]]]:
    """Each prompt with the requests it caused (up to the next prompt)."""
    out: list[tuple[Prompt, list[Request]]] = []
    reqs = s.requests
    i = 0
    for n, p in enumerate(s.prompts):
        end = s.prompts[n + 1].ts if n + 1 < len(s.prompts) else None
        while i < len(reqs) and reqs[i].ts < p.ts:
            i += 1
        j = i
        while j < len(reqs) and (end is None or reqs[j].ts < end):
            j += 1
        out.append((p, reqs[i:j]))
        i = j
    return out


def _r(x: float, nd: int = 2) -> float:
    return round(x, nd)


def owner_messages(s: Scan, m: Mapping[str, Any], since: datetime, limit: int = 20) -> list[dict[str, Any]]:
    """Per owner message (newest first, at most `limit`, no text): its time, the gap since the
    session's previous request, whether its first request re-read the context and how many
    tokens that wrote, and the whole turn's est. session-% / weekly-%."""
    out = []
    prev: Optional[datetime] = None
    req_times = [r.ts for r in s.requests]
    for p, reqs in turns(s):
        if p.kind != "owner" or p.ts < since:
            continue
        before = [t for t in req_times if t < p.ts]
        prev = before[-1] if before else None
        first = reqs[0] if reqs else None
        cost = sum(sum(r.cost(m).values()) for r in reqs)
        out.append({"at": p.ts.isoformat(), "at_berlin": p.ts.astimezone(BERLIN).strftime("%a %d.%m. %H:%M"),
                    "gap_min": round((p.ts - prev).total_seconds() / 60) if prev else None,
                    "reread": bool(first and first.reread), "reread_tokens": first.write if first and first.reread else 0,
                    "context": first.context if first else None, "requests": len(reqs),
                    "session_pct": _r(cost), "weekly_pct": _r(weekly(m, cost), 3)})
    return list(reversed(out))[:limit]


def daily_split(s: Scan, m: Mapping[str, Any], since: datetime) -> list[dict[str, Any]]:
    """Per Berlin day: the main session's est. session-% split into re-reads (the cache writes
    of re-read requests), warm reads (cache reads), other writes (+ uncached input) and output."""
    days: dict[str, dict[str, float]] = {}
    for r in s.requests:
        if r.ts < since:
            continue
        d = days.setdefault(r.ts.astimezone(BERLIN).date().isoformat(),
                            {"rereads": 0.0, "warm_reads": 0.0, "writes": 0.0, "output": 0.0, "requests": 0, "n_rereads": 0})
        c = r.cost(m)
        if r.reread:
            d["rereads"] += c["write"]
            d["n_rereads"] += 1
        else:
            d["writes"] += c["write"]
        d["writes"] += c["input"]
        d["warm_reads"] += c["read"]
        d["output"] += c["output"]
        d["requests"] += 1
    out = []
    for day in sorted(days):
        d = days[day]
        total = d["rereads"] + d["warm_reads"] + d["writes"] + d["output"]
        out.append({"day": day, **{k: (_r(v, 1) if k not in ("requests", "n_rereads") else int(v)) for k, v in d.items()},
                    "total": _r(total, 1), "weekly": _r(weekly(m, total), 2)})
    return out


def context_block(path: Optional[str], now: datetime, m: Optional[Mapping[str, Any]] = None, days: int = 7,
                  messages: int = 20, threshold: Optional[int] = None) -> dict[str, Any]:
    """The quickview's task-manager context block (D-237); threshold: a fixed clearing point
    the owner set (None: the session's own, context_state). Raises on a read failure (the caller shows the error; a display path never
    pauses, D-239)."""
    m = m if m is not None else load()
    if not path:
        return {"error": "no transcript of the task-manager session"}
    s = scan_cached(path)
    st = context_state(s, m, now, threshold, seen=context_sizes())
    since = now - timedelta(days=days)

    def iso(x: object) -> object:
        return x.isoformat() if isinstance(x, datetime) else x
    live = {k: (iso(v) if not isinstance(v, float) else _r(v)) for k, v in st.items()}
    for k in ("last_request_at", "cache_expires_at"):
        v = st.get(k)
        if isinstance(v, datetime):
            live[k + "_berlin"] = v.astimezone(BERLIN).strftime("%a %d.%m. %H:%M")
    return {"live": live, "messages": owner_messages(s, m, since, messages), "days": daily_split(s, m, since),
            "model": {"source": m.get("source"), "fitted_at": m.get("fitted_at"), "weights": m["weights"],
                      "weekly_per_session": m["weekly_per_session"], "break_even": break_even(m),
                      "fit": m.get("fit")}}


# ---------------------------------------------------------------- the fit (the monthly usage review)

def _transcripts(projects_dir: str, main_session: Optional[str] = None) -> list[tuple[str, Optional[float]]]:
    """[(local path, mtime or None)] of the transcripts to read: every one under `projects_dir` (main sessions and
    subagents), or the `main_session`'s main transcripts. Mount mode: the local files, for the default projects
    dir with the other config dirs in use (txsource.local_scan), no mtime (the caller takes getmtime). AFCLAUDE_READERS=bridge (txsource.py): the host's files, sorted, with the mtime of one listing and
    the mirror path (the reader's _iter_entries brings it up to date); a bridge failure raises TxError, never
    fewer files (D-235), and an explicit other projects dir raises (it would answer an empty scan once the
    mounts are gone)."""
    if txsource.use_bridge(projects_dir, txsource.host_projects_dir()):
        lst = txsource.listing()
        rels = txsource.session_mains(main_session) if main_session else sorted(lst)
        return [(txsource.mirror_path(r), lst[r][1]) for r in rels]
    if os.path.normpath(projects_dir) == os.path.normpath(txsource.host_projects_dir()):
        found = txsource.local_mains(main_session, projects_dir) if main_session else \
            sorted(txsource.local_scan(projects_dir, False).values())
        return [(p, None) for p in found]
    if main_session:
        return [(p, None) for p in glob.glob(os.path.join(projects_dir, "*", f"{main_session}.jsonl"))]
    return [(p, None) for p in glob.glob(os.path.join(projects_dir, "**", "*.jsonl"), recursive=True)]


def all_requests(projects_dir: str, since: datetime) -> list[Request]:
    """Every request in every transcript under projects_dir (main sessions and subagents) at or
    after `since` (files not modified since then are skipped), each once: a transcript a restore copied
    into a new working root is listed at both places."""
    reqs: dict[str, Request] = {}
    cutoff = since.timestamp()
    bridge = txsource.bridge_on()
    for path, mtime in _transcripts(projects_dir):
        if mtime is None:
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
        if mtime < cutoff:
            continue
        try:
            for e in _iter_entries(path):
                if worker_carry.carried_line(path, e):     # a carried worker's copy: counted where written
                    continue
                got = request_of(e)
                if got and got[1].ts >= since:
                    key, r = got
                    old = reqs.get(key)
                    if old is None or r.output >= old.output:
                        reqs[key] = r
        except FileNotFoundError:
            if not bridge:
                raise
            continue                  # deleted on the host since the listing (Claude Code's cleanup): as in mount mode
    return sorted(reqs.values(), key=lambda r: r.ts)


def read_samples(since: datetime, conn: Optional[sqlite3.Connection] = None) -> list[dict[str, Any]]:
    """The non-stale /usage samples (usage_samples) at or after `since`, oldest first. A DB
    error raises."""
    own = conn is None
    c = store.connect() if conn is None else conn
    try:
        rows = store.retrying(lambda: c.execute(
            "SELECT payload FROM usage_samples WHERE account_id=? AND stale=0 AND ts>=? ORDER BY ts, id",
            (store.DEFAULT_ACCOUNT, store.telemetry_ts(since.isoformat()))).fetchall(), c)
        fixed = store.corrected_payloads(c, "usage_samples")
    finally:
        if own:
            c.close()
    out = []
    for (p,) in rows:
        try:
            d = json.loads(fixed.get(p, p))
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _meter(row: Mapping[str, Any], kind: str) -> tuple[Optional[float], Optional[datetime]]:
    u = row.get("usage")
    k = u.get(kind) if isinstance(u, dict) else None
    if not isinstance(k, dict) or not isinstance(k.get("percent"), (int, float)):
        return None, None
    return float(k["percent"]), _ts(str(k.get("resets_at") or "").replace(" ", "T"))


def _row_time(row: Mapping[str, Any]) -> Optional[datetime]:
    u = row.get("usage")
    f = u.get("fetched_at") if isinstance(u, dict) else None
    return _ts(str(f).replace(" ", "T")) if f else _ts(row.get("at"))


def intervals(samples: Sequence[Mapping[str, Any]], reqs: Sequence[Request], min_gap: timedelta = timedelta(minutes=5),
              max_gap: timedelta = timedelta(minutes=25)) -> list[dict[str, Any]]:
    """Consecutive sample pairs in the same session window (the reset unchanged, 10 min of
    slack) with a session rise >= 0, each with the API dollars (read / write / io) of every
    request between them and the weekly rise. Only intervals with tokens ("active") are kept."""
    pts = []
    for row in samples:
        t = _row_time(row)
        sp, sr = _meter(row, "session")
        wp, _ = _meter(row, "weekly")
        if t and sp is not None and sr is not None and wp is not None:
            pts.append((t, sp, sr, wp))
    pts.sort(key=lambda p: p[0])
    out = []
    i = 0
    for (ta, sa, ra, wa), (tb, sb, rb, wb) in zip(pts, pts[1:]):
        if not (min_gap <= tb - ta <= max_gap) or abs((rb - ra).total_seconds()) > 600 or sb < sa:
            continue
        while i < len(reqs) and reqs[i].ts <= ta:
            i += 1
        j = i
        f = {"read": 0.0, "write": 0.0, "io": 0.0}
        while j < len(reqs) and reqs[j].ts <= tb:
            for k, v in reqs[j].dollars().items():
                f[k] += v
            j += 1
        if sum(f.values()) > 0:
            out.append({"from": ta, "to": tb, "d_session": sb - sa, "d_weekly": wb - wa, **f})
    return out


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting. FitError if singular."""
    n = len(b)
    mtx = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(mtx[r][c]))
        if abs(mtx[p][c]) < 1e-12:
            raise FitError("the fit's normal equations are singular (too little variation in the data)")
        mtx[c], mtx[p] = mtx[p], mtx[c]
        for r in range(n):
            if r != c:
                f = mtx[r][c] / mtx[c][c]
                mtx[r] = [x - f * y for x, y in zip(mtx[r], mtx[c])]
    return [mtx[i][n] / mtx[i][i] for i in range(n)]


def fit(samples: Sequence[Mapping[str, Any]], reqs: Sequence[Request], prev: Mapping[str, Any], now: datetime,
        main_scans: Sequence[Scan] = (), min_n: int = 50, min_r2: float = 0.5) -> dict[str, Any]:
    """A new model from the samples and the requests: OLS of each interval's session rise on its
    API dollars by kind, with a constant (rounding, unlogged use):
        d_session = a·read$ + b·write$ + c·io$ + k
    -> weights per 1M reference tokens: cache_read = a·price(read), cache_write = b·price(1h write),
    input = c·price(input), output = c·price(output); weekly_per_session = Σ d_weekly / Σ d_session;
    compaction.base_tokens = the median context of the first request after each compaction in
    `main_scans` (else the previous value; summary/hand-off sizes are kept). FitError if fewer
    than min_n intervals, a coefficient <= 0 or R² < min_r2: nothing is stored then."""
    iv = intervals(samples, reqs)
    if len(iv) < min_n:
        raise FitError(f"only {len(iv)} active sample intervals (need {min_n})")
    xs = [[x["read"], x["write"], x["io"], 1.0] for x in iv]
    ys = [float(x["d_session"]) for x in iv]
    cols = list(zip(*xs))
    a = [[sum(p * q for p, q in zip(ci, cj)) for cj in cols] for ci in cols]
    b = [sum(p * y for p, y in zip(ci, ys)) for ci in cols]
    coef = _solve(a, b)
    mean = sum(ys) / len(ys)
    ss_tot = sum((y - mean) ** 2 for y in ys)
    ss_res = sum((y - sum(c * x for c, x in zip(coef, row))) ** 2 for row, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    if any(c <= 0 for c in coef[:3]):
        raise FitError(f"a non-positive coefficient (session-% per API dollar read/write/io = "
                       f"{coef[0]:.3g}/{coef[1]:.3g}/{coef[2]:.3g}): the data can't separate the token kinds")
    if r2 < min_r2:
        raise FitError(f"R² {r2:.2f} is below {min_r2} (n={len(iv)})")
    ds = sum(x["d_session"] for x in iv if x["d_session"] > 0)
    dw = sum(max(0.0, x["d_weekly"]) for x in iv if x["d_session"] > 0)
    if ds <= 0:
        raise FitError("no session rise in the sample intervals")
    ref = _price(str(prev.get("reference_model") or REFERENCE_MODEL))
    comp = dict(prev["compaction"])
    firsts = []
    for s in main_scans:
        for t in s.compactions:
            nxt = next((r for r in s.requests if r.ts > t), None)
            if nxt is not None:
                firsts.append(nxt.context)
    if firsts:
        comp["base_tokens"] = int(statistics.median(firsts))
    return validate({
        "schema": SCHEMA, "source": f"fit of {len(iv)} 15-min sample intervals", "fitted_at": now.isoformat(),
        "reference_model": prev.get("reference_model") or REFERENCE_MODEL,
        "weights": {"cache_read": _r(coef[0] * ref[P_READ], 4), "cache_write": _r(coef[1] * ref[P_W1H], 3),
                    "input": _r(coef[2] * ref[P_IN], 3), "output": _r(coef[2] * ref[P_OUT], 2)},
        "weekly_per_session": _r(dw / ds, 4), "cache_ttl_min": prev.get("cache_ttl_min", 60),
        "compaction": comp,
        "fit": {"n": len(iv), "r2": _r(r2, 3), "const_pct": _r(coef[3], 3),
                "pct_per_dollar": {"read": _r(coef[0], 4), "write": _r(coef[1], 4), "io": _r(coef[2], 4)},
                "data_from": iv[0]["from"].isoformat(), "data_to": iv[-1]["to"].isoformat(),
                "base_from_compactions": len(firsts)},
    })


def run_fit(days: int, projects_dir: str, main_session: Optional[str], now: datetime) -> dict[str, Any]:
    since = now - timedelta(days=days)
    prev = load()
    reqs = all_requests(projects_dir, since)
    scans = []
    if main_session:
        scans = [scan(p) for p, _m in _transcripts(projects_dir, main_session)]
    return fit(read_samples(since), reqs, prev, now, scans)


def registry_session(session: Optional[str]) -> str:
    """The task-manager session the CLI looks at: `session`, else the first project's of the registry
    (store.manager_sessions, rank order; phase 3b S3). None at all is a ValueError (D-235)."""
    if session:
        return session
    conn = store.connect()
    try:
        tms = store.manager_sessions(conn)
    finally:
        conn.close()
    if not tms:
        raise ValueError("no project has a task-manager session (projects.manager_session); pass --session")
    return str(tms[0]["session"])


def summary(m: Mapping[str, Any]) -> str:
    be = break_even(m)
    w = m["weights"]
    return (f"cost model ({m.get('source')}, fitted {m.get('fitted_at')}): per 1M {m['reference_model']} tokens "
            f"cache read {w['cache_read']} / cache write {w['cache_write']} / input {w['input']} / output "
            f"{w['output']} session-%, weekly = session x {m['weekly_per_session']}; break-even {be / 1000:.0f}k tokens "
            f"(a compaction there ~{compaction_cost(m, be):.1f} session-%; information only); clearing point "
            f"{clearing_point(m, 75_000, 53_000) / 1000:.0f}k for a start at 75k (53k of it written)")


# ---------------------------------------------------------------- CLI

def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="The task-manager's compaction timing and context cost (D-237/D-238).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("model", help="print the cost model in use and the break-even")
    f = sub.add_parser("fit", help="re-fit the cost model from the /usage samples and the transcripts")
    f.add_argument("--days", type=int, default=28, help="data window (default 28 days)")
    f.add_argument("--projects-dir", default=os.environ.get("KEEPALIVE_PROJECTS_DIR",
                                                            os.path.expanduser("~/.claude/projects")))
    f.add_argument("--store", action="store_true", help="store it (the audited action cost_model.set)")
    f.add_argument("--session", default=None, help="session id (default: the first project's task-manager)")
    z = sub.add_parser("sizes", help="the largest context and the lowest automatic compaction seen per model and "
                                     "Claude Code version (the clearing point's cap)")
    z.add_argument("--read", action="store_true", help="first read every transcript once and remember what it shows")
    z.add_argument("--projects-dir", default=txsource.host_projects_dir())
    c = sub.add_parser("context", help="the task-manager's context, cache and per-message costs (JSON)")
    c.add_argument("--session", default=None, help="session id (default: the first project's task-manager)")
    c.add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    now = datetime.now(UTC)
    try:
        if args.cmd == "model":
            m = load()
            print(json.dumps(m, indent=1))
            print(summary(m))
        elif args.cmd == "fit":
            m = run_fit(args.days, args.projects_dir, registry_session(args.session), now)
            print(json.dumps(m, indent=1))
            print(summary(m))
            if args.store:
                r = store_model(m)
                print(f"stored ({r.get('status')})")
            else:
                print("not stored (pass --store)")
        elif args.cmd == "sizes":
            if args.read:
                changed = note_sizes(read_sizes(args.projects_dir), "runner:sampler", "cli")
                print(f"read: {len(changed)} changed")
            for k, v in context_sizes().items():
                print(f"{k}: seen up to {v['high']:,}, " + (f"compacted by itself from {v['auto']:,}" if "auto" in v
                                                            else "never compacted by itself"))
        else:
            import keepalive
            sid = registry_session(args.session)
            path = getattr(keepalive, "transcript_path")(sid)
            print(json.dumps(context_block(path, now, days=args.days), indent=1, default=str))
    except FitError as e:
        print(f"fit failed: {e}", file=sys.stderr)
        return 1
    except store.DBError as e:
        print(store.handback_text(e) if e.not_saved else f"error: {e}", file=sys.stderr)
        return 1
    except (ValueError, OSError, txsource.TxError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
