# Usage split S3: hand-off (branch usage-split-s3)

State: the build of docs/usage_split_plan.md §5 S3 is complete except the live check and the optional transcript backfill.

Done:
- `usage_split.py`: `entry_cost` (an assistant entry -> time + session-%), `call_record` / `call_cost` (AFClaude's requests without a transcript), `SplitTally` / `split_row` (the sample row's `split` field, v 1), `window_sums` (window record v2 field), `cost_model_id`.
- `usage_sampler.py`: `scan(..., tally, cost_model)` prices every request at the driver in force at its own time (`driver_at`; a subagent takes its parent's) and adds it by session class x driver; `split_field` builds `row["split"]` (None in the baseline row) and drains the transcript-less calls (`st["calls"]` = the sampler's own Haiku calls, `ka.auto_calls_between` = window pings and token-refresh requests since `st["calls_until"]`).
- `keepalive.py`: the window-start ping stores `rec["call"]`, `poke_auth` appends to the usage state's `pokes` (last 20), `auto_calls_between(since, until)` reads both back.
- `limit_ratio.py`: window records `v` 2 with `split` (per-category sums over the counted intervals, `with_split` / `intervals` = coverage); None when no interval has a split; v1 records read as before. `--backfill-windows` fills it from the samples.
- No schema change (sample and window rows are JSON payloads, the state docs are JSON).

Decisions taken (check them):
- An unpriced model (or an assistant entry with tokens but no model/time) raises: the run is aborted before the row (offsets not saved, bytes re-read), alert + pause (D-235, plan §3.2). A new model in any transcript therefore stops sampling until `compact_timing.PRICES` has it.
- A request whose driver is unknown (no prompt of its session seen yet, e.g. the changeover from S2's deploy, or after a classification error that already alerted) is NOT an error: its cost is `split.unattributed` (coverage shown, §0), no alert.
- `calls` cost counts inside `run`; `other_devices` is not in the sample (S4's residual). `driver_source` is typed | prefix | mixed | none, with counts in `sources`.
- Call usage needs the model: `call_record` takes it from the single key of `modelUsage` in `claude -p --output-format json`; the field names of `modelUsage` were not verified live (only its keys are used). A call whose output has no single-model `modelUsage` is "unlogged": counted in `split.calls.unlogged`, not costed. Check after deploy that the Haiku calls and pings show as costed, not unlogged.
- Not covered (unlogged by nature): `notify.push` (alert pushes via `claude -p`, rare), no usage logged there.
- The existing token accounting dedups streamed messages by message id (first seen); transcripts checked show equal usage on repeats, so the cost is the same as compact_timing's.

Left / next:
- Live check (plan "Done when"): after a week of samples, per-category weekly sums vs the observed weekly rise in weeks with no other-device use; and that no `unattributed` mass shows after the first day.
- A backfill of `split` from old transcripts (plan: "possible only as far back as Claude Code keeps transcripts") is not built.
- `missed_sends` (S2) is still only a count in the sampler state; S3 did not add an alert on it.
- S4 uses `split.session_pct` and `with_split` per window for the residual.
- Deploy: sampler / keepalive / limit_ratio are live code: merge early in a run, rebuild the container drained (usual drain), no schema migration.
