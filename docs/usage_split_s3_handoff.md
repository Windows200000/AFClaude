# Usage split S3: hand-off (branch usage-split-s3)

State: the build of docs/usage_split_plan.md §5 S3 is complete except the live check and the optional transcript backfill.

Done:
- `usage_split.py`: `entry_request` (an assistant entry -> message id + Request), `call_record` / `call_requests` (AFClaude's requests without a transcript, per `modelUsage` model), `SplitTally` / `split_row` (tally raw requests, price them: the sample row's `split` field, v 1, with `complete` / `problems` / `unpriced`), `window_sums` (window record v2 field, `incomplete` count), `cost_model_id`.
- `usage_sampler.py`: `scan(..., tally, cost_model)` prices every request at the driver in force at its own time (`driver_at`; a subagent takes its parent's) and adds it by session class x driver; `tally_request` (a repeat of a streamed message id adds only its output growth; `st["recent_msgs"]`, last 300 ids, also across runs); `split_field` builds `row["split"]` (None in the baseline row) and drains the transcript-less calls (`st["calls"]` = the sampler's own Haiku calls, an unparseable output is listed unlogged; `ka.auto_calls_pending` = window pings and token-refresh requests by identity, consumed ids in `st["calls_seen"]`, history before the first run with that field is seeded, not counted); `split_failures` + `SPLIT_FAILURES_PAUSE` (the one switch: pause after the row, or warn only).
- `keepalive.py`: the window-start ping stores `rec["call"]` right after the request (not after the verify wait), `poke_auth` appends to the usage state's `pokes` (last 20), `auto_calls_pending(seen)` reads both back (a ping still "sending" waits, a lost one (30 min) is unlogged).
- `limit_ratio.py`: window records `v` 2 with `split` (a stale/skipped row's split is carried into the next usable reading's interval) (per-category sums over the counted intervals, `with_split` / `intervals` = coverage); None when no interval has a split; v1 records read as before. `--backfill-windows` fills it from the samples.
- No schema change (sample and window rows are JSON payloads, the state docs are JSON).

Decisions taken (check them):
- Split failures never stop the sample (review fix 1): an unpriced model, an entry with tokens but no model/time, or unreadable ping/poke state leaves the row stored and the offsets advanced; unpriced raw tokens are kept per category and model in `split.unpriced` (recompute later with plain arithmetic), `split.complete` is false, `split.problems` lists the rest, and the error (alert + pause, D-235) is raised after the row. `usage_sampler.SPLIT_FAILURES_PAUSE = False` makes it a log warning only (the owner was asked whether a new model should pause at all).
- A request whose driver is unknown (no prompt of its session seen yet, e.g. the changeover from S2's deploy, or after a classification error that already alerted) is NOT an error: its cost is `split.unattributed` (coverage shown, §0), no alert.
- `calls` cost counts inside `run`; `other_devices` is not in the sample (S4's residual). `driver_source` is typed | prefix | mixed | none, with counts in `sources`.
- Call usage: per `modelUsage` model with its own token counts (`inputTokens`, `outputTokens`, `cacheReadInputTokens`, `cacheCreationInputTokens`, `cacheCreationEphemeral5mInputTokens`, names as the review read them in Claude Code's cost-state entries; not verified on a live `claude -p` output); a single model without counts takes the top-level `usage`; else "unlogged" (counted in `split.calls.unlogged`). Check after deploy that Haiku calls and pings show as costed.
- Not covered: `notify.push` (alert pushes via `claude -p`, rare, no usage logged) and the small haiku side requests of interactive sessions that appear only in `cost-state`: both belong next to S4's residual.
- Streamed repeats are costed like compact_timing (largest output; the growth is added, the equal repeat skipped). The existing token accounting (`activity`) still counts the first entry of a repeat (unchanged).

Left / next:
- Live check (plan "Done when"): after a week of samples, per-category weekly sums vs the observed weekly rise in weeks with no other-device use; and that no `unattributed` mass shows after the first day.
- A backfill of `split` from old transcripts (plan: "possible only as far back as Claude Code keeps transcripts") is not built.
- `missed_sends` (S2) is still only a count in the sampler state; S3 did not add an alert on it.
- S4 uses `split.session_pct` and `with_split` per window for the residual.
- Deploy: sampler / keepalive / limit_ratio are live code: merge early in a run, rebuild the container drained (usual drain), no schema migration.
