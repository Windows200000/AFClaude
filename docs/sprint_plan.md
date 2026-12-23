# Sprint mode (design plan)

Plan for the owner's request of 22.12. (D-403): an AFClaude-driven timer wakes the task-manager more reliably than its own background shells, resumes it right after a session reset while a sprint is open, and a sprint's window stays open until the weekly usage is full (D-404: or full, then an extra reset used and filled again). Design only; each step in §6 is one worker branch.

Binding inputs: D-403 (the request), D-404 (two end modes, chosen at the start), D-402 (run until ~92-95% of the session window, keep alive past the next reset, resume at reset + 1 min), D-399 as changed by D-412 (a session window is held at the stop and filled up only in the last 40 minutes before its reset), D-309 (never an hour without a turn of the task-manager's own; spread the load; ~5% reserve for keep-warm turns), D-204 / D-205 (no continue after a session limit; starts only at starts: the sprint is the owner's explicit exception, for sprints only), D-389 / D-391 / D-368 (the week to 99%, paced to the reset − 15 min), D-373 (last-stretch top-ups: own cap, never after a limit hit), D-212 (fill-up), D-275 / D-219 (fill each window, don't stop early), D-238 / D-328 / D-340 (hand-off + /clear, workers held across it), D-043 (Opus 5.5 high), D-277 (a first call opens the 5-h window), D-206 (the approved-stall continue at its reset), D-153 / D-282 (run-now: no window or budget gate; failures pause for now), D-234 / D-235 (fail fast, timeouts are errors), D-007 (research first).

## 0. What failed on 22.12.

In an owner "fill the week" run the task-manager kept itself warm with `sleep 2400` background shells. The session window hit 100% at 08:15; from then on every turn failed with the usage-limit error, including the turns the timers' exits started, and a timer that fires into a failed turn is gone. Nothing woke the session at the 09:00 reset: ~5 h of the window unused, and the prompt cache cold. Two separate faults:

1. **The keep-warm timer lives inside the session.** A background shell (or any in-session scheduler) only wakes the session by starting a model turn; at a limit that turn fails and the wake-up is lost. Only a process outside the session can wait out the limit.
2. **The load was not stopped before 100%.** D-309 / D-402 already say to stop starting worker load near the limit and keep a reserve; nothing enforced it, and the task-manager learned its session % only when it checked.

## 1. Existing tools checked (D-007)

### 1.1 Claude Code's own scheduling

Checked against the Claude Code docs (code.claude.com: scheduled-tasks, tools-reference, hooks, routines, interactive-mode, remote-control, channels; 22.12.); the host runs Claude Code 2.1.353.

| feature | where it runs | at a session limit |
|---|---|---|
| `CronCreate`, `/loop`, `ScheduleWakeup`, `Monitor`, background Bash (the `sleep 2400` timers) | inside the local session; acts only by starting a model turn | the turn fails; the docs say missed fires don't catch up, and a self-paced loop whose iteration fails ends. This is the 22.12. failure. |
| hooks | shell commands on lifecycle events, no model turn | no timers; an `asyncRewake` hook can wake the session, which again needs a turn |
| cloud routines (`/schedule`, API triggers) | Anthropic's cloud | draw the same subscription usage and are *rejected* (not queued) until the window resets; they start new cloud sessions and cannot type into a local tmux session |
| Channels (an MCP server pushes events into an open session) | the local session | research preview, needs an org setting and a development flag; a pushed event is a turn, so it fails at a limit like a timer. The closest match to the owner's "MCP timer" wording, but no help at a limit. |
| **"Continue automatically at usage limit"** (`autoContinueAtUsageLimit`, default on for interactive subscription sessions since 2.1.234) | Claude Code itself | waits and continues the interrupted task after the reset. **Not started in Remote Control sessions**, and at most 3 continues in a row. AFClaude launches its task-manager with `--remote-control` (D-269 default), which explains why nothing resumed at 09:00 on 22.12. It also has no keep-warm part. |

Conclusion: nothing inside Claude Code can both survive a limit and keep the cache warm for a Remote Control session; the timer has to be the runner (outside the session, typing through tmux as every keep-alive start does). The "MCP" part of the owner's idea maps to the start / stop controls (§3.1), not to the timer. A side finding for the owner (§7): if a task-manager ever runs without Remote Control (D-269 allows it per category), the built-in auto-continue would resume it after a limit, against D-204, unless the repo settings turn it off.

### 1.2 AFClaude's own machinery (what the sprint reuses)

| need | existing piece | reuse |
|---|---|---|
| a process outside the session with its own clock | the resident runner (`runner.py` JOBS): the `watch` job (every minute) plans, a `planned` job acts at the stored time (`last_stretch`, `fillup`, `deferred_start`, `compaction`) | a new planned job `sprint`, planned by the watch pass |
| typing into the live task-manager session | `keepalive.fire` (send-keys into the tmux session, or a resume with `LAUNCH` = the newest Opus, high, D-043/D-408), `preflight`, `session_lock`, `record_typed` (driver "auto"), `verify_reply` | unchanged; a ping / resume is one more category |
| is the session idle / working | `compaction_busy_reason` (a turn or a subagent running), `last_activity`, `compact_timing.scan`, `run_active` | the keep-warm due time and the "busy: wait" rule |
| limit detection and its reset time | `stall_status` / `stall_info` / `parse_reset_text` (the transcript's limit notice), `evaluate` (reset passed + `RESET_GRACE` 90 s + live usage no longer at 100%) | the resume decision is `evaluate` with the sprint as its permission instead of an approved stall (D-206) |
| fresh usage at a limit | `fresh_usage` / `refresh_usage` (`claude -p /usage`, a local command: no model call, works at a limit) | the stop threshold, the week-full and extra-reset checks |
| an early (extra) weekly reset | `limit_ratio.reset_events` / `RESET_DROP` (a meter drops ≥ 2 points with the same reset time, §3.5 of usage_split_plan.md) | the same rule on the sprint's own readings (§3.6) |
| owner start/stop plumbing | run-now (`run_now.py`: `action_requests` rows, `tasks.py run-now`, MCP `afclaude_request`, the `request` job; owner-only; runs while paused) | `sprint start` / `sprint stop` are two more request kinds; the start's first message is a `work_on_now` with the sprint prompt |
| the week pace | `last_stretch_pace_text` (D-389 / D-391: weekly % still to fill / time to reset − 15 min) | the ping carries it |
| run end, fail-stop | `--run-stopped` (D-224), `failstop.fail` (alert + pause, D-235 / D-282), `notice_post_once` | unchanged |
| display | `pacing.next_run` → the quickview's "Holding until" tile, `fillTile` | a `sprint` kind |

Not reused: the dispatcher's stall continue (`continue_stalled`): it runs every 10 min (too coarse for reset + 1 min) and its `afclaude_run` refusal of task-managers (D-204) stays exactly as it is; the sprint path is separate and named. The window-start ping (D-277) is not needed: the resume itself is the first call of the new window and opens it at once.

## 2. Decisions this plan takes (task-manager, to record with the build)

- **A sprint is a stored row, not a mode flag.** New table `sprints` (additive migration): `id, project, session_id (at start), mode ('week_full' | 'extra_reset'), status ('open' | 'waiting_extra_reset' | 'ended' | 'failed'), started_at, started_by, weekly_reset_at (the normal reset at the start), extra_reset_at (mode 2, when seen), ended_at, end_reason`. Writes through `actions.py` (`sprint.start`, `sprint.update`, `sprint.end`, audited). At most one open sprint per install (it drives one project's task-manager and spends the account's week).
- **Owner-only**, like run-now (D-184 / D-190); an agent's call is refused and alerted.
- **D-204 exception scope:** only the sprint job may type into a task-manager after a limit, only for the sprint's project, only while its row is open, and only at a session reset that lies before the sprint's end. Everything else keeps D-204 / D-205 unchanged.

## 3. Design

### 3.1 Starting and stopping

- **CLI:** `tasks.py sprint start [--project P] [--mode week-full|extra-reset] [--stop-pct N]`, `tasks.py sprint stop [--reason ...]`, `tasks.py sprint status`. The start prints the run-now usage warning (it spends budget outside the plan) and the mode; `--mode` defaults to the setting `sprint_end_mode` (default `week-full`; the owner's 22.12. run is `extra-reset`).
- **MCP:** `afclaude_request(kind="sprint_start" | "sprint_stop", target=project, mode=...)`, one tool for both (the existing request tool, two more kinds), owner-only.
- **Dashboard:** a "Sprint" card on the temp dashboard (and the 4a dashboard when that page exists): mode picker, Start / Stop buttons → the same request kinds through the existing request endpoint; the card shows the status line of §3.7.
- **What a start does** (the `request` job, `run_now.sprint_start`): refuse if a sprint is open, automation for the project is paused (unlike run-now: a sprint is long-running automation, and a paused install would leave it unattended), or the week is already at the target; else insert the row (`open`) and do a `work_on_now` with `prompts/run_sprint.md` (§3.4) instead of `continue.md`. If the session is at a limit right now, the row opens and the first act is the resume at its reset. The fire record in the keepalive state is `handled["sprint:<id>"]` with `kind: "sprint"`.
- **What a stop does:** the row ends (`end_reason "owner stop"`), the next act sends `prompts/sprint_end.md` ("sprint over: finish the running step, write the state, run `--run-stopped`") if the session is live and not at a limit; no further pings.

### 3.2 The runner-side timer (keep-warm and resume)

One planned job `sprint` (`planned=True, paused="handler", on_interrupt="fail", session=True`, timeout like `fillup`). The watch pass (every minute) calls `keepalive.plan_sprint_act` (the pure plan: `sprint.observe` / `sprint.next_act`), which stores at most one next act with its time; the job (`_act_sprint`) then acts at that time.

*As built in S2:* the **start message** (`run_sprint`) is an act of the job too. The session reset is remembered in the runner state from the usage cache and from a limit notice, and **every** session reset gets a resume, also when the session idled at the stop without a limit notice (D-402). It stays due until a sprint message based on a usage reading after the reset was answered; a running turn only defers it, and the session's own requests don't settle it (one in flight at the reset, or a worker's notice taken while it holds at the stop, would else cancel it). So nothing depends on the session having a turn (22.12.); a session that worked through the reset by itself gets the one resume when it next idles. A resume due within 55 min of the last request replaces the ping before it. Each attempt is on record before it is typed (not saved = not typed), so a restart neither loses nor doubles it. The usage reading takes a while, so the session, pause, busy, owner-typing and open-sprint checks are repeated right before the typing; "not now" is no attempt. The busy and typing checks hold only for a live terminal: a process that died mid-turn is resumed. An act that can't be sent for 15 min (the owner holds the session, a turn hangs) is alerted once and keeps waiting. The plan, for the open sprint's session (`current_session(sid)`, so a /clear's successor is followed):

| state of the session | next act |
|---|---|
| at a session limit (`stall_status`: the last entry is the limit notice, reset known) | **resume** at reset + `RESET_GRACE` (90 s, "~1 min"); the act runs `evaluate` (live usage no longer at 100%) and fires `prompts/sprint_resume.md` |
| at the weekly limit / week ≥ target | the end rules of §3.6 |
| live, idle, its last request of its own (main thread, not subagents) older than `sprint_keepwarm_min` (45) | **keep-warm ping** now (`prompts/sprint_ping.md`) |
| live, a turn running | nothing (its own requests keep the cache warm); recheck next minute |
| live, idle, but a compaction / hand-off flow running (D-262), a `session_lock` held, or workers held (D-340) | wait for its end, then the 45-min rule from the flow's last turn |
| the tmux session gone | resume through `fire`'s resume plan (`LAUNCH`, D-043), as a start does |

Rules:
- The keep-warm clock counts **main-thread requests only**: a running background worker does not warm the task-manager's cache (its own transcript, its own prefix). The ping is due 45 min after the main thread's last request, so a ping lands ≤ 50 min after it with the 1-min watch cadence and the act's own latency (D-309: under 60).
- The task-manager's own `sleep 2400` timers are dropped in a sprint (the rule in `manager_project.md` gets a sprint line): the runner's ping replaces them, and two timers would double the keep-warm turns.
- A ping is tiny on purpose (a few lines, §3.4): at a warm cache it costs a cache read of the context, ~0.1-0.3% of a session per ping at 150k tokens. The reserve D-309 asks for (~5%) covers ~10 pings before a reset.
- Typing goes through `fire` (send-keys; the message must be one line, ≤ `TMUX_LINE_MAX`) with `record_typed(driver="auto", prompt="sprint_ping" | "sprint_resume" | ...)` and `verify_reply` (VERIFY_TIMEOUT 10 min). There is no shared "type into a live idle session" helper today: the compaction callers compose `preflight` (plan send-keys), `session_lock`, `owner_typing`, `session_idle` and `compaction_busy_reason` by hand. S2 extracts that into one helper (`keepalive.send_to_idle`) and the ping uses it. `owner_typing` applies (the owner may be typing in the session): a hit waits `OWNER_BUSY_RECHECK` (5 min) and is no failure.
- The sprint's own state is its row, never `run_active`. For the other readers (inbox, fill-up, hand-off, quickview) `run_active` was first meant to stay as it is (a run ends after `RUN_IDLE` 15 min quiet); since S4 an open sprint is a going run for them too, see §3.8.
- Caps (sanity, not budget): at most one ping per 20 min; at most one resume per session reset; both counted in the sprint row's record, **not** against `MAX_FIRES_PER_WINDOW` and not against the D-373 top-up cap.

### 3.3 The stop threshold and how the task-manager learns it

- Setting `sprint_session_stop_pct` (default 93, range 85-97; D-402's ~92-95). Below it the task-manager works at the D-275 pace (fill the window, finish in its last hour). At it: no new worker load; running workers finish; the task-manager waits on the runner's pings until the reset.
- D-399 / D-412: inside the last 40 minutes before the session reset (`sprint.FINAL_FILL`, one constant) the stop rises to `sprint_final_hour_pct` (default 99; the key keeps its S1 name): the window may fill up only then, so a limit hit stands still for at most 40 minutes and the cache (one hour) survives it.
- The task-manager learns the numbers from three places, all from the same function (`sprint.status_line`): the start / resume message (the stop, the final stop, the window end, the mode, the week target and the week pace), every ping (the current session %, the stop that applies now, minutes to the reset, the week %), and `keepalive.py --decide`, which prints a sprint line while a sprint is open (the task-manager's 30-min check, unchanged).
- **Runner-side guard:** the runner reads the session % before every ping (`fresh_usage`). If it is at or above the stop that applies, the ping says "at the sprint stop: start no new load" in its first line. The runner cannot stop workers itself (no kill of the owner's processes); the hard guarantee is the resume at the reset (§3.2), which is what was missing on 22.12.

### 3.4 Prompts

- `run_sprint.md` (the start): what the sprint is (D-403), its mode and end (§3.6), the stop rules of §3.3, "no own sleep timers: the runner pings you at most every 50 min while you are idle", "when you are told the week is full in mode extra-reset: post the notice and tell the owner in chat".
- `sprint_ping.md`: `[keep-alive] Sprint keep-warm (D-403): session {s}% (stop {stop}% until {final_from}, then {final}%), resets {reset}; week {w}% of {target}% ({pace}). Check workers, note progress, start load only below the stop.`
- `sprint_resume.md`: `[keep-alive] Sprint resume (D-403): the session reset at {reset}; the new window ends {end}. Re-read {progress} and continue; the stop rules above still apply.` (After a limit the cache is cold anyway: the resume message is the only point where the context is re-read.)
- `sprint_end.md`: the end reason and "stop cleanly, `--run-stopped`".
- `sprint_week_full.md` (mode extra-reset, §3.6).
All pass through `session_message` (project values, the rules hook, D-225) like every keep-alive prompt; `owner_words.KEEPALIVE_PREFIXES` gets the new prefixes (usage split's history matcher).

### 3.5 Interaction with the night gate, the last stretch and the fill-up

While a sprint is open, its project's **window starts, postponed / planned starts, last-stretch slot starts and top-ups, and fill-ups do not fire**: each logs `skipped: sprint #<id> drives the session (D-403)` and records its key as handled, so nothing is replayed after the sprint. Reason: they would type a second continue into a session the sprint already drives, and the fill-up / top-up exist for the gap the sprint closes. Other projects' starts are skipped too (the sprint spends the account's week; two task-managers would compete for one window). When a sprint ends, the next regular start decides as usual (D-205).

*As built in S4:*
- `sprint_hold` answers for every project whether a start may run: no while a sprint is open, also one that waits days for the extra reset. `skip_for_sprint` logs the skip with the sprint's number and records the key as handled. It is asked where the start is decided and again under the session's lock right before it types, so a sprint opened in between wins. A run-now is the owner's own start and is not held.
- **Right after the end** a start is not skipped but tried again every 2 min (`SPRINT_ENDING_RECHECK`) until the end message is done; while that project is paused no end message comes, so nothing waits for it. The other projects wait for it 20 minutes at most (`SPRINT_ENDING_OTHERS`): the sprint's last turn can go on for hours after a stop, and only a start of its own session would come in between.
- **While the sprint's own project is paused** nothing is held back (D-422): the other projects start as usual. After the resume the hold is back; a run of another project started meanwhile just goes on beside the sprint. An install-wide pause lifts nothing (it holds every start itself).
- **Held messages** (the message box, proposal notices; D-422): normally a message that can't be typed in waits at most until the next window start, which takes it along (D-244). While a sprint keeps those starts back, in whichever project, it has no deadline: it goes in as soon as it can. After the sprint (or from the pause of its project on, for the other projects) the deadline counts from then (`sprint_held`, `inbox.held_deadline`).
- **An agent's proposal wakes no one** while the starts are held back (D-405, D-422): the notice waits and the wake comes after the sprint. A run-now on the sprint's own project is refused in every state, saying what the sprint is doing (starting, going, paused, waiting for the extra reset).
- Not built: the week pace in the ping during the last stretch (the paragraph below). Each message's status line names the week and its target. Whether a sprint should slow down for D-389 at all is open, since it is meant to fill the week as fast as its windows allow.

The week pace: in the last stretch's span (or whenever the sprint's week target would be reached before the end), the ping carries `last_stretch_pace_text` (D-389 / D-391), and the per-window stop of §3.3 still caps each window. Outside it the sprint simply fills each window to the stop (that is the sprint's point: the week fills as fast as the windows allow).

### 3.6 The end of a sprint (D-404)

Week target = `last_stretch_target_pct` (99, D-368); `fresh_usage` before every act and every 5 min while waiting.

- **Mode `week-full`:** ends when the week reaches the target (`end_reason "week full"`), or at the normal weekly reset if that comes first (`"weekly reset"`), or on the owner's stop. At the end the runner sends `sprint_end.md` if the session is live and not at a limit; else it only ends the row and notes PROGRESS.
- **Mode `extra-reset`:** phase 1 as above, but reaching the target does not end it:
  1. the runner sends `sprint_week_full.md` ("the week is at {w}%: stop new load, post the notice 'Week full: use your extra reset to continue the sprint' and tell the owner in chat"), and posts the same notice itself (`notice_post_once`, key `sprint:<id>:week-full`), so the owner is told even if the task-manager's turn fails; the row goes to `waiting_extra_reset`;
  2. while waiting, **pings continue at the 45-min rule** (D-309: the cache stays warm for the turn after the extra reset) as long as the week is below 100% and the session below its limit; at 100% weekly no turn can run and pings stop. The runner reads the usage every 5 min (`claude -p /usage` is a local command, no model call, so it works at a limit);
  3. the extra reset is seen when the weekly % drops by ≥ `RESET_DROP` before the stored normal reset time (limit_ratio's rule; the reset time may move with it: any drop before the stored time counts). The row records `extra_reset_at`, goes back to `open`, and the act sends `sprint_resume.md` (if the session limit is still on, the resume waits for its reset as in §3.2);
  4. phase 2 fills the new week until the target again, then ends (`"week full after the extra reset"`). It never asks for a second extra reset.
  5. The normal weekly reset arriving while waiting (the owner did not use the extra reset): ends the sprint (`"weekly reset, no extra reset used"`), notice to the owner.
- Mode 2 cannot be verified on purpose (an extra reset is the owner's action): the build tests it on recorded sample rows (the 21./22.10. one-off reset and the 22.12. one if it happens) and a synthetic drop.

*As built in S3:*
- **Where the rules run.** Every live reading of the job (`_sprint_usage` before a message, `look` in a check) goes through `_sprint_rules`: `sprint.end_decision` on it and the reading before it (`last` in the runner state). What it decides goes into the row at once, the owner's notice first (posted once per sprint and kind); the message to the session is planned from the row at the next tick, so a restart in between loses nothing and doubles nothing.
- **Three new acts.** `check`: only the usage read, nothing typed, also while the session works or the owner types. It is due every 5 min while waiting (a sampler reading in between counts), and at once when the usage cache would decide something or the week's reset time has come; the cache itself never decides. An open sprint so sees a full week with the sampler's next reading (15 min) at the latest. `week_full`: `sprint_week_full.md`, once. `end`: `sprint_end.md`, once.
- **The notices are the runner's alone**; the week-full message asks the session only to tell the owner in chat, so there is one notice, not two.
- **Who gets a message.** `week_full` and `end` go only to a running session that is not at a limit and whose last request is under an hour old: a cold or stopped one would re-read its whole context only to hear "stop". The end message waits for a running turn, for 5 h at most. Three failed end messages: alert and pause, but the row stays `ended`. Three failed week-full messages: an alert only (D-415 as edited, §3.9), and the checks go on; an unread usage counts for the checks, never for this message. Not told in time because the owner holds the session: no alert.
- **Pings while waiting** as §3.6.2, and none once the cache is cold.
- **A drop before the week was full** (mode extra-reset, phase 1) is the extra reset: phase 2 starts and no second one is asked for. In mode week-full a drop is only more room.
- **A drop within 5 min before the stored weekly reset** (`RESET_SLACK`) is the scheduled reset. A reading before the stored time that shows another reset time (over 5 min apart) moves the stored one; a missing one is filled in.
- **A usage reset early** (`sprint.early_reset`: the session's window moved, or an extra reset at a limit) clears the remembered limit and window (`lifted`), and the resume is due 90 s later, with that reason in its text. A window whose reset time only moved earlier while still full is waited for until the new time. A session window reset at most 5 min early keeps its old reset time (`observe`), so its resume comes at the usual minute.
- **A failed check** is tried 3 times, 8 min apart, then the sprint fails with alert and pause (D-415); a reading of the sampler that worked in between starts the count again, one without the weekly % does not (it is no reading: learned, it would also hide the extra reset).
- The replay of the recorded samples (`test_sprint_job.Recorded`): waits from 22:15, resumes at 22:32 after the reset (the week from 100% to 8%, its reset time unchanged, the session's window reset too), then a resume at each session reset and pings under 55 min apart until the normal weekly reset ends it.

### 3.7 Counting and display

- **Run kind `sprint`:** the fire records (`handled["sprint:<id>"]`, one per resume with `"sprint:<id>:r<n>"`) carry `kind: "sprint"`, and `run_metrics.fire_kind` maps the `sprint:` prefix to `sprint` (today an unknown prefix, like run-now's `request:`, falls into "other"), so run end (D-224), run_metrics, the forecast and the ETA can tell them apart. Like run-now and the top-ups, sprint fires are not counted in `st["fires"]` (the night cap). Pings are typed messages (category `sprint`), not fires.
- **Usage split:** a sprint's prompts are `driver="auto"` (AFClaude's), category as any run's; sprint windows are single-side windows and feed the session→week ratio like a night run's (limit_ratio, no change).
- **Forecast / ETA / budget:** sprint usage is AFClaude usage outside the night plan, like run-now: the night budget (`budget_decision`) sees it as spent; `run_metrics`' fill-rate medians **exclude** sprint windows (their pace is the stop's, not a night run's), tagged so the usage review can compare. `stage_eta` counts the sprint's remaining windows as run time until the sprint's end.
- **"Holding until":** `pacing.next_run` returns `kind "sprint"` while a sprint is open: the tile reads `Sprint` with the next act (`keep-warm 14:42`, `resume 09:01`, `waiting for your extra reset`), the mode and the end condition; the quickview's run list labels the sprint's runs; the dashboard card shows the same line.

### 3.8 Hand-off and /clear during a sprint (D-328 / D-340)

- The mid-run hand-off at 150k and the run-end save go on as in any run (`compaction_check` / `compaction` jobs); both hold `session_lock`, and the sprint plan treats a running flow as busy (§3.2), so a ping never lands inside a save, a /clear or the hand-off back, and the D-340 hold / go of workers is untouched.
- After the /clear the session id changes: the sprint follows `current_session` (the clear link), never the id stored at the start; the 45-min clock restarts at the hand-off-back turn.
- The sprint itself does not trigger compaction; at a resume after a limit the cache is cold anyway, so the compaction check's break-even (D-238) decides as it does at a start.

*As built in S4:*
- **An open sprint is a run that goes on** (`sprint_run`, read by `run_active` and `run_ended`), from its answered start message until its row ends: also older than 5 h, idle at its stop, at a limit until the reset, or waiting for the extra reset. So the run-end hand-off waits for the sprint's end, and only the mid-run clear at 150k can come before it; its text names the sprint's own stop and end instead of a budget of the night (`_mid_sprint_text`).
- **No save starts within 40 min (`COMPACT_GUARD`) before a sprint message** that needs the warm cache (`sprint_soon`: start, resume, week full, end). A ping does not hold it: the hand-off is a turn too and keeps the cache as warm, and with a ping every 45 min almost no save could start. A check types nothing. No save starts at a full week either: no turn could run.
- **The end of a started sprint is a clean stop of its run**, at the row's own end time (`_sprint_stopped`), also for a failed one: what the session does afterwards is neither the sprint's run nor a new one started in chat (D-417).

### 3.9 Failure handling (D-234 / D-235 / D-282)

- A ping or resume that the preflight refuses, that fails to type, or that shows no reply within `VERIFY_TIMEOUT`: `failstop.fail` (alert + automation paused for the project, D-282 for now) and the sprint row → `failed` with the reason. S2 made this a bounded retry: 3 attempts a minute apart (`sprint.TRIES`; each send waits out `VERIFY_TIMEOUT` first), then the failure as above; never an endless loop and never a silent end. A reading without a session meter spreads its 3 attempts over 16 min (`sprint.METER_RETRY`); a reset that hasn't happened yet is waited for (10 min) at 100% and also at the sprint's stop; a /clear that landed late fails at once with its follow-up command in the alert (it is reported only once). The owner holding the session is no failure. The owner starts a new sprint after looking.
- *As built in S4 (D-415 as edited):* while a sprint waits for the extra reset, a week-full or keep-warm message that gets no reply in 3 attempts, or meets a full meter, neither fails the sprint nor pauses anything: one alert for the whole wait (`_sprint_unanswered`), and the usage checks go on, so the extra reset is still seen. The keep-warm message is not repeated for the same silence, and once the cache is cold no further attempt is made: the next check then gives it up, with the same alert (`_sprint_gone_cold`; with a 10-min wait for each reply that is after the first or second attempt). Outside that wait the 3 attempts, the failure and the pause stay. A reply is also recognised when the message was typed during a turn and Claude Code queued it (`_keepalive_landed`).
- A usage reading that fails: as everywhere (`fresh_usage` alerts and pauses), but only at the act's last attempt (S2: the first two only log); the sprint fails with it, it never pings or resumes blind. A reading fetched before the act began is refused (`_sprint_live`): `fresh_usage` returns a cache of up to 10 min when the refresh failed, and that is a failed attempt; one under 2 min old is only too young for claude to renew (the sampler was just there), so the act looks again a minute later and nothing is counted.
- The reset passed but live usage still shows 100% (the reset slipped): a documented retry, every minute for up to 10 min (`sprint_resume_wait_min`), then an error (D-234: a timeout is an error).
- The runner down across a reset: the act is planned, not missed silently: on restart the plan sees the overdue resume and fires it (an act cut off by a restart fails, `on_interrupt="fail"`, D-257).
- Automation paused while a sprint is open (any cause): the sprint stops acting and its card says so; resuming automation lets it act again if it is still open (its end rules decide first). Meanwhile the other projects' starts run as usual (D-422, §3.5).
- **Known gap: the extra reset used and the week filled again, both while automation is paused.** The job reads nothing during a pause and compares the first reading after it with the last one before it: a week that went 99% -> 5% -> 99% shows no drop, so the sprint goes on waiting for an extra reset that is already used, until the normal weekly reset ends it ("no extra reset used"). A pause during which the week is only partly refilled is no problem, the drop still shows. What to do then: stop the sprint by hand. Not fixed: it would need the sampler's stored readings of the pause to go through the end rules, which today decide on live readings only.
- Pre-release (D-282): the sprint's pause sites join the list the pre-release step turns into alerts.

## 4. Order

S1 (the row and its plumbing) → S2 (the plan and the job, the core of the request) → S3 (the end modes) → S4 (gate interaction) → S5 (display and counting) → S6 (prompts and rules). S5 and S6 can run in parallel after S2; S4 after S2.

## 5. Settings (actions.SETTINGS, group "budget")

`sprint_end_mode` (`week-full`; `extra-reset`), `sprint_session_stop_pct` (93; 85-97), `sprint_final_hour_pct` (99; 95-100), `sprint_keepwarm_min` (45; 20-50), `sprint_resume_wait_min` (10; 2-30). The week target is `last_stretch_target_pct`.

## 6. Steps

Each step: one worker branch, tests under `unshare -Urpf --mount-proc`, `test_typing` passing, no live restart in the step (the task-manager deploys). **Live** = touches code the running keep-alive imports (gate / keep-alive): Opus build and Opus review.

**S1 Sprint row, actions, CLI and MCP (not live). Status 22.12.: built on branch `sprint-s1`, awaiting review.** Additive table (no schema_version bump), `action_requests.params` (additive column) carries a start's mode / stop and a stop's reason; the stored mode is `week_full` / `extra_reset`, the owner-facing one `week-full` / `extra-reset`; the row also has `stop_pct` (a start's own stop); `run_now.py` handles both request kinds by writing / ending the row only (outcome `recorded`), so a sprint can be opened and closed end to end, nothing acts. Not in S1: the week-at-target refusal of a start (needs usage, S2); `autoContinueAtUsageLimit` is a User / managed key (not read from a repo `.claude/settings.json`), so it is left for the owner (§7). `store.py` migration (`sprints`), `actions.py` (`sprint.start / update / end`, owner-only, audited; one open sprint), the settings of §5, `tasks.py sprint start|stop|status`, `afclaude_request` kinds `sprint_start` / `sprint_stop` (queued as requests; the handler comes in S2). New module `sprint.py` (mypy --strict) with the pure parts: `status_line`, the stop that applies at a time (§3.3), the end decision (§3.6) on given usage readings. Tests: migration, owner-only refusal, a second open sprint refused, the stop / final switch at reset − 60 min (40 min since D-412, changed in S2), end decisions for both modes on synthetic readings. Done: a sprint can be opened and closed from CLI and MCP; nothing acts yet.

**S2 The sprint job: keep-warm and resume (LIVE, Opus). Status 22.12.: built on branch `sprint-s2`, awaiting review.** What differs from the text below is in §3.2 and §3.9 ("as built"). A sprint still can't be started: every way to open one is refused while `actions.SPRINT_READY` is False; S4 (after S3) sets it. L3a is done: `run_now.sprint_start` reads the usage live, refuses a week at its target and stores `weekly_reset_at`. Left to S3: `sprint_end` / `sprint_week_full`, the weekly end rules. *From the S1 review (L3a): `run_now.sprint_start` leaves `weekly_reset_at` NULL; S2 must set it at the start from the usage reading (else the weekly-reset end rule never fires and any weekly drop counts as the extra reset), or S3 must refuse to decide without it.* `runner.py` JOBS `sprint` (planned; with its `runner_timeout_sprint` setting, the `TICK_HOST_CALLS` budget and the `ACTS` entry test_runner checks), the watch pass calls `sprint.plan` (`store_act`); `keepalive.send_to_idle` (§3.2); act → `sprint.act` using `keepalive.fire / preflight / session_lock / evaluate / compaction_busy_reason / current_session`; `run_now` handlers `sprint_start` (row + `work_on_now` with the sprint prompt) and `sprint_stop`; fire records `kind "sprint"`; caps of §3.2; failure handling of §3.9. Tests (all with patched send / tmux / usage, no real signals): ping due at 45 min of main-thread silence and not counted from subagent requests; no ping while busy, locked or in a compaction flow; resume at reset + 90 s only when live usage < 100%, the 10-min slipped-reset retry then an error; one resume per reset; a /clear successor followed; a refused preflight fails the sprint and pauses; the dispatcher's D-204 refusal unchanged (existing tests pass). Done: on a test session in the rehearsal environment (testenv), a forced limit notice with a reset 3 min ahead is resumed at reset + 90 s, and an idle session gets a ping at 45 min.

**S3 End modes and the extra reset (LIVE, Opus). Status 22.12.: built on branch `sprint-s3`, awaiting review.** What differs from the text below is in §3.6 ("as built"); the five points of the S2 review are in it, and `sprint_end.md` / `sprint_week_full.md` are written (S6 keeps the rest). `SPRINT_READY` stays False. `sprint.plan` end rules: week-full, weekly reset, owner stop; mode extra-reset: the week-full message + `notice_post_once`, `waiting_extra_reset`, the 5-min usage reads, the drop detection (reuse `limit_ratio`'s `RESET_DROP` rule as a shared helper, not a copy), the resume after it, phase 2's end, the normal reset while waiting. Tests on recorded sample rows (the 21./22.10. one-off reset) and synthetic drops, the reset time moving with the drop. Done: both modes end where §3.6 says on replayed readings.

*From the S2 review, for S3:*
- The extra reset must clear the sprint record's `full` (the week-full mark in the runner state) and the stored act, or nothing is sent in the new week.
- A full week needs its end rule and its message: S2 only stops sending there.
- Decide what pings and usage checks do in `waiting_extra_reset` (S2 drives open rows only).
- Don't rely on the row's `session_id` after a /clear: always go through `current_session`.
- Notice a session reset that moved **earlier** than the remembered one: S2 waits for the remembered time.

**S4 Gate, last stretch and fill-up while a sprint is open (LIVE, Opus). Status 23.12.: built on branch `sprint-s4`, awaiting review.** As built: §3.5 (every other start skipped, the wait right after the end), §3.8 (an open sprint is a going run, the guard before its messages, the end as a clean stop), §3.9 (unanswered messages while waiting for the extra reset). The points the S2 and S3 reviews left are in it. `SPRINT_READY` stays False: turning it on is a separate one-line step after the review.

Tests: `test_sprint_gate` (each other start skipped and not replayed, the going run, the queued message; `Beside`: held messages, proposal wakes, run-now, a paused sprint), `test_sprint_job` (D-415), and `test_sprint_e2e`: the runner's own loop with its real child processes against a fake session, from the start over a ping, a restart of the runner, the resume, the full week, checks that type nothing and the extra reset to an end message typed after the row has ended. The last-stretch pace of §3.5 is not in the ping (D-421: a sprint fills the week as fast as it can).

**S5 Counting and display (not live code, but export_quickview is imported by the live system). Status 23.12.: built on branch `sprint-s5`, awaiting review.** As built:
- `pacing.next_run` kind `sprint` (given by the caller; the sprint's next act takes the place of the gate's next start). `export_quickview.sprint_view` reads the sprint row and the job's stored act (`acts["sprint:<id>"]`) only, it never plans: keep-warm, resume, usage check, waiting for the extra reset, running turn (no stored act), paused.
- Temp dashboard: the "Holding until" tile shows the sprint; a Sprint card with stop, and start once `actions.SPRINT_READY` is True (hidden while it is False and no sprint is open); `POST /afclaude-api/sprint` (inbox_api, owner) queues `sprint_start` / `sprint_stop`. No card on the 4a dashboard page: its pages aren't built yet.
- Request lists (`tasks.py run-now list`, quickview): a request's target shows as the project's name, sprint kinds in words. A `recorded` outcome's note was already shown (stored as the reason); `run_now`'s sprint notes are reworded without ids.
- `run_metrics.summary` and `fillup.fill_rate` leave runs of kind `sprint` out of the fill-rate medians.
- `stage_eta`: while a sprint is open, this week's capacity is every session window back to back until the week is at `last_stretch_target_pct`, instead of the night plan. No extra reset is predicted; these windows serve only the stages of the sprint's own project (S5 review), and while that project is paused the night plan stands (D-422).
- `owner_words.KEEPALIVE_PREFIXES` needed no change: every sprint message starts with `[keep-alive]` (checked in test_owner_words).

**S6 Prompts and rules (not live code; prompts are read at each send).** `prompts/run_sprint.md`, `sprint_ping.md`, `sprint_resume.md`, `sprint_end.md`, `sprint_week_full.md`; `manager_project.md`: in a sprint no own sleep timers, the stop rules, the week-full notice + chat; `keepalive.py --decide` sprint line (this one is live: fold into S2 if S6 runs before S2's merge); `prompts/README.md`. Tests: `test_prompts` renders each with its fields. Done: a rendered start / ping / resume reads as §3.4.

## 7. Questions for the owner

- None blocking. Owner question #114 is answered by D-404 (both end modes; the 22.12. run is mode 2).
- To confirm while building, task-manager readings: (a) other projects' starts are skipped while a sprint is open (§3.5); (b) a sprint refuses to start while automation is paused (§3.1), unlike run-now; (c) the default stop 93% with the 99% final stop (§3.3), which joins D-402 and D-399; settled by D-412: 99% only in the last 40 minutes.
- Side finding (§1.1), separate from the sprint: Claude Code's built-in "Continue automatically at usage limit" is on by default and skips only Remote Control sessions. Today every AFClaude task-manager runs with Remote Control, so D-204 holds; should the repo settings set `autoContinueAtUsageLimit: false` anyway, so a launch without Remote Control (D-269) can't continue a night run after a limit? A settings change, so the owner decides.
