# Runs started in chat (design plan)

Plan for D-417: a run the owner starts in chat behaves exactly like one AFClaude fired. All steps (§5) are built. It replaces the narrower idea of an extra /clear trigger for "no run, but workers".

**Status.** Step 1 merged into batch5. Step 2 on branch `chat-booking`: a fired run that waits on its own timer gets the mid-run clear (done); booking (done); prompts typed during a turn count in the split and the sampler, and a proposal notice is AFClaude's message there, whatever its prompt's wording (done). Merged. Step 3 built and reviewed, on branch `chat-sprint` together with sprint step S6.

## 0. The cause

"A run" is a fire record: an entry in the keep-alive state's `handled` with a result in `RUN_RESULTS`. Only AFClaude's own starts write one. A run that begins with the owner's chat message has no record, so everything that asks `run_active()` or `latest_run_fire()` takes it for an idle chat. The same happens to a fired run that works on after its 5 h cap or after a session limit.

On 22.12. this cost four automatic compactions by Claude Code, because the hand-off + /clear at 150k (D-328) was held with "a turn is running" / "a subagent is working". The night before, the same hold let the context grow to 417k.

## 1. What a chat-started run does differently today

| place | difference today | matters? |
|---|---|---|
| hand-off + /clear (`compaction_plan`, `decide`, `mid_run_text`) | never due while anything works; mid-run text raises without a fire | **yes** |
| agent proposals (`inbox_worker.proposal_wake`) | wakes the session with an extra message although it is working | **yes** |
| run-now (`run_now.work_on_now`) | types a second start into the working session instead of refusing | **yes** |
| window starts (`running_session`, `run_timing`, `start_continues`) | not chained: the pick may choose another project, and the start is planned late as if nothing ran | **yes** |
| dashboard and quickview (`runner_state`, `pacing.next_run`) | shows the next window, not "Running" | **yes** |
| run rows (`run_metrics.update`), 5-min usage readings (`watch_sample`) | no row, no extra readings | **yes** |
| booking (`pacing` split, `limit_ratio`, `usage_split`, `stage_eta`) | all of it counts as design chat | **yes** (built, step 2) |
| fill-up (`fillup.window_run`) | never follows a chat-started run in a night window | **yes** (built, step 3) |
| pace and window end (`run_pace.md` in the continue message) | the task-manager is not told them; on 22.12. the session ran full early | **yes** (built, step 3) |
| held inbox notes, postponed proposals | come with the next start or the owner's next prompt | small |
| inbox triage (`manager_active`) | mostly right through "last request is recent"; wrong in quiet gaps | small |
| last-stretch top-ups (`refire_plan`) | need the slot's own fire; the slot start fires into a working session either way | no |
| nightly tasks | only night starts carry them; the next one does | no |
| session limit (D-204) | neither kind is continued by the runner | no |
| `--run-stopped` | stored, but there is no run it could end | solved by the record |
| standing rules | come from the SessionStart hook for every session | no |
| fires per night cap, budget | no fire, no budget | must stay so |
| `tools/deploy.py` guard | looks at runner jobs and window starts, never at `run_active` | no |
| dispatcher (stalled sessions, D-206) | excludes every task-manager by the registry | no |

## 2. The mechanism: one record

The watch pass (once a minute) looks at every live task-manager session that has no active run. If the session is working by itself, it writes an ordinary `handled` record. No reader needs a special case for "is there a run".

**When a chat becomes a run.** Either sign is enough, and both come from the transcript through `run_metrics.main_work`:

1. a turn the owner did not start (a worker's report, a timer) launches new background work: a worker or a keep-warm timer;
2. a real worker, not a timer, is still running 15 min (`RUN_IDLE`) after the owner's last prompt.

A question with a quick look-up by one worker stays a chat: its report is answered and nothing new starts. "Any worker launched" would be too wide, since the task-manager delegates even small requests.

Checked against six weeks of transcripts, with prompts at most 60 min apart grouped: of 11 owner chats outside recorded runs, 9 show sign 1 and 6 show sign 2; the two signs together find 9, "any worker" also finds 9, but not the same ones. A small sample, and a coarse match. So most chats with the task-manager really are runs, which is why the forecast must keep counting them (§4).

A dashboard message AFClaude types into the session (`[AFClaude inbox #N]`) is the owner's message, not a turn of the session's own. A turn AFClaude starts (the save prompt, the message after a /clear) is neither. The second sign also needs a write 15 min after the owner's message, so a worker that died keeps no chat going.

**The record.** Key `chat-run-<time of at>-<session>`, `result: continued-in-place`, `kind: chat`, `prompt: chat`, `session`, `usage` (the cached reading), `run_end` (the live session window's end, else `at` + 5 h), `reason: "started in chat by the owner"`, "started in chat by the owner in an earlier session window" (first seen more than 5 h after the message: `at` is then the current stretch's start) "ordered in chat by the owner before the last /clear" (the work of a chat that waited for its timer, see "clean stop" below) or "went on by itself after the last run's end".
- `at` = the owner's last prompt before the sign, if it came after the session's last run end; else (after a limit or the 5 h cap) the first turn after that end. Work first seen when it is older than 5 h gets the time of its current window.
- `budget_pct` is empty: work ordered in chat has no budget (as run-now, D-153). Texts say so and never invent one.
- It does not count in `st["fires"]`, and it types nothing.

**When it ends.** As every run: clean stop, 15 min idle, limit, window end (D-224); the recorded end waits for the workers (D-310).

| event | what happens |
|---|---|
| idle gap, then more work | the record is still there; `run_active` sees the new writes, as for a fired run |
| the session waits for something of its own (a timer until the next window, a long test run) | it is paused, not over: quiet, so `run_active` says no after 15 min, but its hand-off + /clear is a mid-run one (`run_waits`; the same for a run AFClaude started, past its 5 h with the text of a run without a budget). Its timer goes on with it in the new session. Also past the 5 h of its record, for as long as something it launched in the last 5 h is open (a run with its own timers goes on over several windows). Its own: launched before its 5 h or a session limit ended the record, or later in a turn of its own; a timer the owner's chat leaves open days later is no run |
| clean stop | ends it; from then on only a new message of the owner can start a run, and only work launched after it counts. Late worker reports start none, whatever their turns launch. The same after our /clear at a run's end or in an idle chat, except one that was waiting for a timer (`compact_after_waiting.md`, the compaction's record says `waiting`): the owner ordered what comes then before the /clear, so work started in a turn of the session's own is a run from that turn on |
| session limit | ends it; the runner continues nothing (D-204). If the session goes on by its own timer (D-402), the next sign writes a new record |
| 5 h cap | as after a limit: a new record for the new window at the next launch of a turn of its own; this also covers a fired run that works on. Until that launch the dashboard shows no run |
| our /clear mid-run | followed through the cleared chain; the run goes on. While a hand-off + /clear runs, no record is written |
| automatic compaction | same session id, nothing changes |
| runner restart | the record is in the DB; the key comes from the transcript, so a second look writes the same one |
| a start at the same moment | the detector re-checks `run_active` in the state it saves; a later fire is newer and wins |

**No second start.** `run_active` is then true, so run-now refuses, proposals are delivered without a wake, and a window start chains into the session.

**Errors stay harmless.** A false positive shows "Running" and holds a run-now until 15 min of quiet; it starts nothing and stops nothing. A miss leaves today's behaviour. A transcript or DB error raises as everywhere (D-235).

**Not touched:** an owner-driven chat without workers still waits for the idle trigger; sessions that are not a project's task-manager are never looked at.

**Sprints.** A sprint's start and resume write a record, keep-warm pings don't. The sprint's messages are AFClaude's own, never the owner's chat. From the sprint's answered start message on its work is the sprint's and the detector writes nothing; before that a chat run goes on as one. Since S4 of docs/sprint_plan.md (§3.8) an open sprint is itself the going run for every reader (`keepalive.sprint_run`), without a record of kind `sprint`: also past 5 h without a resume and while it waits at its stop or for the extra reset, so it gets the mid-run clear and never the run-end one.

## 3. Hand-off + /clear at 150k

With the record, `decide()` takes its existing mid-run path with all its guards. New is only the text: `prompts/compact_after_chat_run.md` instead of `compact_after_run.md` when the record is of kind `chat`. It says the owner ordered the run in chat, to continue with the hand-off's next steps and the workers and timers it lists, and the window's end and pace; no budget. A question with one slow look-up can be recorded as a run too, so the text says to go on only with ordered work that is still open, and else to start nothing and run `--run-stopped`. The owner's quiet of 10 min also counts from a message typed while a turn runs, which the transcript holds as a `queued_command` attachment.

A second small part: when Claude Code compacts a task-manager by itself, one progress line says so, with the last reason our clear was held. No alert, no pause.

### Does the check get in between 150k and ~168k?

Measured on 22.12. (local times):

| at or above 150k | gaps between turns until the automatic compaction | what our clear would have done |
|---|---|---|
| 13:50, at 151k | first gap 298 s at 151k, then 135 s | fast enough, but **held** at 13:50: the owner wrote at 13:48, 13:55 and 13:57 (10 min of quiet, D-307) |
| 15:05, at 152k | 153, 105, 199 and ~275 s | **held**: last reset 14:33, under the 60-min gap |
| 16:57, at 152k | 159 s, then the session limit | probably held by the session reserve near 100% |
| 17:31, at 154k | ~217 s, already at 165k | tight: the save turn adds ~7k |
| 18:18, at 151k | 177 s, then ~7 min at 160k | **held**: last reset 17:35, under the 60-min gap |

- The once-a-minute check plus 30 s of quiet needs a gap of about 90 s. There was one after the first turn above 150k every time. The timing is enough.
- `MID_RUN_GAP` (60 min then) was not. From a fresh context to 150k took 32, 99 and 43 min.
- One turn added up to 20k, and the hand-off turn takes ~85 s and ~7k. The save should start below ~158k.

Step 1 run over that day's transcript (offline): the afternoon run is noted at 14:02, as a run since 13:57 (the owner's last message). Our clear could come from about 14:07 on, 26 min before the automatic one.

So the gap is now 20 min and counts only from our own clears (D-418). The rule "the context was below the threshold since the last reset" already prevents a loop, and at 150k the alternative is a worse automatic compaction a few minutes later.

### Why 417k was possible the night before

That session ran Opus 5.5, for which this Claude Code (2.1.312, the version the live session still runs) uses a 1M window: no automatic compaction up to 424k. All later ones came after the switch to Opus 5.6 at 14:33; the first hit at once, at 237k. 2.1.312 does not contain the name of the 5.6 model, so it most likely assumes a 200k window and compacts at ~168k. That last step is inferred, not proven. Whether a newer Claude Code gives 5.6 the larger window is unknown; restarting the task-manager on the installed newer version would show it.

### The paused run of 22.12., 19:12

The run stood at its session stop, workers idle, a timer set for 21:50. Without a record the check took the last fired run (19.12.) as ended, decided on the run-end clear at 19:10 and, after the hand-off at 19:12, told the new one "No run is going on now, don't start any work, reply READY". The task-manager noticed and set its timers again anyway.

Step 1 over the same transcript: noted at 18:49 as a run since 18:42 (the owner's last message). It passed 150k at 19:01, and the mid-run clear was free to come from then on, with `compact_after_chat_run.md` ("The run goes on"). That alone would have failed had the clear been held until 15 min after the last turn (19:20): the run would have counted as ended, and the work after it as no run until the owner wrote again. So a chat run with something of its own still open, and no clean stop, stays a mid-run case, and the text says to set the timers again and start nothing before they are due.

When the owner orders something for later in chat and only a timer is set, that is no run yet, but the message after an idle clear no longer says that nothing goes on: `compact_after_waiting.md` tells the session to set the hand-off's timers again and start nothing before they are due (step 3, `keepalive.chat_waits`).

## 4. Conflicts with earlier decisions

1. **Booking (D-266, D-325 against D-417).** Counted as runs, most of today's "design chats" become runs. The night gate's chat forecast (~30% a week, D-325) would then shrink, and more nights would start on their own, leaving less room for runs ordered in chat. D-325's reason ("so nights leave room for them") holds for both, so the forecast counts chats and chat-started runs together (the task-manager's rule, from D-325 and D-417); shown and booked, a chat-started run is a run.
2. **Fill-up (D-212, D-205).** After a chat-started run inside the night window, the fill-up may use the rest of the session, as after a fired one. Outside the night window and the last stretch it never does; the code already refuses. Follows from D-417; to mention, not to ask. Built in step 3; the budget is the headroom left at the fill-up, as a chat-started run was granted none.
3. **Run-now (D-153).** The button is refused while a chat-started run works, as for a fired one. Follows from D-417.
4. **Limit (D-204, D-402).** No conflict: the runner continues nothing; the record only notes that the session went on by its own timer. Continuing after a reset stays the sprint's job (D-403).
5. **Budget gate (D-153, D-219).** The gate never stops a chat-started run; the stop value and the pace still apply.
6. **`MID_RUN_GAP`** is a task-manager value under D-307, not the owner's words: 20 min since D-418.

## 5. Steps

Each step is one brief on a live-code branch, with an Opus review (D-411).

1. **The record and the clear (built).** `chat_run.py` (pure detector, mypy --strict), its call in the watch pass before the compaction check, the kind `chat`, the new prompt, the progress line for automatic compactions. Dashboard, run-now, proposals, triage, chaining and 5-min readings follow from the record. `pacing.fire_times` and `usage_model.fire_times` leave `chat` records out for good (the owner's prompt is not a message AFClaude typed), the fill-up until step 3. The shorter gap of §3 (D-418).
   Tests: the 22.12. sequence failing first, each guard, a quick look-up stays a chat, stop / limit / 5 h / restart, no fire counted, the runner path.
2. **Booking (built).** Run rows of kind `chat`; the split, the ratio's spans and the ETA's measured sessions take them like any run. Existing rows are not rewritten.
   - *Forecast.* A row says who started the run (`by_owner`). The forecast's measures leave those rows out (`pacing.fired_rows`), so such a run stays part of the owner's chats there. AFClaude's own work does not: when the owner orders work while a fired run's workers are still going, the booked row of the fired run ends at the new one, and its `forecast_end` and `forecast_work_end` say where the run and that work end without it (both: else the owner's other use beside it is counted as part of the fired run's tail). So a record for a run the owner started changes no forecast. Only the next run of the same session ends a run's row; runs of two sessions may overlap (the split merges their spans, the ETA counts a shared stretch once). A run that went on by itself (after a limit or the 5 h) inherits from the session's run before it: after a fired one it is AFClaude's own work, not chat.
   - *Usage driver.* The owner's message that started the run turns the session's driver to AFClaude (`via` "chat-run") until the owner's next prompt, as after a fired start. The record comes minutes after the message: what a sample counted before it stays design chat in the split (at most one or two 15-min samples).
   - *Start values.* The reading in the record is taken when the run is noted, so it is no start value; the readings before the owner's message are.
   - *Fill rate.* `fillup.fill_rate` leaves chat rows out: the owner's messages set their pace. That stays (step 3).
3. **Fill-up and pace (built).**
   - *Fill-up.* `fillup.window_run` takes a chat-started run like a fired one; the night window and the last stretch still decide.
   - *Fill rate, run summary.* Chat rows stay out of `fillup.fill_rate` and `run_metrics.summary` for good, but for the busy fill rate (`fillup.busy_rate`: each run's best 60 minutes, the number on the dashboard), which takes them like any run (D-417) and times AFClaude's own starts (`fillup.start_rate`). The rate times the fill-up and AFClaude's last stretch, and how fast a chat-started run fills the session depends on what the owner orders. Taking in the two rows recorded so far would not have moved the median.
   - *Pace.* The prompt hook does run for worker reports and timers. `keepalive.note_chat_run` stores the text (`chat_run_pace.md`) in the state part `pace_notes` in the same save as the record; the hook adds it to the session's next prompt and deletes it first, so it is told once. A `[keep-alive]` message brings its own pace and takes its place; a clean stop voids it. When the window ends before the session's next prompt, the runner writes it again with the live window's pace, as long as the run has something open (`renew_pace_note`).
   - *Does the mid-run path need something open? No.* 96 turn ends inside recorded runs since 07.11.: 92 had something open. Of the 4 without, 3 ended with `--run-stopped`, and 1 was a going run that waited for a worker woken again by a message, which `run_metrics.main_work` did not see as a launch then (it does now, by the `resumedAgentId` in the message's result; a message queued for a worker that ends before reading it leaves no such sign). At all 9 mid-run clears whose transcripts are left, 2 to 5 things were open. The rule would never have helped and would have ended that one going run. The text of `compact_after_chat_run.md` covers the case.
   - *A chat that waits.* See the end of §3.
   - *Leftover of step 2.* Past a run's 5 h, a timer that is set again in the owner's turn still belongs to the run, if something of the run was open when that turn began (`chat_run.waits`). A timer set in a plain chat after an old run still revives nothing.
4. **Sprint.** Done with S4 of docs/sprint_plan.md, without a record of kind `sprint`: an open, started sprint counts as the going run (`keepalive.sprint_run`), also at its stop; tests in `test_sprint_gate`.
