#!/usr/bin/env python3
"""
Usage data collector for AFClaude (run from cron every 15 min).

Goal: collect enough data to later build a model of expected usage, so the
keep-alive/dispatcher can aim at ~100% weekly usage without getting in the way
of normal work. Everything goes into the DB (formerly data/*.jsonl), one row per run.

Per run:
  - fresh /usage (`claude -p --no-session-persistence /usage`, local command,
    no model call): session + weekly %, reset times, raw text (incl. the
    "what's contributing" breakdown). If /usage does not refresh the cache,
    keepalive.refresh_usage_checked retries after one tiny token-refresh request;
    if it still did not refresh, that is an error (D-234/D-235): no row from the
    old cache, the run is aborted (see Failures below)
  - incremental scan of all transcripts (subagents included) since the last run:
    tokens by model (input / cache write / cache read / output / thinking),
    assistant turns, human prompts, limit hits, active sessions, split into
    "own" (keep-alive / AFClaude / probes) vs "other" (the user's normal work)
  - `claude agents` snapshot (counts by kind/status)
  - weekly cycle bookkeeping: every weekly reset seen is recorded, and `at`
    jobs are scheduled for reset-4min (pre_reset sample = how close the week
    got to 100%) and reset+6min (post_reset sample)
  - at most hourly PER active non-own session: one Haiku call judging that
    session's category (work/school/private-project/quick-question) and load,
    given that session's last 4 human prompts, the tokens generated in each
    gap between them (by model), and its total token usage since the last
    check (by model). A separate, purely algorithmic load estimate (model-
    weighted token volume vs. fixed thresholds) is computed and logged
    alongside Haiku's answer for comparison. Haiku's own cost is recorded too.
  - the AFClaude runs' fill-time rows (run_metrics.py, D-207): data/afclaude_runs.jsonl,
    recomputed until each run's row is final

Everything goes into the DB only (dashboard phase 2c/2d, D-161; telemetry.py, runner_state.py;
the old data/ files are frozen legacy copies): samples, the weekly series and the Haiku rows
through the actions.py appenders, the weekly cycles as records, the sampler state per entry.

Times in rows are UTC ISO plus Berlin-local convenience fields.

Failures (D-234/D-235, failstop.py): any failure or timeout is an error the owner sees (an ERROR
line in sampler.log = app_log, an alert) and pauses automation (automation_paused, until the owner
clears it; the sampler itself keeps sampling on later runs, it starts nothing). One before the
sample row is stored (the usage reading, `claude agents`, the ratio snapshot, ...) aborts the run:
no row, no state saved, so the next run re-reads the same transcript bytes. One after it (the
weekly-reset `at` jobs, the run rows, a Haiku call) still saves the state (else the next run would
count the activity twice), then raises the error. No degraded fallbacks, no swallowed exceptions.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import datadir  # noqa: E402  (AFCLAUDE_DATA, no default: phase 5e G1, the data folder is not next to the code)
import keepalive as ka  # noqa: E402  (usage cache parsing, scrubbed env)
import txsource  # noqa: E402  (the reader switch, K4: AFCLAUDE_READERS=bridge reads the transcripts through the kit)
import worker_carry  # noqa: E402  (D-340: lines of a carried worker's copy are not counted again)
import host  # noqa: E402  (host calls: local on the host, the SSH bridge inside the container)
import limit_ratio  # noqa: E402  (session->weekly ratio snapshot, kept per-sample)
import usage_stale  # noqa: E402  (stale /usage cache: rows marked, consumers ignore them)
import telemetry  # noqa: E402  (phase 2c: every row also goes into the DB, dual-write)
import runner_state  # noqa: E402  (phase 2d: the sampler state and log lines too)
import failstop  # noqa: E402  (D-234/D-235: every failure is an error the owner sees)
import claude_auth  # noqa: E402  (D-320: an expired Claude login is told apart)
import prompts as prompt_registry  # noqa: E402  (phase 4a; "prompts" is a local name here)
import chat_run  # noqa: E402  (D-417: the runs started in chat)
import owner_words  # noqa: E402  (a message typed while a turn was running)
import usage_split  # noqa: E402  (goal 12: who drove a turn, the typed-message matcher, the per-request costs)
import compact_timing  # noqa: E402  (the stored cost model: usage split S3)

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
DATA = datadir.import_dir()     # AFCLAUDE_DATA, no default (D-180; 5e G1)
STATE = os.path.join(DATA, "sampler_state.json")
SAMPLES = os.path.join(DATA, "samples.jsonl")
HAIKU_LOG = os.path.join(DATA, "haiku.jsonl")
CYCLES = os.path.join(DATA, "weekly_cycles.json")
OWN_LIST = os.path.join(DATA, "own_sessions.txt")   # names the own-session list: the DB (runner_state.own_sessions; `runner_state.py own add`)
PROJECTS = os.path.expanduser("~/.claude/projects")

HAIKU_EVERY = timedelta(minutes=55)
CALLS_SEEN = 200                     # pings / token-refresh requests already consumed, kept in the state
RECENT_MSGS = 300                    # message ids kept in the state for the cost of streamed repeats (usage split §3.2)
# What a split that is not complete does (an entry that can't be costed, unreadable call state): the row is
# stored either way; True = the error is raised after it (alert + pause, D-235), False = a WARNING line in the
# log only. The one switch for that choice. A model without a price is not under it: it only warns (D-382,
# warn_unpriced: a log line and one owner notice per model; no alert, no pause).
SPLIT_FAILURES_PAUSE = True
UNPRICED_SUBJECT = "usage split: a model has no price"
UNPRICED_SOURCE = "sampler:unpriced-model:"   # + the model: the notice's dedupe key (one notice per model, D-382)
SAMPLER_ACTOR = "runner:sampler"
DRIVER_KEEP = timedelta(hours=24)    # per-session driver changes kept in the state (usage split §3.1)
RECENT = timedelta(hours=6)          # sessions shown to Haiku
# the last marker: the cwd of the bridge's one-shot `claude -p` calls (host.headless_cwd, which
# replaced <repo>/data; their transcripts (rc-send) must stay "own", not count as the owner's)
OWN_CWD_MARKERS = ("/work/AFClaude", "AFClaude", "/.local/state/afclaude/")
# session names of AFClaude's launches: the tmux / Remote Control names (ka-<id8>; afc-..., 3b S2) and older ones
OWN_NAME_RE = re.compile(r"^(ka-|afc-|task-manager keep-alive|guard-bypass-test|RC PoC test|"
                         r"limit continue test)", re.I)


def now_utc():
    return datetime.now(UTC)


def append(path, row):
    """Store the row: path names its kind (samples, weekly series, Haiku); the live path is the
    DB only (telemetry.record; a DB failure goes to the fallback file, §7.8), another path a
    side file."""
    line = json.dumps(row, default=str)
    kind = telemetry.BY_FILE.get(os.path.basename(path))
    if kind is None:
        raise ValueError(f"not a telemetry path: {path}")
    return telemetry.record(kind, line, path, actor="runner:sampler")


def local_fields(t):
    lt = t.astimezone(BERLIN)
    return {"berlin": lt.strftime("%Y-%m-%d %H:%M"), "weekday": lt.strftime("%a"), "hour": lt.hour}


# ------------------------------------------------------------------ usage

def usage_now(t=None):
    """/usage (with the shared retry, keepalive.refresh_usage_checked) -> the row's usage dict.
    A refresh that failed raises failstop.Failed (D-234/D-235: no row from an old cache)."""
    t = t or now_utc()
    res = ka.refresh_usage_checked(cwd=host.headless_cwd(), now=t)
    rc, out = res["rc"], res["out"]
    if not res.get("ok") or not res.get("usage"):
        raise failstop.Failed(ka.usage_failure_subject(res), ka.usage_failure_detail(res))
    u = res["usage"] or {}
    row = {"rc": rc, "fetched_at": u.get("fetched_at")}
    for k in ("session", "weekly"):
        if k in u:
            row[k] = u[k]
    row["stale"] = usage_stale.is_stale(u.get("fetched_at"), t)
    if row["stale"] and u.get("fetched_at"):
        row["stale_min"] = round((t - u["fetched_at"]).total_seconds() / 60)
    if res["retried"]:
        row["refresh_retry"] = {"ok": res["ok"], "poke": res["poke"]}
    row["text"] = out.strip()[:3000]
    try:
        if host.in_container():
            cache = host.usage_cache()
        else:
            with open(ka.CLAUDE_JSON) as fh:
                cache = json.load(fh).get("cachedUsageUtilization", {})
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise failstop.Failed("usage cache unreadable", f"{type(e).__name__}: {e}"[:300]) from None
    raw = cache.get("utilization", {})
    row["limits_raw"] = raw.get("limits")
    row["extra_usage_enabled"] = (raw.get("extra_usage") or {}).get("is_enabled")
    return row


# ------------------------------------------------------------------ transcripts

def session_of(path):
    """<proj>/<uuid>.jsonl or <proj>/<uuid>/subagents/<x>.jsonl -> (uuid, is_subagent)"""
    rel = os.path.relpath(path, PROJECTS).split(os.sep)
    if len(rel) == 2:
        return rel[1][:-6], False
    return rel[1], True


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def merge_tok(dst, model, u):
    tk = dst.setdefault(model or "?", {"in": 0, "cache_w": 0, "cache_r": 0, "out": 0, "think": 0})
    tk["in"] += u.get("input_tokens") or 0
    tk["cache_w"] += u.get("cache_creation_input_tokens") or 0
    tk["cache_r"] += u.get("cache_read_input_tokens") or 0
    tk["out"] += u.get("output_tokens") or 0
    tk["think"] += (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0


def model_weight(model):
    """Rough per-model weighting so token volume is comparable across models."""
    m = (model or "").lower()
    if "opus" in m:
        return 3.0
    if "haiku" in m:
        return 0.3
    return 1.0  # sonnet and anything unrecognized


def weighted_tokens(tok_by_model):
    return sum(model_weight(model) * ((tk.get("out") or 0) + (tk.get("think") or 0))
               for model, tk in (tok_by_model or {}).items())


def algo_load(weighted):
    if weighted < 2000:
        return "light"
    if weighted < 15000:
        return "medium"
    return "heavy"


# ------------------------------------------------------------------ who drove a turn (usage split S2)

def _ts(v):
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class _Typed:
    """The typed_messages rows the driver matcher needs, read once per scan (store.typed_messages;
    the DB connection opened on first use), and the runs started in chat (keepalive's records, D-417). A
    DB failure raises (D-235: no match guessed)."""
    def __init__(self):
        self.handled = None
        self.conn = None
        self.since = None

    def _connect(self):
        if self.conn is None:
            import store
            self.conn = store.connect()
            self.since = store.typed_since(self.conn)
        return self.conn

    def record_since(self):
        self._connect()
        return self.since

    def rows(self, sid, since):
        import store
        return [usage_split.TypedRow(r["session_id"], _ts(r["sent_at"]), r["driver"], r["text_sha256"])
                for r in store.typed_messages(self._connect(), sid, since)]

    def chat_starts(self, sid):
        """The times of the owner's messages in this session that started a run (chat_run.owner_start)."""
        if self.handled is None:
            self.handled = runner_state.read_json(runner_state.live_path("keepalive")).get("handled") or {}
        return sorted(t for t in (chat_run.owner_start(k, r, sid) for k, r in self.handled.items()) if t)

    def close(self):
        if self.conn is not None:
            self.conn.close()


def apply_chat_starts(meta, starts, times, now):
    """A run started in chat (D-417) is recorded some minutes after the owner's message that started it, so
    a scan may have read that message before (`times`: the prompts of this chunk): the driver turns to
    AFClaude at the message's time now, up to the owner's next prompt (meta["owner_at"]: their times). What
    was counted up to that scan stays the owner's chat. Each start once (meta["chat_start"]: the last one
    seen). A session without "owner_at" (no owner's prompt read since the sampler keeps them): where such a
    start's run ended is unknown, so it stays the owner's chat it was counted as."""
    rows, seen = meta.setdefault("drivers", []), _ts(meta.get("chat_start"))
    if starts and "owner_at" not in meta:       # (one in this chunk: classify sees it)
        meta["chat_start"] = max(starts + [seen] if seen else starts).isoformat()
        return
    for s in starts:
        if s < now - DRIVER_KEEP or (seen is not None and s <= seen):
            continue
        meta["chat_start"] = s.isoformat()
        if times and min(times) <= s:
            continue                            # in this chunk: classify sees it
        i = sum(1 for r in rows if _ts(r["at"]) <= s)
        rows.insert(i, {"at": s.isoformat(), "driver": "auto", "via": usage_split.VIA_CHAT_RUN,
                        "source": usage_split.SOURCE_TYPED})
        nxt = next((t for t in meta.get("owner_at") or [] if _ts(t) > s), None)
        if nxt is not None and (i == len(rows) - 1 or _ts(rows[i + 1]["at"]) > _ts(nxt)):
            rows.insert(i + 1, {"at": nxt, "driver": "owner", "via": "unmatched", "source": usage_split.SOURCE_TYPED})
        elif i == len(rows) - 1:
            meta["driver"] = "auto"


def track_driver(sid, meta, entries, typed, now, problems, note=None):
    """Update the session's driver state from this chunk of its main transcript (docs/usage_split_plan.md
    §3.1): each real prompt matched against typed_messages (usage_split.classify; prompts from before the
    record started go through the prefix matcher, labelled source "prefix", never mixed silently with
    "typed"). State: meta["driver"] (in force now), meta["drivers"] (changes of the last DRIVER_KEEP:
    at, driver, via, source), meta["owner_at"] (the owner's prompts of that time) and meta["driver_before"] / ["driver_before_source"] (in force before the
    oldest kept one). A classification error (usage_split.SplitError: an unknown origin kind, an entry
    without a time, out of order) goes into `problems` (the sampler reports it after the row, D-235); after
    an error the driver is unknown (a None change) until the next prompt. An AFClaude-prefixed prompt without a
    typed row (a "missed send") is no error: a logged line and meta["missed_sends"] (a count, for S3 to decide on). -> the uuids of the chunk's prompts that
    AFClaude typed (driver auto), which Haiku leaves out (D-131). The owner's message that started a run in
    chat is AFClaude's from there on (D-417, apply_chat_starts), but stays one of the owner's prompts."""
    since = typed.record_since()
    cut = _ts(since) if since else None
    if cut is None:                             # nothing recorded yet: the whole chunk is history
        old, new = entries, []
    else:
        old, new = [], []
        for e in entries:
            t = _ts(e.get("timestamp")) if e.get("timestamp") else None
            (old if t is not None and t < cut else new).append(e)
    auto = set()
    rows = meta.setdefault("drivers", [])
    try:
        starts = typed.chat_starts(sid)
        apply_chat_starts(meta, starts, [t for t in (_ts(e.get("timestamp")) for e in entries if e.get("timestamp")
                                                     and usage_split.real_prompt(e) is not None) if t], now)
        cur = meta.get("driver")
        verdicts = []
        for part, source in ((old, usage_split.SOURCE_PREFIX), (new, usage_split.SOURCE_TYPED)):
            if not any(usage_split.real_prompt(e) is not None for e in part):
                continue
            typed_rows = []
            times = [t for t in (_ts(e.get("timestamp")) for e in part
                                 if e.get("timestamp") and usage_split.real_prompt(e) is not None) if t]
            if source == usage_split.SOURCE_TYPED and times:   # (a prompt without a time: classify raises)
                typed_rows = typed.rows(sid, min(times) - usage_split.MATCH_WINDOW)
            track, prompts = usage_split.classify(sid, part, typed_rows, cur, source, starts)
            for c in track.changes:
                rows.append({"at": c.at.isoformat(), "driver": c.driver, "via": c.via, "source": source})
                cur = c.driver
            verdicts += prompts
        for v in verdicts:
            if v.driver == "auto" and v.via != usage_split.VIA_CHAT_RUN:
                auto.add(v.uuid)
            if v.driver == "owner":
                meta.setdefault("owner_at", []).append(v.at.isoformat())   # for apply_chat_starts
            if v.missed:    # no error: owner-typed or pasted prefixes, a queued prompt landing late, the deploy changeover
                meta["missed_sends"] = meta.get("missed_sends", 0) + 1
                (note or log)(f"usage split: missed send, session {sid[:8]}, entry {v.uuid} at {v.at.isoformat()}: "
                    "AFClaude prefix without a typed_messages row (counted in the session's missed_sends)")
    except usage_split.SplitError as e:
        times = [t for t in (_ts(x.get("timestamp")) for x in entries if x.get("timestamp")) if t]
        rows.append({"at": (min(times) if times else now).isoformat(), "driver": None, "via": "error",
                     "source": None})
        cur = None
        problems.append(("usage split: the driver of a session could not be classified",
                         f"session {sid[:8]}: {e}"))
    meta["driver"] = cur
    keep = now - DRIVER_KEEP
    if meta.get("owner_at"):
        meta["owner_at"] = [t for t in meta["owner_at"] if _ts(t) >= keep]
    while rows and _ts(rows[0]["at"]) < keep:
        r = rows.pop(0)
        meta["driver_before"], meta["driver_before_source"] = r["driver"], r["source"]
    return auto


def driver_at(meta, ts):
    """The driver of a session at `ts` and its source (typed | prefix): what a subagent request (its
    own transcript, parent = this session) takes (§3.1). Unknown (no prompt seen before `ts`, or the
    classification failed and no prompt came since) -> usage_split.SplitError (D-235: never guessed)."""
    driver, source = meta.get("driver_before"), meta.get("driver_before_source")
    for r in meta.get("drivers") or []:
        if _ts(r["at"]) > ts:
            break
        driver, source = r["driver"], r["source"]
    if driver is None:
        raise usage_split.SplitError(f"no driver known at {ts.isoformat()}")
    return driver, source


def rebase_offsets(offsets):
    """The offsets of a state restored from a host with another home (its paths lie under that home's
    .claude/projects), under this host's PROJECTS: the same transcripts, not new ones."""
    mark = os.sep + os.path.join(".claude", "projects") + os.sep
    for path in [p for p in offsets if mark in p and not p.startswith(PROJECTS + os.sep)]:
        off = offsets.pop(path)
        offsets.setdefault(os.path.join(PROJECTS, path.partition(mark)[2]), off)


def scan(st, baseline, problems=None, tally=None, only=None, context=None):
    """Read only bytes appended since the last run. Main transcripts first, so a session's driver
    (track_driver) is current before its subagents' requests are read. `problems`: where the driver
    tracking's errors go (the caller reports them after the row; None = a throwaway list). `tally`
    (usage_split.SplitTally): every request is added to it with its session and its driver at its own
    time (usage split S3, §3.2; None = not tallied); it is priced later (usage_split.split_row), so a
    model without a price never aborts the scan. A streamed message repeats its id with a growing
    output: only the growth is added (st["recent_msgs"]: id -> the output already counted, the last
    RECENT_MSGS, also across runs), like compact_timing.scan keeps the largest. `only` (since, until; ISO
    text, a recount with a state of its own, recount()): only what was written in that time is counted, from
    the transcripts touched since, each entry once (a transcript a restore copied is there twice). `context`
    (compact_timing.SizeTally): gets every entry, for the clearing point's cap."""
    problems = [] if problems is None else problems
    offsets = st.setdefault("offsets", {})
    sessions = st.setdefault("sessions", {})   # uuid -> {title, cwd, last_activity, own, driver...}
    agg = {}
    seen_ids = set()
    typed = _Typed()
    try:
        out = _scan(st, baseline, problems, offsets, sessions, agg, seen_ids, typed, tally, only, context)
        msgs = st.get("recent_msgs")
        while msgs and len(msgs) > RECENT_MSGS:
            del msgs[next(iter(msgs))]
        return out
    finally:
        typed.close()


def _scan(st, baseline, problems, offsets, sessions, agg, seen_ids, typed, tally=None, only=None, context=None):
    now = now_utc()
    rebase_offsets(offsets)
    sizes = txsource.scan_listing(PROJECTS, False) if txsource.bridge_on() else None
    local = {} if sizes is not None else txsource.local_scan(PROJECTS, False)
    paths = list(local if sizes is None else sizes)
    if only:
        times = {os.path.join(PROJECTS, *r.split("/")): m for r, (_s, m) in txsource.listing().items()} if sizes is not None \
            else {p: os.path.getmtime(f) for p, f in local.items()}
        now, cut = _ts(only[1]), _ts(only[0])
        paths = [p for p in paths if times.get(p, 0) >= int(cut.timestamp())]
    for path in sorted(paths, key=lambda p: (session_of(p)[1], p)):
        try:
            size = sizes[path] if sizes is not None else os.path.getsize(local[path])
        except OSError:
            continue
        off = offsets.get(path, 0)
        if size < off:
            off = 0
        if size == off:
            continue
        sid, is_sub = session_of(path)
        meta = sessions.setdefault(sid, {})
        if sizes is not None:
            chunk = txsource.read_scan_chunk(PROJECTS, path, off, size)
        else:
            with open(local[path], "rb") as fh:
                fh.seek(off)
                chunk = fh.read(size - off)
        # only consume complete lines
        last_nl = chunk.rfind(b"\n")
        if last_nl < 0:
            continue
        offsets[path] = off + last_nl + 1
        a = agg.setdefault(sid, {"tokens": {}, "assistant_turns": 0, "human_prompts": 0, "auto_prompts": 0,
                                 "limit_hits": 0, "subagent_turns": 0, "last_ts": None})
        entries = []
        for line in chunk[:last_nl].splitlines():
            try:
                e = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(e, dict) and not (is_sub and worker_carry.carried_line(path, e)):     # counted where written
                entries.append(e)
                if context is not None:
                    context.add(path, e)
        typed_auto = set() if is_sub else track_driver(sid, meta, entries, typed, now, problems,
                                                              (lambda line: None) if only else None)
        for e in entries:
            e = owner_words.queued_prompt(e) or e       # typed while a turn was running
            t = e.get("type")
            if t == "custom-title":
                meta["title"] = e.get("customTitle")
            elif t == "agent-name" and not meta.get("title"):
                meta["title"] = e.get("agentName")
            elif t == "ai-title" and not meta.get("title"):
                meta["title"] = e.get("aiTitle")
            if e.get("cwd") and not is_sub:
                meta["cwd"] = e["cwd"]
            ts = e.get("timestamp")
            if only:
                if not ts or not cut < _ts(ts) <= now or (e.get("uuid") and e["uuid"] in seen_ids):
                    continue
                seen_ids.add(e.get("uuid"))
            if ts and (not a["last_ts"] or ts > a["last_ts"]):
                a["last_ts"] = ts
            m = e.get("message") or {}
            if t == "assistant":
                if m.get("model") == "<synthetic>":
                    if e.get("error") == "rate_limit":
                        a["limit_hits"] += 1
                    continue
                if tally is not None:
                    tally_request(tally, st.setdefault("recent_msgs", {}), sid, meta, e)
                mid = m.get("id")
                if mid in seen_ids:     # streamed messages repeat the same id
                    continue
                seen_ids.add(mid)
                a["subagent_turns" if is_sub else "assistant_turns"] += 1
                u = m.get("usage") or {}
                model = m.get("model") or "?"
                merge_tok(a["tokens"], model, u)
                merge_tok(meta.setdefault("pending", {}), model, u)
                merge_tok(meta.setdefault("tokens_since_haiku", {}), model, u)
            elif t == "user" and not is_sub and not e.get("isMeta") and not e.get("toolUseResult"):
                c = m.get("content")
                txt = text_of(c)
                if txt and not txt.lstrip().startswith(("<local-command", "<command-", "<system-reminder", "<task-notification")) \
                        and not (isinstance(c, list) and any(x.get("type") == "tool_result" for x in c if isinstance(x, dict))):
                    if e.get("uuid") and e["uuid"] in typed_auto:
                        a["auto_prompts"] += 1
                        continue        # AFClaude typed it: not one of the owner's prompts, nor for Haiku (D-131, §3.1)
                    a["human_prompts"] += 1
                    prompts = meta.setdefault("prompts", [])
                    gaps = meta.setdefault("gaps", [])
                    if prompts:
                        gaps.append(meta.get("pending", {}))
                    meta["pending"] = {}
                    prompts.append({"ts": ts, "text": txt.strip()[:300]})
                    if len(prompts) > 4:
                        prompts[:] = prompts[-4:]
                    if len(gaps) > 3:
                        gaps[:] = gaps[-3:]
        if a["last_ts"]:
            meta["last_activity"] = a["last_ts"]
    mark_own(sessions)
    if baseline:
        return None
    return agg


def mark_own(sessions):
    """Each session's "own" flag: listed as AFClaude's own (driven_sessions kind 'own', D-161), any
    session AFClaude drove (a stalled one it continues stays the user's) or one of its "cleared"
    chain (D-328: after a /clear the new id's transcript may carry no title,
    runner_state.driven_family_ids), an own working directory or an own title/agent name. A failed
    DB read raises (driven_family_ids)."""
    own_extra = runner_state.own_sessions(OWN_LIST) | runner_state.driven_family_ids()
    for sid, meta in sessions.items():
        meta["own"] = (sid in own_extra
                       or any(mk in (meta.get("cwd") or "") for mk in OWN_CWD_MARKERS)
                       or bool(OWN_NAME_RE.match(meta.get("title") or "")))


def summarize(agg, sessions):
    out = {"own": {}, "other": {}}
    for sid, a in agg.items():
        bucket = out["own" if sessions.get(sid, {}).get("own") else "other"]
        bucket.setdefault("sessions_active", 0)
        if a["assistant_turns"] or a["subagent_turns"] or a["human_prompts"] or a["auto_prompts"]:
            bucket["sessions_active"] += 1
        for k in ("assistant_turns", "subagent_turns", "human_prompts", "auto_prompts", "limit_hits"):
            bucket[k] = bucket.get(k, 0) + a[k]
        for model, tk in a["tokens"].items():
            bt = bucket.setdefault("tokens", {}).setdefault(model, {})
            for k, v in tk.items():
                bt[k] = bt.get(k, 0) + v
    return out


# ------------------------------------------------------------------ agents

def tally_request(tally, msgs, sid, meta, e):
    """Add an assistant entry's request to the tally at the driver in force at its own time (a subagent
    takes its parent session's). A repeat of a streamed message id counts only the output it grew by
    (`msgs`: id -> output counted so far); an unknown driver (no prompt seen yet, or a classification
    error, already reported) is shown as unattributed; an entry that can't be costed marks the split."""
    try:
        got = usage_split.entry_request(e)
    except usage_split.SplitError as err:
        tally.fail(str(err))
        return
    if got is None:
        return
    key, req = got
    old = msgs.pop(key, None)
    msgs[key] = max(req.output, old or 0)      # re-inserted: the newest ids stay
    if old is not None:
        if req.output <= old:
            return
        req = compact_timing.Request(ts=req.ts, model=req.model, output=req.output - old)
    try:
        driver, source = driver_at(meta, req.ts)
    except usage_split.SplitError:
        driver, source = None, None
    tally.add(sid, driver, source, req, more=old is not None)


def pending_calls(st):
    """(the calls without a transcript not consumed yet [(id, record)], None) or (None, the reason): the
    window-start pings and token-refresh requests by identity (ka.auto_calls_pending, st["calls_seen"]),
    without the history before the first run that keeps `calls_seen` (those are seeded, not counted)."""
    try:
        got = ka.auto_calls_pending(set(st.get("calls_seen") or []))
    except Exception as e:   # noqa: BLE001 - reported after the row (split_failures), the split marked
        return None, f"the window-ping / token-refresh state could not be read: {type(e).__name__}: {e}"
    return got, None


def split_field(st, tally, cost_model):
    """-> (the sample row's `split` field, the ids of the pings and token-refresh requests it consumed or
    None). usage_split.split_row (docs/usage_split_plan.md §3.2): this interval's requests by category
    plus AFClaude's calls without a transcript (the sampler's own Haiku calls since its last row,
    st["calls"]; the pings and token-refresh requests not consumed yet): their cost goes to `run`, one
    that logged no usage is listed as unlogged. Nothing raises for a failure of the split: it is marked
    incomplete (unpriced tokens kept, `problems`) and split_failures reports it after the row."""
    got, why = pending_calls(st)
    if why:
        tally.fail(why)
    elif "calls_seen" in st:
        for _id, rec in got:
            tally.add_call(rec)
    for rec in st.get("calls") or []:
        tally.add_call(rec)
    sessions = st["sessions"]
    split = usage_split.split_row(tally, lambda sid: bool(sessions.get(sid, {}).get("own")), cost_model)
    return split, None if got is None else [i for i, _ in got]


def split_failures(split):
    """[(subject, detail)] for a split that is not complete for a reason other than a model without a price:
    entries and states that could not be costed or read. Raised after the row (D-235) when
    SPLIT_FAILURES_PAUSE, else only logged by the caller. An unpriced model is warn_unpriced's (D-382)."""
    return [("usage split: the split of a sample is incomplete", reason) for reason in split["problems"]]


def unpriced_models(split):
    """{model: requests} of the split's models without a price (their raw tokens are kept in split.unpriced)."""
    return {m: sum(c["requests"] for c in cats.values()) for m, cats in sorted(split["unpriced"].items())}


def unpriced_notice(model):
    """(title, text) of the owner's notice about a Claude model without a price (D-382; plain words with what
    happened, what it means and what they can do, D-345/D-347). The model is named only when its name reads
    as plain words (actions.notice_unreadable)."""
    import actions
    named = f"a Claude model AFClaude has no price for yet ({model})" if not actions.notice_unreadable("", model) \
        else "a Claude model AFClaude has no price for yet"
    return ("A new Claude model is not in AFClaude's price list yet",
            f"Your Claude usage now includes {named}. AFClaude keeps working as usual; nothing was paused.\n"
            "What it means: AFClaude splits your usage into its own work and yours. Until this model has a price, "
            "its usage is left out of that split, so the split reads too low. The raw numbers are kept, so the "
            "split can be worked out again once the price is there.\n"
            "What you can do: ask the task-manager to add the price for this model. This notice comes once per "
            "new model.")


def warn_unpriced(split):
    """D-382: a model without a price only warns, the sample and AFClaude go on: a WARNING line every sample and,
    once per model, a notice for the owner on the dashboard (notice.post_once; its source is the dedupe key, so
    a model noticed before, shown or dismissed, is not posted again). No alert, no pause.
    -> [(subject, detail)] when the notice could not be posted (an error like any other, D-235)."""
    models = unpriced_models(split)
    if not models:
        return []
    what = "; ".join(f"{m}: {n} request(s)" for m, n in models.items())
    log(f"WARNING: {UNPRICED_SUBJECT}: {what}. Add it to compact_timing.PRICES; the sample row keeps the raw "
        "tokens in split.unpriced, so the split can be recomputed (D-382: a warning, nothing paused)")
    import actions
    import store
    try:
        conn = store.connect()
        try:
            for m in models:
                title, text = unpriced_notice(m)
                got = actions.perform(conn, "notice.post_once",
                                      {"title": title, "text": text, "source": UNPRICED_SOURCE + m[:200]},
                                      actor=SAMPLER_ACTOR, via="runner")
                if got["posted"]:
                    log(f"usage split: owner notice #{got['notice']['id']} posted for the unpriced model {m}")
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - an error after the row (D-235), not swallowed
        return [("usage split: the notice about a model without a price could not be posted",
                 f"{type(e).__name__}: {e}")]
    return []


def agents_snapshot():
    """Counts of `claude agents` rows by kind:status. A failure raises failstop.Failed."""
    try:
        r = host.run_on_host(["claude", "agents", "--json"], timeout=60, env=ka.SCRUBBED_ENV)
        if r.returncode != 0:
            raise OSError(f"rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
        rows = json.loads(r.stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        raise failstop.Failed("`claude agents` snapshot failed", f"{type(e).__name__}: {e}"[:300]) from None
    snap = {}
    for a in rows:
        key = f"{a.get('kind')}:{a.get('status') or a.get('state')}"
        snap[key] = snap.get(key, 0) + 1
    return snap


# ------------------------------------------------------------------ weekly cycles

def track_cycle(usage, t, tag):
    """The weekly cycle bookkeeping (the DB) and its pre/post-reset `at` jobs. -> None, or the
    error text if an `at` job could not be scheduled (main raises it after the state is saved)."""
    w = usage.get("weekly") or {}
    if not w.get("resets_at"):
        return None
    cycles = telemetry.read_cycles(CYCLES)   # the DB (D-161)
    # resets_at jitters by milliseconds between fetches -> round to the minute
    r0 = w["resets_at"] + timedelta(seconds=30)
    key = r0.replace(second=0, microsecond=0).isoformat()
    c = cycles.setdefault(key, {"reset_at": key, "first_seen": t.isoformat(), "samples": 0,
                                "max_pct": 0, "scheduled": False})
    c["samples"] += 1
    c["max_pct"] = max(c["max_pct"], w["percent"])
    c["last_pct"], c["last_at"] = w["percent"], t.isoformat()
    if tag == "pre_reset":
        c["pre_reset_pct"], c["pre_reset_at"] = w["percent"], t.isoformat()
    if tag == "post_reset":
        # the previous cycle ended; this sample belongs to the new cycle
        prev = [k for k in cycles if k < key]
        if prev:
            cycles[max(prev)]["post_reset_seen_at"] = t.isoformat()
    if not c["scheduled"]:
        reset = datetime.fromisoformat(key)
        ok = True
        for label, when in (("pre_reset", reset - timedelta(minutes=4)),
                            ("post_reset", reset + timedelta(minutes=6))):
            if when <= t:
                continue
            at_time = when.astimezone(UTC).strftime("%Y%m%d%H%M")
            cmd = f"python3 {os.path.join(HERE, 'usage_sampler.py')} --tag {label} >> {os.path.join(DATA, 'sampler.log')} 2>&1\n"
            # a sample a runner restart cut off is taken again (phase 3a S4): it only reads and records
            r = subprocess.run(["at", "--on-interrupt", "rerun", "-t", at_time], input=cmd, text=True,
                               capture_output=True, env=ka.at_env())
            ok = ok and r.returncode == 0
            c.setdefault("at_jobs", []).append({label: when.isoformat(), "rc": r.returncode,
                                                "out": (r.stderr or r.stdout).strip()[-120:]})
        c["scheduled"] = ok
    telemetry.write_cycles(cycles, CYCLES)   # the changed cycles -> the DB
    if not c["scheduled"]:
        return f"cycle {key}: " + json.dumps(c.get("at_jobs", [])[-2:])[:400]
    return None


# ------------------------------------------------------------------ haiku

def haiku_prompt():
    """The Haiku judge's prompt template: the owner's override, else the default file (read at each
    call, so an edit or a reset takes effect at the next judgment)."""
    return prompt_registry.text("usage_haiku").rstrip("\n")


def fmt_tokens(tok_by_model):
    if not tok_by_model:
        return "(none)"
    parts = []
    for model, tk in tok_by_model.items():
        total = sum(tk.get(k, 0) for k in ("in", "cache_w", "cache_r", "out", "think"))
        parts.append(f"{model}: {total} tok total (out {tk.get('out', 0)}, think {tk.get('think', 0)})")
    return "; ".join(parts)


def haiku_judgement(st, t):
    rows = []
    for sid, meta in st.get("sessions", {}).items():
        if meta.get("own"):
            continue
        la = meta.get("last_activity")
        if not la or t - datetime.fromisoformat(la.replace("Z", "+00:00")) > RECENT:
            continue
        last_call = meta.get("last_haiku_at")
        if last_call and t - datetime.fromisoformat(last_call) < HAIKU_EVERY:
            continue
        prompts = meta.get("prompts") or []
        if not prompts:
            continue  # nothing said in this session yet, nothing to judge
        gaps = meta.get("gaps") or []
        since = meta.get("tokens_since_haiku") or {}
        name = meta.get("title") or f"(untitled {sid[:8]})"
        row = {"at": t.isoformat(), **local_fields(t), "session": sid, "name": name,
               "algo_load": algo_load(weighted_tokens(since)),
               "gap_tokens": gaps, "tokens_since_last": since}
        prompt_txt = "\n".join(f"{i + 1}. {p['text']}" for i, p in enumerate(prompts))
        gaps_txt = "\n".join(f"after msg {i + 1}: {fmt_tokens(g)}" for i, g in enumerate(gaps)) or "(none yet)"
        prompt = haiku_prompt().format(name=name, n=len(prompts), prompts=prompt_txt,
                                       gaps=gaps_txt, totals=fmt_tokens(since))
        logged = False
        try:
            # prompt via stdin: --tools is variadic and would swallow a positional prompt
            r = host.run_on_host(["claude", "-p", "--model", "haiku", "--no-session-persistence",
                                  "--output-format", "json", "--tools=", "--strict-mcp-config", "--permission-mode", "dontAsk",
                                  "--disable-slash-commands"], input=prompt,
                                 cwd=host.headless_cwd(), env=ka.SCRUBBED_ENV, timeout=180)
            found = claude_auth.detect(r.returncode, r.stdout or "", r.stderr or "")
            if found:   # D-320: an expired login is no "raw" answer: the row carries it, main fails with it
                ka.auth_expired("Haiku usage judgement", found, t)
                row["error"], row["auth"] = f"{claude_auth.SHORT}: {found}", found
            else:
                out = json.loads(r.stdout)
                res = out.get("result", "")
                failed = r.returncode != 0 or bool(out.get("is_error"))
                limit = next((x for x in (res, r.stderr) if failed and isinstance(x, str) and ka.LIMIT_TEXT_RE.search(x)), None)
                if claude_auth.succeeded(r.returncode, r.stdout):
                    ka.auth_ok("Haiku usage judgement", t)
                if limit:   # refused at the usage limit (as the triage reads it): nothing to judge now, no error
                    row["skipped"] = f"usage limit: {limit.strip()[:200]}"
                else:       # (any other failed call keeps its old shape: a raw row, no error)
                    st.setdefault("calls", []).append(usage_split.call_record("haiku", now_utc(), out))   # S3: its cost goes to the next sample's split (run)
                    logged = True
                    row["cost_usd"] = out.get("total_cost_usd")
                    row["usage"] = out.get("usage")
                    m = re.search(r"\{.*\}", res, re.S)
                    row["answer"] = json.loads(m.group(0)) if m else None
                    if not m:
                        row["raw"] = res[:500]
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError) as e:
            row["error"] = f"{type(e).__name__}: {e}"[:300]     # kept in the row; main raises it
            if not logged and not isinstance(e, OSError):       # it ran (a timeout, output that is no JSON): it may have been served, listed as unlogged in the split
                st.setdefault("calls", []).append({"kind": "haiku", "at": now_utc().isoformat(), usage_split.UNLOGGED: True})
        meta["last_haiku_at"] = t.isoformat()
        meta["tokens_since_haiku"] = {}
        append(HAIKU_LOG, row)
        rows.append(row)
    if not rows:
        row = {"at": t.isoformat(), **local_fields(t), "skipped": "no non-own session with prompts active in last 6h"}
        append(HAIKU_LOG, row)
        rows.append(row)
    return rows


# ------------------------------------------------------------------ derived (additive) fields

SESSION_LEN = timedelta(hours=5)
SERIES = os.path.join(DATA, "weekly_series.jsonl")   # compact long-term history, never pruned
RESET_JUMP = timedelta(minutes=30)                   # resets_at jitters by ms; a real reset moves it by hours


def limits_kinds(usage):
    """Sorted limit kinds present in this row's /usage data (spots new meters)."""
    return sorted({l["kind"] for l in (usage.get("limits_raw") or []) if isinstance(l, dict) and l.get("kind")})


def token_totals(activity):
    """Scalar token totals for the interval, split own / other (0 when idle)."""
    out = {}
    for who in ("own", "other"):
        toks = ((activity or {}).get(who) or {}).get("tokens") or {}
        out[f"{who}_w_tokens"] = weighted_tokens(toks)
        out[f"{who}_cache_read"] = sum(tk.get("cache_r") or 0 for tk in toks.values())
        out[f"{who}_cache_write"] = sum(tk.get("cache_w") or 0 for tk in toks.values())
    return out


def _dt(x):
    if isinstance(x, datetime):
        return x
    try:
        return datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def pct_state(usage):
    """Minimal JSON-serialisable snapshot of the meters, kept in sampler state."""
    snap = {}
    for k in ("session", "weekly"):
        m = usage.get(k) or {}
        r = _dt(m.get("resets_at"))
        snap[k] = {"percent": m.get("percent"), "resets_at": r.isoformat() if r else None}
    return snap


def pct_deltas(usage, prev):
    """weekly/session % delta vs the previous sample; None if there is no previous
    or a reset happened in between (resets_at moved, or the percentage went down).
    pct_step: the integer weekly % changed."""
    res = {"weekly_pct_delta": None, "session_pct_delta": None, "pct_step": False}
    cur = pct_state(usage)
    for k in ("weekly", "session"):
        p = (prev or {}).get(k) or {}
        c = cur[k]
        if p.get("percent") is None or c["percent"] is None:
            continue
        pr, cr = _dt(p.get("resets_at")), _dt(c["resets_at"])
        if pr and cr and abs(cr - pr) > RESET_JUMP:
            continue
        if c["percent"] < p["percent"]:
            continue
        res[f"{k}_pct_delta"] = round(c["percent"] - p["percent"], 2)
    if res["weekly_pct_delta"] is not None:
        res["pct_step"] = int(cur["weekly"]["percent"]) != int(prev["weekly"]["percent"])
    return res


def session_start(usage):
    r = _dt((usage.get("session") or {}).get("resets_at"))
    return (r - SESSION_LEN).isoformat() if r else None


def parse_breakdown(text):
    """Numbers out of the /usage 'what is contributing' text; missing -> absent keys."""
    bd = {}
    try:
        num = r"(\d+(?:\.\d+)?)"
        for label, key in (("Last 24h", "24h"), ("Last 7d", "7d")):
            m = re.search(label + r"[^\d\n]*(\d+) requests?[^\d\n]*(\d+) sessions?", text or "")
            if m:
                bd[f"requests_{key}"], bd[f"sessions_{key}"] = int(m.group(1)), int(m.group(2))
            m = re.search(label + r"(.*?)(?=\n\s*\n|\n\s*Last \d|\Z)", text or "", re.S)
            sec = m.group(1) if m else ""
            m = re.search(num + r"% of your usage came from subagent-heavy", sec)
            if m:
                bd[f"subagent_heavy_pct_{key}"] = float(m.group(1))
            m = re.search(num + r"% of your usage was at >(\d+)k context", sec)
            if m:
                bd[f"over_ctx_pct_{key}"] = float(m.group(1))
                bd["over_ctx_threshold_k"] = int(m.group(2))
            m = re.search(num + r"% of your usage came from sessions active for (\d+)\+ hours", sec)
            if m:
                bd[f"long_session_pct_{key}"] = float(m.group(1))
                bd["long_session_hours"] = int(m.group(2))
            m = re.search(r"Top subagents:\s*(.+)", sec)
            if m:
                bd[f"top_subagents_{key}"] = {n.strip(): float(p) for n, p in
                                              re.findall(r"([^,%]+?)\s+(\d+(?:\.\d+)?)%", m.group(1))}
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235), not a silent gap in the row
        raise failstop.Failed("/usage breakdown parsing failed", f"{type(e).__name__}: {e}"[:300]) from None
    return bd


def derived_fields(usage, activity, prev):
    """All additive per-sample fields. A failure raises (D-234/D-235: the run is aborted)."""
    out = {"limits_kinds": limits_kinds(usage)}
    out.update(token_totals(activity))
    out.update(pct_deltas(usage, prev))
    out["session_start"] = session_start(usage)
    out["breakdown"] = parse_breakdown(usage.get("text"))
    return out


def series_line(row):
    u = row.get("usage") or {}
    w, s = u.get("weekly") or {}, u.get("session") or {}
    line = {"at": row.get("at"), "weekly_pct": w.get("percent"), "weekly_resets_at": w.get("resets_at"),
            "session_pct": s.get("percent"), "session_resets_at": s.get("resets_at"),
            "own_w_tokens": row.get("own_w_tokens"), "other_w_tokens": row.get("other_w_tokens")}
    if row.get("activity"):
        line["human_prompts"] = sum((row["activity"].get(x) or {}).get("human_prompts", 0)
                                    for x in ("own", "other"))
    if usage_stale.row_stale(row):
        line["stale"] = True          # the meters are the frozen cache, not a reading
    return line


SESSION_WINDOWS = os.path.join(DATA, "session_windows.jsonl")  # one row per completed 5-h window, never pruned


def ratio_snapshot(rows, t, windows_path=None):
    """limit_ratio snapshot for this row. First appends every session window
    that has completed by `t` and isn't stored yet (the DB; so a window is
    recorded on the first run after it ends; a missed run catches up), then
    computes with the stored windows and the autonomous runs' time split. A failure raises
    (D-234/D-235: no snapshot from `rows` alone, the run is aborted)."""
    windows_path = windows_path or SESSION_WINDOWS
    stored, _new = limit_ratio.append_new_windows(rows, path=windows_path, now=t)
    spans = limit_ratio.load_autonomous_spans(rows, now=t, runs_path=RUNS)
    return limit_ratio.compute(rows, now=t, windows=stored, spans=spans)


# ------------------------------------------------------------------ AFClaude runs (D-207)

RUNS = os.path.join(DATA, "afclaude_runs.jsonl")      # one row per AFClaude run (run_metrics.py)
RUN_USAGE = os.path.join(DATA, "run_usage.jsonl")     # the watcher's extra readings during runs


def update_runs(t):
    """The fill-time rows of every AFClaude run not final yet, with this sample included
    (run_metrics.update; the first call backfills all past runs). -> the number of rows. A
    failure raises (main reports it after the state is saved)."""
    import run_metrics
    rows = run_metrics.update(now=t, out_path=RUNS, samples_path=SAMPLES, watch_path=RUN_USAGE)
    return len(rows)


# ------------------------------------------------------------------ recount (a row that counted transcripts twice)

def recount(at):
    """The stored sample row whose time starts with `at` (ISO, UTC) counted again from the transcripts: only what was
    written since the sample before it. -> [{"kind", "old", "new"}] for actions.usage_correct: the row, its
    weekly-series line and the session window it lies in (once that is recorded). The calls without a
    transcript stay as they were counted. Read only; anything that can't be read or split raises (D-235)."""
    samples = [(x, json.loads(x)) for x in telemetry.rows("usage.sample")]
    found = [(x, r) for x, r in samples if at and str(r.get("at") or "").startswith(at)]
    if len(found) != 1:
        raise ValueError(f"{len(found)} stored samples at {at!r}, expected one")
    stored, row = found[0]
    if row.get("corrected") or not row.get("activity") or not row.get("since"):
        raise ValueError(f"the sample of {row['at']} is corrected already, or counted nothing")
    st, problems, tally = {}, [], usage_split.SplitTally()
    activity = summarize(scan(st, False, problems, tally, (row["since"], row["at"])), st["sessions"])
    if problems:
        raise ValueError("; ".join(f"{s}: {d}" for s, d in problems))
    new = {"activity": activity, **token_totals(activity)}
    old_split = row.get("split")
    if old_split:
        split = usage_split.split_row(tally, lambda sid: bool(st["sessions"].get(sid, {}).get("own")), compact_timing.load())
        if split["problems"] or split["unpriced"]:
            raise ValueError(f"the split can't be counted again: {split['problems'] or split['unpriced']}")
        calls = old_split["calls"]
        split["calls"] = calls
        split["session_pct"]["run"] = round(split["session_pct"]["run"] + calls["session_pct"], usage_split.PCT_DIGITS)
        new["split"] = split
    fixed = {**row, **new}
    out = [{"kind": "usage.sample", "old": stored, "new": new}]
    for text in telemetry.rows("usage.series"):
        if json.loads(text).get("at") == row["at"]:
            line = series_line(fixed)
            out.append({"kind": "usage.series", "old": text,
                        "new": {k: line[k] for k in ("own_w_tokens", "other_w_tokens", "human_prompts")}})
    near = [r for _x, r in samples if r.get("at") and abs(_ts(r["at"]) - _ts(row["at"])) < timedelta(hours=12)]
    rows = [fixed if r["at"] == row["at"] else r for r in near]
    again = {w["window_end"]: w for w in limit_ratio.build_windows(rows, now=now_utc())}
    for text in telemetry.rows("usage.session_window"):
        w = json.loads(text)
        if _ts(w["window_start"]) < _ts(row["at"]) <= _ts(w["window_end"]):
            n = again.get(w["window_end"])
            if n is None:
                raise ValueError(f"the session window ending {w['window_end']} can't be built again from the samples")
            out.append({"kind": "usage.session_window", "old": text,
                        "new": {k: n[k] for k in ("own_w_tokens", "other_w_tokens", "own_share", "other_share", "split")}})
    return out


# ------------------------------------------------------------------ main

def log(msg):
    """One line into sampler.log (stdout is the live log: the cron redirect) and app_log."""
    line = f"{now_utc().isoformat()} {msg}"
    print(line, flush=True)
    runner_state.tee("sampler", line)


def fail(subject, detail=""):
    """A failure (D-234/D-235): ERROR line, alert, automation paused (failstop.fail)."""
    return failstop.fail("sampler", subject, detail, log=log)


def sample(args, t):
    """One sample (see the module doc). A failure before the row is stored raises (nothing
    saved); later ones come back as [(subject, detail)] after the state was saved."""
    st = runner_state.load("sampler", STATE)   # the DB (D-161)
    baseline = not st.get("offsets")
    usage = usage_now(t)
    split_problems = []
    cost_model = None if baseline else compact_timing.load()     # the DB's model (a failure raises: D-235)
    tally = None if baseline else usage_split.SplitTally()
    sizes = compact_timing.SizeTally(st.setdefault("sizes_open", {}))
    agg = scan(st, baseline, split_problems, tally, context=sizes)
    compact_timing.note_sizes(sizes.pairs, SAMPLER_ACTOR, "runner")    # may be repeated: a failure re-reads the same bytes
    split, seen_calls = split_field(st, tally, cost_model) if tally is not None else (None, None)
    if baseline:                                  # the history before the first sample is not counted
        got, why = pending_calls(st)
        if why:
            split_problems.append(("usage split: the split of a sample is incomplete", why))
        else:
            seen_calls = [i for i, _ in got]
    row = {"at": t.isoformat(), **local_fields(t), "tag": args.tag, "baseline": baseline,
           "since": st.get("last_sample_at"), "usage": usage,
           "activity": summarize(agg, st["sessions"]) if agg is not None else None,
           "split": split,
           "agents": agents_snapshot()}
    w = usage.get("weekly") or {}
    if w.get("resets_at"):
        start = w["resets_at"] - ka.WEEK
        row["week_elapsed_frac"] = round((t - start) / ka.WEEK, 4)
        row["projected_linear"] = round(ka.project_weekly(w["percent"], w["resets_at"], t), 1)
    # Cheap: reuse the samples already on disk plus this row, so the ratio
    # snapshot's own history is kept alongside every sample (limit_ratio.py).
    row["limit_ratio"] = ratio_snapshot(limit_ratio.load_samples(SAMPLES) + [row], t)
    row.update(derived_fields(usage, row["activity"], st.get("prev_pct")))
    st["prev_pct"] = pct_state(usage)
    st["calls"] = []                                   # costed in this row's split
    if seen_calls is not None:                         # consumed by it (or, in the baseline, left out)
        st["calls_seen"] = (list(st.get("calls_seen") or []) + seen_calls)[-CALLS_SEEN:]
    st["last_sample_at"] = t.isoformat()
    append(SAMPLES, row)
    append(SERIES, series_line(row))
    # -- the row is stored: from here on the state must be saved; failures are reported after it
    errors = list(split_problems)        # usage split S2: driver tracking (nothing decides on it yet)
    for subject, detail in (split_failures(split) if split else []):   # S3: an incomplete split, the row is stored anyway
        if SPLIT_FAILURES_PAUSE:
            errors.append((subject, detail))
        else:
            log(f"WARNING: {subject}: {detail}")
    errors += warn_unpriced(split) if split else []                    # D-382: a new model only warns
    try:
        why = track_cycle(usage, t, args.tag)
        if why:
            errors.append(("scheduling the weekly-reset samples failed", why))
    except Exception as e:   # noqa: BLE001
        errors.append(("weekly cycle bookkeeping failed", f"{type(e).__name__}: {e}"))
    try:
        update_runs(t)
    except Exception as e:   # noqa: BLE001
        errors.append(("run metrics update failed", f"{type(e).__name__}: {e}"))
    if not args.no_haiku and args.tag == "cron":
        try:
            bad = [r for r in haiku_judgement(st, t) if r.get("error")]
            login = next((r["auth"] for r in bad if r.get("auth")), None)
            if login:   # D-320: the plain login message, not "Haiku usage judgement failed"
                errors.append((claude_auth.SUBJECT, claude_auth.failure_detail(login)))
            elif bad:
                errors.append(("Haiku usage judgement failed",
                               "; ".join(f"{r.get('name')}: {r['error']}" for r in bad)[:500]))
        except Exception as e:   # noqa: BLE001
            errors.append(("Haiku usage judgement failed", f"{type(e).__name__}: {e}"))
    if not runner_state.save("sampler", st, STATE):
        errors.append(("sampler state not saved", "recorded in data/ALERTS.fallback.md (D-171)"))
    line = (f"{t.isoformat()} tag={args.tag} baseline={baseline} weekly={w.get('percent')} "
            f"session={(usage.get('session') or {}).get('percent')}")
    print(line, flush=True)
    runner_state.tee("sampler", line)   # stdout IS the live sampler.log (the cron redirect)
    return errors


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="cron", help="cron | pre_reset | post_reset | manual")
    ap.add_argument("--no-haiku", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(DATA, exist_ok=True)
    try:   # the sampler starts nothing; as a frequent cron job it reports a broken AFClaude DB
        import store   # (alert once per episode) and its recovery (design §7.8, store.db_gate)
        problem = store.db_gate("sampler")
        if problem is not None:
            print(f"database problem ({problem.kind}): {problem}; {problem.escalation}", file=sys.stderr)
    except Exception as e:   # noqa: BLE001 - an error (D-234/D-235)
        fail("database check failed", f"{type(e).__name__}: {e}")
        return 1
    t = now_utc()
    try:
        errors = sample(args, t)
    except failstop.Failed as e:
        return 0 if (fail(e.why, e.detail) or {}).get("waits_login") else 1      # an expired login is no failure (D-685)
    except Exception as e:   # noqa: BLE001 - any other failure: the run is aborted, an error
        import traceback
        fail(f"usage_sampler.py failed: {type(e).__name__}", f"{e}\n{traceback.format_exc()[-1200:]}")
        return 1
    bad = [subject for subject, detail in errors if not (fail(subject, detail) or {}).get("waits_login")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
