# The week full by a set date, with a reserve (task #156; D-681, D-682)

Steps 1 to 3 and 5 of §7 are built (31.12.2026, 1.1.2027; what differs from the text below: "As built" at the end); 4 and 6 are open. All
numbers are made up.

**Words.** *reset* = the real weekly reset of the counter. *goal* = the set time by which the week should be full.
*top* = the weekly % to fill to. *aim* = the time the pacing works toward: the goal before it, else the reset.

**Core idea.** One small value object replaces "the reset is the finish line, 99% is full": `Aim(aim, top, reserve_pct,
phase, reset)`. The reset stays what it is everywhere it describes the counter; only pacing reads `aim` and `top`.

**Why "just an earlier target rate" is not enough** (D-681): the weekly % is measured from the real reset; the user
forecast runs to a horizon; the last stretch opens and is slotted from a time; its length comes from the quota left to
100%, not to the top; the night windows may not hold enough sessions; late-planned starts may fall after the goal; and
after the goal the usual rules would eat the reserve.

## 1. What is set, stored, checked, and when it ends

**Input** (one of the two, plus at most one reserve):
- `promo ends on <day>` -> goal = 00:00 of that day in `window_tz`, i.e. midnight the day before (the owner's rule:
  on the day something is said to end, it may no longer work). A day given without a time always means this.
- `full by <date> <time>` -> goal = that instant (`24:00` = 00:00 of the next day).
- reserve: `--reserve <weekly %>` or `--reserve-sessions <n>`; default none (D-682: "fill completely").

**Stored** as one settings row `week_goal` (D-146; additive, no new table), JSON: `at` (UTC ISO), `reserve`,
`unit` (`pct` | `sessions`), `cycle_reset` (the reset of the week it was set in), `set_at`, `extra_nights` (§3).

**Derived** in a new pure module `week_goal.py`: `resolve(row, reset, now, ratio, setting_top) -> Aim`:
- reserve_pct = `reserve`, or `reserve x pacing.full_session_cost(ratio)` (recomputed at each decision, D-141).
- top = `min(last_stretch_target_pct, 100 - reserve_pct)`. No reserve: 99 (D-368), so "completely" = the usual top.
- phase `before` (now < goal): aim = goal. Phase `after` (goal <= now < reset): aim = reset, top stays lowered.
- no row, or ended: aim = reset, top = the setting, reserve 0 -> today's behaviour, unchanged.

**Checks at set time** (refused with a plain sentence): goal in the future; goal before the current reset (only the
running week, "for one week"); reserve >= 0 and < 100; usage and reset known (never set blind, D-235). Accepted with a
warning: the week is already at or over the top (nothing to fill; the reserve still applies until the reset).

**Set / cleared** by actions `goal.set` / `goal.clear` (audited: actor, before, after), owner-only like `sprint.start`;
an agent's call becomes a proposal. Setting again replaces.

**Ends by itself** when `cycle_reset` passes (the runner clears it, audited). If the live reset moves while the stored
one is still ahead (rule of `sprint.moved_week_reset`: more than its slack): goal still before the new reset -> keep it
and store the new `cycle_reset`; goal now past the new reset -> clear it, with a notice. An unexpected early reset
before the goal (week drops) keeps the goal: the new week is filled toward it.

## 2. Where the reset is the goal today

"aim" / "top" = gets the Aim's value; "reset" = stays on the real reset.

### pacing.py
| function | today | change |
|---|---|---|
| `decide_core` | guards: reset unknown / passed; `w >= 100` HOLD | reset |
| `decide_core` last stretch | `last_mile_hours`, `lm_start = reset - h`, fills to `lm_target` | aim, top; text names the goal |
| `decide_core` night gate | `forecast(now, reset)` and `design(now, reset)` | to aim: own use after the goal comes out of the reserve |
| `decide_core` night gate | `cost = min(cost, 100 - w)`; threshold | `min(cost, top - w)`; threshold - reserve_pct |
| `decide_core` straight line | elapsed share of `reset - WEEK .. reset` | start stays `reset - WEEK`, the line ends at aim (share = (t - start)/(aim - start)) |
| `sessions_left`, `last_mile_hours` | quota to 100% | quota to `100 - reserve_pct` (new argument, default 100) |
| `_last_stretch_start` | counted back from reset | aim |
| `next_run_core` | stale check, `after` (first start after the reset) | reset |
| `next_run_core` walk | forecast to reset, `until`, `ws >= 100`, straight line | aim, top; if no start before the goal passes, go on to goal..reset with the after rules |
| `decide`, `next_run` | build the forecast closures, pass the settings | resolve the Aim once, pass it down |
| `record_forecast` | stores `reset`, forecast to reset | also store `until` = aim |
| `forecast_errors` | scores from `at` to `reset` | score to `until` (else reset); without this every goal week reads as a forecast error |
| `forecast_backtest`, `fit_profile`, `afclaude_weeks`, `cycle_*` | real cycles | reset |
| `threshold_info` / `threshold_lines` | shows the threshold | show the lowered one and why |

### keepalive.py
| function | change |
|---|---|
| `last_mile_hours`, `last_mile_left`, `in_last_mile` | aim and top (callers keep passing the reset; these resolve) |
| `last_mile_next_start`, `last_mile_next_slot`, `last_stretch_topup_at`, `last_stretch_plan` | slots counted back from aim |
| `last_mile_key` | from aim, so a goal stretch and the reset stretch never share dedup keys |
| `refire_when` | slot end from aim, `>= top - 1` |
| `refire_blocked` | top |
| `last_stretch_act` | `start_at` / `run_end` from aim |
| `linear_budget_headroom`, `linear_budget_decision` | line to aim from the real week start, limit = threshold - reserve; last stretch: top |
| `linear_budget_decision` `cutoff`, `project_weekly` elsewhere (`usage_sampler`) | reset |
| `run_pace_text`, `last_stretch_pace_text` | aim and top into `fillup.last_stretch_pace`; "before the goal", not "before the reset" |
| `run_timing` (-> `fillup.run_start`), `planned_next_start`, `session_window_end` use | window end = min(window end, goal - `PACE_AIM_BEFORE`), else a late-planned run starts after the goal |
| `fillup_decision` | `in_last_stretch` by aim; `week_target` = top always while a reserve applies (also night fill-ups) |
| `--decide` print | the Aim: goal, top, reserve, what is left after the goal |
| limit waits (`stall_status`, `WAIT_RESET`, sprint `moved_week_reset`, notices) | reset |

### Others
- `fillup.decide`, `fillup.last_stretch_pace`: pure; only their arguments change.
- `prompts/` `last_mile` and `run_last_stretch`: the words "weekly reset" become a variable; `prompts.py` fills
  `last_stretch_target_pct` with top.
- `stage_eta.gate_inputs` / `_week`: aim, top, threshold, extra nights for the current week; `_sprint_week`: top.
- `sprint.end_decision`: reset for the reset; its `target_pct` = top (D-683). `export_quickview._sprint_next` text
  and `run_now`'s "already at the target" refusal use the same top.
- `runner.py`, `usage_sampler` pre/post-reset jobs, `run_metrics`, `limit_ratio`, `usage_split`: reset, unchanged.

**Last stretch before the goal.** The same mechanism aimed at the goal: at most 2 session windows (D-020), slot starts
also outside nights, no yield (D-259), top-ups (D-373), week pace aiming 15 min early (D-389, D-391), session fill-up
rule (D-412) unchanged. No sprint: nothing runs back to back before it.

## 3. When the nightly windows are not enough

"Keep the nightlys just maybe expanded": the owner wants the expansion (D-661), not a sprint. So AFClaude extends.
- need = top - weekly % - forecast(now, goal) (design chats included, as the gate).
- capacity = (night session starts before the last stretch + the last stretch's windows) x full session cost
  (`stage_eta._week` already walks exactly this).
- need > capacity: add one session window after a night (window `n` -> `n+1`), latest nights before the goal first,
  one at a time until it fits; `n` <= `MAX_FIRES_PER_WINDOW` (4). Stored in `week_goal.extra_nights`
  `{"<date>": k}`; `schedule.load()` puts it into `Config`, `schedule._window_on` adds it, so starts, the runner's
  `window_start` due time, postpone deadlines and the next-run display all agree.
- Recomputed at set time and at each session-window start; windows already begun are never changed; extra windows are
  only added, and all disappear with the goal. Yield (D-018), the session guard and the gate apply to them as usual.
- Still short (at the maximum, or no nights left): say so once with numbers, on the dashboard and as a notice: "At most
  about 71% by Sun 24:00; 99% needs about 1.5 session windows more." No automatic daytime sprint.
- How far the expansion may go is asked (#158).

## 4. After the goal

- Normal rules return (nights, gate, last stretch before the reset), with `top = 100 - reserve_pct` (at most the usual
  99) and the threshold lowered by the reserve until the reset. AFClaude therefore never fills into the reserve.
- A week that reached top before the goal gets no more runs; a week that did not may still be filled at normal pace
  (D-683).
- Own use before the goal counts against the week, not the reserve: it is forecast and lowers AFClaude's share. Use
  after the goal comes out of the reserve. If own use turns out higher than forecast, AFClaude stops at top; the
  reserve may then already be partly used, which the page shows.
- No session windows are set aside between goal and reset; the reserve is only weekly %. D-541 (a run is a full
  session) holds at night: the lowered threshold lets a night run only if a full session fits below top; a smaller rest
  is the last stretch's, budgeted to top and no further.
- Run now (D-153) and a sprint started by hand stay the owner's explicit override.

## 5. Dashboard, CLI, API (pages and look later)

- Shows: goal and its source ("promotion ends Mon"), reserve in % and about how many sessions, top, expected week at
  the goal, extra nights, shortfall line, weekly % and session windows left between goal and reset.
- Asks: date (switch "a promotion ends this day" / "full by this time"), reserve (% or sessions), Clear.
- CLI: `tasks.py goal set (--promo-ends DAY | --full-by "DATE TIME") [--reserve PCT | --reserve-sessions N]`,
  `tasks.py goal show`, `tasks.py goal clear`.
- API: `GET/PUT/DELETE /api/week-goal`; actions `goal.set`, `goal.clear`. No agent-facing MCP write.

## 6. Cases (become the tests)

Base: reset Thu 17:00, full session = 12%, top setting 99, nights 23:00 x 2, goal Sun 24:00, now Fri 22:00.

| # | given | expected |
|---|---|---|
| 1 | goal set for Fri next week (after the reset) | refused; nothing stored |
| 2 | goal Fri 12:00 (already past) | refused; a stored goal that has passed is phase `after` |
| 3 | week 80%, reserve 30% (more than is left) | top 70; accepted with a warning; HOLD until the reset |
| 4 | week 92%, reserve 10% | top 90: already over; no run; kept until the reset |
| 5 | week 60%, no reserve, forecast to goal 12%, to reset 35% | night GO (84% <= 88%); today: HOLD (107%) |
| 6 | week 80%, reserve 10%, inside the stretch | 1 window long (10% left), not 2; fills to 90 |
| 7 | 2 windows left before goal, need 40% | extra nights added up to the maximum, then shortfall text with numbers |
| 8 | 2 windows left before goal, need 20% | both used, no expansion |
| 9 | reset moves to Sat (goal Sun) | goal cleared with a notice |
| 10 | reset moves to Wed (goal Sun) | goal kept, `cycle_reset` updated |
| 11 | sprint running, goal + reserve 10% set | sprint ends at 90% (D-683); the goal's stretch and nights are skipped while it runs (D-405) |
| 12 | the only project paused | nothing starts; goal stays; page says what can still be reached |
| 13 | goal Sun 24:00, start Sun 23:00, late timing on | run starts at once or earlier, never after the goal |
| 14 | goal passed, week 80%, reserve 10%, Tue night | normal gate with threshold - 10, never above 90 |
| 15 | reserve 1 session, ratio changes from 0.12 to 0.10 | top follows: 88 -> 90 |
| 16 | promo ends "Mon", no time | goal = Mon 00:00 local, also across a DST change |
| 17 | usage model "linear" | same goal and top on the linear line |
| 18 | no goal stored | every decision and text identical to today |

## 7. Build steps (one worker each)

1. `week_goal.py` (resolve, day rule, checks), settings row, `goal.set`/`goal.clear`, CLI, self-ending.
   Tests: new `test_week_goal.py` (cases 1-4, 9, 10, 15, 16), `test_actions.py`.
2. `pacing.py`: every row of its table, default arguments = today. Tests: `test_pacing.py` (5, 6, 14, 18).
3. `keepalive.py` last stretch, linear rule, pace, run timing, fill-up, prompts. Tests: `test_last_stretch.py`,
   `test_fillup.py`, `test_keepalive.py` (6, 13, 17).
4. Expansion: planner, `schedule.py` overrides. Tests: `test_schedule.py`, `test_week_goal.py` (7, 8, 12).
5. Sprint, `stage_eta`, quickview, `--decide`. Tests: `test_sprint*.py`, `test_stage_eta.py`,
   `test_export_quickview.py` (11).
6. API and dashboard page (UI guidelines and UI decisions first).

Ship steps 1-3 together: a stored goal that only some code reads would pace toward two different times.

## Settled and open

Settled by the task-manager (31.12.2026, D-683): after a date that was missed AFClaude goes on at its normal pace until
the reset and never touches the reserve; the reserve also stops a sprint, and the page says so; the reserve is what is
still free at the date, the owner's own use before it is predicted separately.

Open, asked as #158: how far the nights before the date may be extended. Proposed: up to two more sessions after a
night, only as many as needed, never on nights that are switched off, and the owner is told if it still isn't enough.
Step 4 waits for the answer; steps 1-3 don't.

## As built (steps 1 to 3)

- `goal.set` is owner-only and an agent's call is refused and alerted, like every owner-only action: the matrix has no
  proposal for an action without a project, and its reviewer, a task-manager, could not carry it out. `goal.clear` is the
  owner's and the runner's. A third action, `goal.moved` (the runner's), stores a moved weekly reset.
- The row also has `kind` (`promo_ends` | `full_by`), so the page can name the source; `extra_nights` comes with step 4.
- `goal.set` takes the usage reading (weekly %, reset, when it was read) from its caller, since the action can't read the
  meters inside its transaction; it refuses without one or with one older than 45 minutes.
- After the goal an early reset ends the goal (the reserve was for the time until the reset); before it the goal stays.
- `fillup.decide` got one more argument, `week_cap`: its `week_target` only counts in the last stretch, and the reserve
  must hold at night too. It is strict (no 1% slack).
- Before a goal the pace line says that the set date counts, not the weekly reset; the prompt files are unchanged.
- `--decide` names the goal, its top and the reserve (planned for step 5).

## As built (step 5)

- **Sprint.** `keepalive.sprint_aim` gives the top for the week of the usage reading at hand; `sprint.end_decision`, the
  early look, the status line (all messages, `--decide`, `tasks.py sprint`), the notice and the page text use it and name
  the reserve when it is the reason. The sprint's rules for the real reset are untouched.
- **"Until full and an extra reset used" (D-404) with a reserve.** Before the extra reset "full" is the top: the sprint
  stops there and waits. The extra reset starts the week over, so what the owner has not used of the reserve goes with it;
  the notice says so. After it: still before the set time, the goal and its reserve go on in the new week, and the second
  fill ends at the top too; after the set time the reserve ends with the week it was for (`week_goal.fate`), and the second
  fill goes to the usual target, unless the reset time did not move: then the reserve is kept until that reset.
- **A sprint's start** (`run_now.sprint_start`) is refused at the top, with the reserve as the reason. Run-now itself has no
  budget check (D-153) and got none.
- **Stage dates.** The running week is laid out in two ways (`stage_eta._way`): to the goal, then on to the reset, both up
  to the top and with the lowered threshold; later weeks as before.
- **Prompts.** One variable was not enough to keep today's text to the letter: `{finish}` ("the weekly reset"),
  `{finish_short}` ("the reset") and `{finish_why}` (the sentence about quota that would expire), filled by
  `week_goal.finish_words`, with help and examples in `prompts.SYSTEM_HELP`. They are `optional`: an owner's edit without
  them goes on, and the pace line then names the date.
- A reserve in sessions is rounded to a tenth of a weekly %, so that the texts show a plain number.

**Every other reader of the week's end or its fill level** (searched: `last_stretch_target`, 99, 100 minus the week,
"weekly reset"):

| place | now | why |
|---|---|---|
| `keepalive._sprint_rules`, `sprint_next`, `_sprint_line`, `tasks.sprint_status_lines`, `export_quickview.sprint_view` | fixed | the top |
| `run_now.sprint_start` | fixed | the top, with the reason |
| `stage_eta.gate_inputs`, `_week`, `gather` (the sprint's target) | fixed | aim, top, threshold |
| `prompts/run_last_stretch.md`, `prompts/last_mile.md` | fixed | the finish variables |
| `usage_review.quota_check` | fixed | a review needs 10% free: the reserve is not free for it |
| `keepalive` and `pacing` budget, last stretch, pace, fill-up, next run | fixed in steps 1 to 3 | |
| `keepalive.week_top`, `session_message`, `last_stretch_pace_text`, `fillup_decision`: `last_stretch_target()` | stays | only without a reset time, or the value a goal's start replaces |
| `prompts.preview_system` | stays | an example text, shown without a goal |
| `week >= 100` in `keepalive` (limit waits, `_full_until`, `_sprint_usage`, the hand-off check), `sprint.observe`, `sprint._next_waiting`, `pacing`, `run_metrics` | stays | Claude's own limit: nothing answers there |
| `dispatcher` / stall continue | stays | the owner approved that one continue (D-206) |
| run-now, an owner's message, a proposal wake | stays | no budget check by decision (D-153, D-186) |
| `limit_ratio.windows_left_this_week` and its tile | stays | what the meter has left; the page shows the reserve with step 6 |
| `limit_ratio`, `usage_sampler`, `usage_split`, `run_metrics`, `pacing` scoring and cycles | stays | measure real weeks |
| `sprint.end_decision` "weekly reset", `_sprint_rules` moved reset, `sprint_unused_notice` | stays | the real reset |
| `prompts/run_sprint.md`, `sprint_*.md`, `manager_project.md` | stays | they say "its target" or "the week target"; the numbers come with each message |
| `prompts/usage_review.md` ("~100% at each weekly reset") | stays | the aim of the model, not of one week |
| setting descriptions in `actions.py` | stays | they describe the setting |
| `usage_model.py`, `tools/budget_backtest.py` | stays | retired model, replay of old weeks |
