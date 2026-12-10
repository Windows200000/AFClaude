#!/usr/bin/env python3
"""usage_split.py: the pure core of goal 12's usage split (docs/usage_split_plan.md §0, §3.1, §3.2, steps S2/S3;
D-138, D-140, D-266, D-308; mypy --strict, D-209). No DB, no files, no clock: the sampler (S2/S3) feeds it
transcript entries, typed-message rows and cost-model records as plain data.

  - `driver_of()`: who drove a session over time (auto = AFClaude typed or launched the prompt, owner =
    anything else that is a real prompt). A prompt matches a `typed_messages` row (same session, equal hash
    of the whitespace-normalised text, sent at most MATCH_WINDOW before the entry) -> that row's driver; no
    match -> owner. `driver_of_prefix()` is the history matcher for transcripts older than the record: the
    keep-alive prefix list decides (owner_words.KEEPALIVE_PREFIXES, a delivered inbox message is the owner's).
    Both return a `DriverTrack` carrying its `source` ("typed" | "prefix": never mixed silently);
    `DriverTrack.at(ts)` is the driver in force at a time, which is what a subagent's request (its own
    transcript) takes from its parent session. `classify()` is either matcher plus each prompt's verdict
    (`PromptDriver`), with `missed` set where the typed matcher found no row for a text the prefix list
    calls AFClaude's (a "missed send": the sampler logs and counts it, no alert).
  - `cost_of()`: one request's modeled cost in session-% from compact_timing's cost model (`per_token`, the
    API-price features by token kind, the 5-min and 1-h cache writes apart). A model with no price raises
    `UnpricedModel` (D-235): no default price.
  - `entry_cost()` / `call_record()` / `call_cost()`: the sampler's per-request costing (S3, §3.2): an assistant
    transcript entry, or one transcript-less call of AFClaude (a sampler Haiku call, the window-start ping,
    the token-refresh request; `call_record` keeps its usage and model, a call without a single-model usage
    is "unlogged"), in session-%.
  - `SplitTally` / `split_row()`: the costs of one sample interval by session and driver, turned into the
    sample row's `split` field (modeled session-% and request counts per category, calls inside `run`, the
    requests whose driver is unknown as `unattributed`: missing coverage is shown, §0). `window_sums()` adds
    the `split` fields of a window's intervals up (limit_ratio's window record v2).
  - `category_of()`: session class x driver -> the §0 table's category. `other_devices` is the residual no
    local transcript explains; it never comes out of `category_of`.

Real prompt = a non-sidechain, non-meta user entry with text that is not a tool result, an interrupt marker,
a compaction summary, a local command or a task notification, and whose origin kind is human or absent. A
`peer` or `task-notification` origin, a compaction summary and a local command (`/compact`, `<command-...>`,
`<local-command-...>`) never change the driver. An origin kind this module doesn't know raises
`SplitError` (D-235: new kinds must be classified, not guessed).
"""
from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compact_timing  # noqa: E402
import owner_words  # noqa: E402

UTC = timezone.utc
MATCH_WINDOW = timedelta(minutes=10)     # a typed row matches an entry at most this long after the send (§3.1)
SOURCE_TYPED = "typed"
SOURCE_PREFIX = "prefix"
HUMAN_ORIGINS = (None, "human")          # origin kinds of a prompt somebody typed
NOT_A_PROMPT_ORIGINS = ("peer", "task-notification")   # delivered by Claude Code, not typed by a driver
# Text starts of the entries that are local commands or notifications, not prompts (the sampler's list).
NOT_A_PROMPT_TEXT = ("<local-command", "<command-", "<system-reminder", "<task-notification",
                     owner_words.INTERRUPT_PREFIX, "/compact", "/clear")

Driver = Literal["auto", "owner"]
SessionClass = Literal["afclaude", "owner"]
Category = Literal["run", "continued", "design", "user_local", "other_devices"]
DRIVERS: tuple[Driver, ...] = ("auto", "owner")
CATEGORIES: tuple[Category, ...] = ("run", "continued", "design", "user_local", "other_devices")
_CATEGORY: dict[tuple[str, str], Category] = {("afclaude", "auto"): "run", ("owner", "auto"): "continued",
                                              ("afclaude", "owner"): "design", ("owner", "owner"): "user_local"}


class SplitError(ValueError):
    """The split can't be computed from this input (the message says why); the sample is aborted, not guessed."""


class UnpricedModel(SplitError):
    """A request's model has no price in compact_timing.PRICES: add it, then recompute (D-235)."""


@dataclass(frozen=True)
class TypedRow:
    """One `typed_messages` row (§3.1): a message AFClaude typed or launched with."""
    session: str
    sent_at: datetime
    driver: Driver
    text_hash: str


@dataclass(frozen=True)
class DriverChange:
    """The driver of a session from `at` on; `via` = typed (a matching row), unmatched (no row: the owner's)
    or prefix (the history matcher); `uuid` = the entry's uuid, for diagnostics."""
    at: datetime
    driver: Driver
    via: str
    uuid: str = ""


@dataclass(frozen=True)
class DriverTrack:
    """A session's driver changes, oldest first, and where they came from. `initial` is the driver in force
    before the first change (the sampler's carried-over state), None = unknown."""
    source: str
    changes: tuple[DriverChange, ...]
    initial: Optional[Driver] = None

    def at(self, ts: datetime) -> Driver:
        """The driver in force at `ts` (the latest change at or before it). Unknown -> SplitError (D-235)."""
        driver = self.initial
        for c in self.changes:
            if c.at > ts:
                break
            driver = c.driver
        if driver is None:
            raise SplitError(f"no driver known at {ts.isoformat()}: no prompt before it and no carried-over driver")
        return driver


# ---------------------------------------------------------------- the typed-message hash

def text_hash(text: str) -> str:
    """sha256 of the prompt text with whitespace normalised (runs of whitespace = one space, trimmed) and a
    `<pasted_content>` wrapper removed first: what a tmux-typed long text looks like in the transcript matches
    the text that was sent. The recorder (S2) must hash a sent message with this function."""
    return hashlib.sha256(" ".join(owner_words.unwrap_paste(text).split()).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- real prompts

def _when(e: Mapping[str, Any]) -> datetime:
    v = e.get("timestamp")
    if isinstance(v, str) and v:
        try:
            t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            t = None
        if t is not None:
            return t if t.tzinfo else t.replace(tzinfo=UTC)
    raise SplitError(f"a prompt entry {e.get('uuid')!r} has no readable timestamp")


def real_prompt(e: Mapping[str, Any]) -> Optional[str]:
    """The text of a transcript entry that is a real prompt (see the module doc), else None."""
    if e.get("type") != "user" or e.get("isSidechain") or e.get("isMeta") or e.get("isCompactSummary"):
        return None
    text = owner_words.prompt_text(e)
    if text is None or not text.strip() or text.lstrip().startswith(NOT_A_PROMPT_TEXT):
        return None
    origin = e.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind in NOT_A_PROMPT_ORIGINS:
        return None
    if kind not in HUMAN_ORIGINS:
        raise SplitError(f"entry {e.get('uuid')!r}: unknown origin kind {kind!r} (classify it in usage_split)")
    return text


def prefix_driver(text: str) -> Driver:
    """The history matcher (§3.1): AFClaude's texts start with a keep-alive prefix, except the owner's inbox
    message it delivers; everything else is the owner's."""
    t = owner_words.unwrap_paste(text).lstrip()
    if t.startswith(owner_words.INBOX_PREFIX):
        return "owner"
    return "auto" if t.startswith(owner_words.KEEPALIVE_PREFIXES) else "owner"


def _track(entries: Iterable[Mapping[str, Any]], initial: Optional[Driver], source: str,
           decide: Callable[[datetime, str], tuple[Driver, str]]) -> DriverTrack:
    changes: list[DriverChange] = []
    cur = initial
    for e in entries:
        text = real_prompt(e)
        if text is None:
            continue
        at = _when(e)
        if changes and at < changes[-1].at:
            raise SplitError(f"entries out of time order at {at.isoformat()}")
        driver, via = decide(at, text)
        if driver != cur:
            changes.append(DriverChange(at, driver, via, str(e.get("uuid") or "")))
            cur = driver
    return DriverTrack(source, tuple(changes), initial)


class _TypedMatcher:
    def __init__(self, session: str, rows: Iterable[TypedRow]) -> None:
        # only this session's rows can match (a row of another session is refused); each row matches once
        self.rows = sorted((r for r in rows if r.session == session), key=lambda r: r.sent_at)
        self.used: set[int] = set()

    def __call__(self, at: datetime, text: str) -> tuple[Driver, str]:
        h = text_hash(text)
        for i in range(len(self.rows) - 1, -1, -1):          # the latest send before the entry first
            r = self.rows[i]
            if i in self.used or r.sent_at > at or at - r.sent_at > MATCH_WINDOW or r.text_hash != h:
                continue
            self.used.add(i)
            return r.driver, SOURCE_TYPED
        return "owner", "unmatched"


class _PrefixMatcher:
    def __call__(self, at: datetime, text: str) -> tuple[Driver, str]:
        return prefix_driver(text), SOURCE_PREFIX


def driver_of(session: str, entries: Iterable[Mapping[str, Any]], typed: Iterable[TypedRow],
              initial: Optional[Driver] = None) -> DriverTrack:
    """The driver changes of `session`'s main transcript `entries` (file order, sidechain entries skipped)
    against the `typed` rows (any sessions; only this session's can match). Each real prompt matches the
    latest unused row with an equal hash sent at most MATCH_WINDOW before it (never one sent after it) and
    takes that row's driver; no match = owner. `initial` = the driver in force before the first entry."""
    return _track(entries, initial, SOURCE_TYPED, _TypedMatcher(session, typed))


def driver_of_prefix(entries: Iterable[Mapping[str, Any]], initial: Optional[Driver] = None) -> DriverTrack:
    """The same for history from before the typed-message record: the prompt-prefix list decides
    (`prefix_driver`); the track's source is "prefix", never to be mixed with a typed one."""
    return _track(entries, initial, SOURCE_PREFIX, _PrefixMatcher())


@dataclass(frozen=True)
class PromptDriver:
    """One real prompt's verdict (classify): its driver and `via` as in DriverChange; `missed` = no typed
    row matched although the text starts with a keep-alive prefix (prefix_driver says auto): an AFClaude
    send the record lacks (a send path around keepalive.fire), or the owner typing such a text. The
    caller logs and counts it (no alert: owner-typed prefixes, late queued prompts and the deploy
    changeover fire it falsely); the verdict stays the typed matcher's (owner), never guessed."""
    at: datetime
    uuid: str
    driver: Driver
    via: str
    missed: bool = False


def classify(session: str, entries: Iterable[Mapping[str, Any]], typed: Iterable[TypedRow],
             initial: Optional[Driver] = None, source: str = SOURCE_TYPED) -> tuple[DriverTrack, tuple[PromptDriver, ...]]:
    """driver_of (source "typed") or driver_of_prefix (source "prefix") plus every real prompt's verdict,
    in entry order: the sampler needs each prompt's driver (Haiku leaves out AFClaude's, D-131) and the
    typed matcher's cross-check against the keep-alive prefixes (`missed`)."""
    entries = list(entries)
    matcher: Callable[[datetime, str], tuple[Driver, str]]
    if source == SOURCE_TYPED:
        matcher = _TypedMatcher(session, typed)
    elif source == SOURCE_PREFIX:
        matcher = _PrefixMatcher()
    else:
        raise SplitError(f"unknown matcher source {source!r}")
    verdicts: list[tuple[datetime, Driver, str, bool]] = []

    def decide(at: datetime, text: str) -> tuple[Driver, str]:
        driver, via = matcher(at, text)
        verdicts.append((at, driver, via, via == "unmatched" and prefix_driver(text) == "auto"))
        return driver, via
    track = _track(entries, initial, source, decide)
    prompts = [e for e in entries if real_prompt(e) is not None]
    return track, tuple(PromptDriver(at, str(e.get("uuid") or ""), d, via, missed)
                        for e, (at, d, via, missed) in zip(prompts, verdicts))


# ---------------------------------------------------------------- category and cost

def category_of(session_class: SessionClass, driver: Driver) -> Category:
    """§0: AFClaude's session driven by AFClaude = run, the owner's session driven by AFClaude = continued,
    AFClaude's session driven by the owner = design, the owner's session driven by the owner = user_local."""
    cat = _CATEGORY.get((session_class, driver))
    if cat is None:
        raise SplitError(f"no category for session class {session_class!r} and driver {driver!r}")
    return cat


def cost_of(model: Mapping[str, Any], r: compact_timing.Request) -> float:
    """One request's cost in session-%: the cost model's per-token weights by kind for the request's model
    (`compact_timing.Request.cost`: cache reads, input, output, 1-h and 5-min cache writes). A model with no
    price raises UnpricedModel; nothing is defaulted."""
    try:
        return float(sum(r.cost(model).values()))
    except compact_timing.FitError as err:
        raise UnpricedModel(f"request at {r.ts.isoformat()} ({r.model}): {err}") from err



# ---------------------------------------------------------------- the split of a sample interval (S3)

SPLIT_VERSION = 1
LOCAL_CATEGORIES: tuple[Category, ...] = ("run", "continued", "design", "user_local")   # what a local transcript can give
UNLOGGED = "unlogged"            # a call kind's tally key for calls whose usage was not logged (listed, not costed)
PCT_DIGITS = 4


def cost_model_id(model: Mapping[str, Any]) -> str:
    """The id a sample's `split` names its cost model by: the model's fit time (the built-in one is
    "builtin:" + its time), so a refit shows in the data."""
    return ("builtin:" if str(model.get("source", "")).startswith("built-in") else "") + str(model["fitted_at"])


def _count(x: object) -> int:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def entry_cost(model: Mapping[str, Any], e: Mapping[str, Any]) -> Optional[tuple[datetime, float]]:
    """(time, session-%) of an assistant transcript entry carrying usage, else None (not an assistant entry,
    `<synthetic>`, no usage). An entry with token counts but no model or no time can't be priced or placed:
    SplitError (D-235); a model without a price: UnpricedModel."""
    if e.get("type") != "assistant":
        return None
    msg = e.get("message")
    if not isinstance(msg, dict) or msg.get("model") == "<synthetic>" or not isinstance(msg.get("usage"), dict):
        return None
    got = compact_timing.request_of(e)
    if got is None:
        u = msg["usage"]
        if any(_count(u.get(k)) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                          "cache_read_input_tokens")):
            raise SplitError(f"assistant entry {e.get('uuid')!r} carries usage but no model or time: can't be costed")
        return None
    return got[1].ts, cost_of(model, got[1])


def call_record(kind: str, at: datetime, out: Mapping[str, Any]) -> dict[str, Any]:
    """What to keep of one transcript-less call of AFClaude (`claude -p --output-format json`'s object `out`):
    {kind, at, model, usage} when the output names exactly one model (`modelUsage`'s key) and carries `usage`,
    else {kind, at, "unlogged": True}: the call can't be costed, the sample's split lists it as unlogged
    (nothing is guessed)."""
    mu, usage = out.get("modelUsage"), out.get("usage")
    if isinstance(mu, dict) and len(mu) == 1 and isinstance(usage, dict):
        cc = usage.get("cache_creation")
        return {"kind": kind, "at": at.isoformat(), "model": str(next(iter(mu))),
                "usage": {"input": _count(usage.get("input_tokens")),
                          "write": _count(usage.get("cache_creation_input_tokens")),
                          "write_5m": _count(cc.get("ephemeral_5m_input_tokens")) if isinstance(cc, dict) else 0,
                          "read": _count(usage.get("cache_read_input_tokens")),
                          "output": _count(usage.get("output_tokens"))}}
    return {"kind": kind, "at": at.isoformat(), UNLOGGED: True}


def call_cost(model: Mapping[str, Any], rec: Mapping[str, Any]) -> float:
    """Session-% of one `call_record` that is not unlogged (an unpriced model raises UnpricedModel)."""
    u = rec["usage"]
    write = _count(u.get("write"))
    r = compact_timing.Request(ts=datetime.fromisoformat(str(rec["at"])), model=str(rec["model"]),
                               input=_count(u.get("input")), write=write, write_5m=min(write, _count(u.get("write_5m"))),
                               read=_count(u.get("read")), output=_count(u.get("output")))
    return cost_of(model, r)


@dataclass
class SplitTally:
    """One sample interval's costs: per session and driver ("auto" | "owner" | "unknown": the driver was not
    known at the request's time) `[session-%, requests]`, the driver sources of the requests, and AFClaude's
    calls without a transcript (their cost is `run`'s)."""
    by_session: dict[str, dict[str, list[float]]] = field(default_factory=dict)
    sources: dict[str, int] = field(default_factory=dict)
    call_pct: float = 0.0
    calls: int = 0
    unlogged: dict[str, int] = field(default_factory=dict)

    def add(self, session: str, driver: Optional[Driver], source: Optional[str], pct: float) -> None:
        cell = self.by_session.setdefault(session, {}).setdefault(driver or "unknown", [0.0, 0])
        cell[0] += pct
        cell[1] += 1
        if driver is not None and source is not None:
            self.sources[source] = self.sources.get(source, 0) + 1

    def add_call(self, model: Mapping[str, Any], rec: Mapping[str, Any]) -> None:
        if rec.get(UNLOGGED):
            self.unlogged[str(rec.get("kind"))] = self.unlogged.get(str(rec.get("kind")), 0) + 1
            return
        self.call_pct += call_cost(model, rec)
        self.calls += 1


def split_row(tally: SplitTally, own: Callable[[str], bool], cost_model_id: str) -> dict[str, Any]:
    """The sample row's `split` field (v 1; additive): `session_pct` and `requests` per local category
    (session class x driver, category_of; `own(session)` = AFClaude's session), the calls without a
    transcript inside `run` (`calls`), the requests of unknown driver as `unattributed`, the driver
    sources (`driver_source`: typed | prefix | mixed | none) and the cost model's id. `other_devices` is
    the residual of a window (S4), not here."""
    pct = dict.fromkeys(LOCAL_CATEGORIES, 0.0)
    n = dict.fromkeys(LOCAL_CATEGORIES, 0)
    un_pct, un_n = 0.0, 0
    for sid, by in tally.by_session.items():
        cls: SessionClass = "afclaude" if own(sid) else "owner"
        for driver, (p, k) in by.items():
            if driver == "unknown":
                un_pct, un_n = un_pct + p, un_n + int(k)
            else:
                drv = next((d for d in DRIVERS if d == driver), None)
                if drv is None:
                    raise SplitError(f"unknown driver {driver!r} in the tally")
                cat = category_of(cls, drv)
                pct[cat] += p
                n[cat] += int(k)
    pct["run"] += tally.call_pct
    kinds = sorted(tally.sources)
    return {"v": SPLIT_VERSION, "cost_model": cost_model_id,
            "driver_source": kinds[0] if len(kinds) == 1 else ("mixed" if kinds else "none"),
            "sources": dict(sorted(tally.sources.items())),
            "session_pct": {c: round(v, PCT_DIGITS) for c, v in pct.items()}, "requests": n,
            "unattributed": {"session_pct": round(un_pct, PCT_DIGITS), "requests": un_n},
            "calls": {"n": tally.calls, "session_pct": round(tally.call_pct, PCT_DIGITS),
                      "unlogged": dict(sorted(tally.unlogged.items()))}}


def window_sums(splits: Iterable[Optional[Mapping[str, Any]]]) -> dict[str, Any]:
    """The window record's v2 fields from the `split` of each of its intervals (None = an interval from
    before S3 or a baseline: counted in `intervals`, not in `with_split`): per-category session-% sums,
    request counts, `unattributed`, the cost models and driver sources seen, and how many intervals carry a
    split. A split of another version raises SplitError (D-235: no guessing at fields)."""
    pct = dict.fromkeys(LOCAL_CATEGORIES, 0.0)
    n = dict.fromkeys(LOCAL_CATEGORIES, 0)
    un_pct, un_n, with_split, total = 0.0, 0, 0, 0
    models: set[str] = set()
    sources: set[str] = set()
    unlogged: dict[str, int] = {}
    for sp in splits:
        total += 1
        if sp is None:
            continue
        if sp.get("v") != SPLIT_VERSION:
            raise SplitError(f"split field of version {sp.get('v')!r}, expected {SPLIT_VERSION}")
        with_split += 1
        for c in LOCAL_CATEGORIES:
            pct[c] += float(sp["session_pct"][c])
            n[c] += int(sp["requests"][c])
        un_pct += float(sp["unattributed"]["session_pct"])
        un_n += int(sp["unattributed"]["requests"])
        models.add(str(sp["cost_model"]))
        sources.update(sp.get("sources") or {})
        for k, v in (sp["calls"].get("unlogged") or {}).items():
            unlogged[k] = unlogged.get(k, 0) + int(v)
    return {"session_pct": {c: round(v, PCT_DIGITS) for c, v in pct.items()}, "requests": n,
            "unattributed": {"session_pct": round(un_pct, PCT_DIGITS), "requests": un_n},
            "unlogged_calls": dict(sorted(unlogged.items())), "intervals": total, "with_split": with_split,
            "cost_models": sorted(models), "driver_sources": sorted(sources)}
