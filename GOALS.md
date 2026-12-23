# Goals (in order; the task-manager keeps this current)

Status: `[x]` done · `[~]` in progress · `[ ]` open · `[!]` blocked (open questions in the AFClaude DB / quickview). One short line per goal (the page cuts at 140 characters), updated at every merge, deploy and owner answer.

1. [~] Permission prompts can't freeze a run: automatic refusal with a log, the rule in every prompt, a watchdog (being built)
2. [x] Sprint mode can be started from the dashboard: live since 23.12. 13:24; fixes from its review follow
3. [~] Phase 5a, users and roles: live; the clean-up of the old switch is in review, then 5a is done
4. [~] Phase 5b, containers: live; the last clean-up comes after the move
5. [x] Phase 5c, backups: done
6. [~] Phase 5d, export of the Claude data: built and tested; a login cannot be copied, so the owner signs in once after the move
7. [~] Phase 5e, move into its own folder: list confirmed, tool reviewed, being adapted to the login result; then two clean practice runs
8. [ ] The move itself: between Thu 24.12. 18:00 and Mon 28.12. 06:00, as early as possible
9. [~] UI, phase 6a, the new dashboard's first pages: first preview and login groundwork built; paused until phase 5 is finished
10. [ ] UI, phases 6b, 6c: passkeys and sign-in with other accounts, then the pages to read everything
11. [ ] UI, phases 7a, 7b: changing work and settings from the new dashboard
12. [ ] Phase 8: full review, test deploy, attack test, then connecting it to Claude and retiring this page
13. [~] Usage split between AFClaude and the owner: first two steps live, the finer split per request is next (after the dashboard)
14. [ ] Usage optimisation: use the full limits with the measured session/week ratios
15. [ ] Use the monthly extra usage of Team plans too, up to a limit the owner sets
16. [ ] Shared review and experience store across AFClaude users
17. [x] Earlier work: night starts, stalled sessions, task store, MCP server, usage model, design of the dashboard, phases 1 to 4

## Details of the earlier goals

(not on the page; the old numbers)

* old 0a: [~] Compaction for long-running sessions (D-144, D-155, D-191): built as design phase 3c (needs 3a runner + 3b task-manager unification); store hand-offs in the DB.
* old 0b: [x] Architecture review with the owner done 04.10. (D-143..D-199); design v2 in docs/dashboard_design/ (index: docs/dashboard_design/README.md).
* old 0c: [x] Usage split fixed 08.10. (b783ff3): time-based (weekly rise during autonomous runs = AFClaude, all else = user); this week 0% AFClaude / 100% user; pacing spans no longer cut at the fire's own message (user share 51% → 47%).
* old 0e: [x] Stage ETA prediction (D-213): built and live (stage_eta.py, ETAs on the quickview phase chips, daily stage_eta_log); its rare review runs with the monthly usage review (D-264; ran 23.10. and 29.10., next 26.11.). Open: the 29.10. review proposes counting cleaned design chats (~30%/week) instead of the flat mean in the ETA capacity (with Q-review-1029-design).
* old 1: [x] Night starts verified and reworked 07.10.: the gate runs at each session-window start (23:00, 04:00; D-202/D-203), no continue after a session limit (D-204).
* old 2: [x] Host-wide stalled-session detector + SQLite store (`stalled.py`, `store.py`), 29.09.
* old 3: [x] Task store (`tasks.py`) with the project/stage priority model (ordered projects; stages high/medium/low, default high), 29.09.
* old 4: [x] Local MCP server (`mcp_server.py`, 9 tools), 29.09. registered and verified (task 1 via MCP, 29.09.)
* old 5: [x] Dispatcher (`dispatcher.py`), cron every 10 min: since 07.10. only verification, cleanup and the owner's approved stalled sessions at their reset, any time (D-205/D-206); no task sessions; project selection among task-managers = phase 3b.
* old 6: [x] Usage model: forecast-driven night gate live 04.10. (D-141: a full session runs only if the predicted week end <= the reserve threshold, auto = one session left; no margin). New predictor 18.10., monthly review as a nightly task (D-254, ran 29.10., next 26.11.), ETA re-run 23.10. done; stale samples are filtered by the sampler. Left to the monthly review: the D-267 predictor ideas.
* old 8: [x] Pre-public scrub: history squashed into one commit after an audit, with a pre-commit/pre-push guard (`tools/check_public.py`), 29.09.; host-specific values into config still to do
* old 11: [x] `claude rc` server mode: researched 22.10.; live test passed 30.10. (D-288); continue hook built and deployed 30.10. (approved continues of live rc threads are delivered into the thread; first real use is its live check)
* old 12: [~] Usage split autonomous vs manual (plan docs/usage_split_plan.md; S1 done; usage_split.py core + S2 (typed_messages, driver per turn) merged and deployed 31.10., S2 live check OK 20.11.; next S3 per-request costs and split in each sample, then S4 other devices, S5 per-side ratios, S6 consumers): tag AFClaude-driven periods in user sessions; estimate other-device usage; a separate session→weekly ratio per side from single-side intervals

Side work:
- [x] Quickview status page (`export_quickview.py`, `quickview/`), 29.09. Follow-up: the export should read GOALS.md + OPEN_QUESTIONS.md + the task inbox instead of parsing PROGRESS.md
- [x] Limit-ratio monitoring (`limit_ratio.py`), 29.09.:: how fast session % vs weekly % rise, per user, split AFClaude vs user; surfaced on the quickview for window planning
- [x] Task-manager usage report (`usage_report.py`), 29.09.: per-subagent + session tokens, deltas via --record/--last
- [x] Container runs the schedule, host executes (whitelisted SSH bridge, host.py routes every host call). Done 01.10. 14:10: the `afclaude` container (docker/compose.yml) runs the schedule (supercronic: sampler, watcher + watchdog, window-start, usage review, quickview export, dispatcher, at shim); the host crontab has no AFClaude lines any more (backup data/host_crontab.bak)
