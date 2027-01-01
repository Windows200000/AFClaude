# AFClaude watches a run's pace (D-698, D-478, D-412; task #167)

Owner: AFClaude monitors the usage and "only remind[s] the agent ocasionally if its on track to fill early, on track to
not fill, and especially when it gets near the target and when ut hits the target". Before, the prompts told the
task-manager to look itself every 30 minutes and after each worker.

## Rule (`pace_watch.py`, pure)
After every usage reading of a run (every 5 min, `run_readings`) `assess()` compares
- **needed**: session % still to go to the target / hours to the window's end;
- **real**: the rise over the last 30 min of this window and this run (at least 20 min of readings).

Target: `session_stop_pct` (95) at the session reset, less when the week's top comes first. In the last stretch or before a week
goal: the week's pace (`fillup.last_stretch_pace`) in session %, the same numbers as `last_stretch_pace_text`.

| state | when | threshold from |
|---|---|---|
| early | full more than 1 h before the end, and the real pace is 10 %/h or more above the needed one | D-275; error of the pace |
| short | 10 session % or more would be missing at the end (week: 1 weekly %) | a rest under that is the fill-up's |
| near | what is left <= what the running workers still add (without any: 2 %) | measured, below |
| reached | the target | |
| fill | the time to fill up to 99% before the reset; only if the run was held back before | D-412 |

`step()`: a state is told once; early and short after they held 10 min, again only after another state held in between, and
45 min or more after the last line. Near, reached and fill once per window, at once. No line: a reading missing or
older than 20 min, a sprint (own messages), a fill-up run (its message says it), no run.

## Measured (19.12. to 1.1.: 854 readings in 24 windows, 503 workers)
- The pace of the last 10, 20, 30, 45 or 60 min misses the next half hour's by the same 8 %/h (median; mean 10): 30 min.
- A worker: 12 min median, 37 min the longest tenth. Session %/h with 0, 1, 2, 3, 4 workers running: 4, 19, 28, 38, 48.
- After the last start until all running workers ended (77 times): median 2 % a worker, 3 % is enough in three of four.
  `carry_per_worker()` measures it live from the last 20 such moments (default 3 %, at most 15 % together).
- The fill-up starts the time the rest takes at the measured run pace x `fillup_factor` before the reset (95 to 99 % at 30 %/h:
  9 min), at the earliest 40 min, at the latest 15 min before it (a worker's work must land before the reset).

## Replay on those windows
54 lines in 24 windows, 2.3 a window (at most 5). Early 20: in 12 the window was full more than an hour too early, in 8
the session slowed down shortly after. Short 6: 5 right (the run stood still), 1 with 1 % of the week left. Near 13: 11
reached the target within 45 min. Reached 12, fill-up 3. Simplified there: the ratio (0.16), the run rate (30 %/h) and the
last stretch (10 h) are fixed, a worker counts from its recorded start to its end.

## Delivery
1. The line waits in the keep-alive state (`pace_lines`, one per session). The next hook of the session takes it: the prompt
   hook (a worker's report, a timer, the owner; `hooks/delegation_reminder.py`), and the hook after a tool call
   (`health_notice.py`, once the owner allows its line in the project's settings). Cost: the line (~60 tokens).
2. An idle session is woken only for: on track not to fill, target reached with workers running (both when no hook took the
   line for 5 min), the fill-up's start (at once). A wake re-reads the context from the cache (~140k tokens at a tenth of
   the price), so only within the cache's hour, never while the owner types (`send_to_idle`), never a closed session. The
   keep-alive's own fill-up run, where planned, does it instead. Act job `pace`, as the sprint's.
3. A line whose state is over before it was taken is dropped.

`keepalive.py --decide` and `usage_report.py` print the same numbers (`keepalive.pace_now`, `pace_watch.numbers`).

Not changed: a sprint's own rule (99 % in the last 40 min, `sprint.FINAL_FILL`) and the keep-alive's fill-up run (D-212).

## Prompts
New, editable: `pace_early`, `pace_short`, `pace_near`, `pace_reached`, `pace_fill`. Changed wording, same variables (an owner's
edit goes on working): `manager_project.md` (four bullets), `run_last_stretch.md`. Kept: the hourly turn (D-309), 5 % for own
turns, the clean stop, everything of a sprint.

## Tests
`test_pace_watch.py`: thresholds, no flapping, carry, fill-up times, week goal; state, hooks, wake and its guards in the
keep-alive.
