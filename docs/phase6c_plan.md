# Phase 6c: read pages (implementation plan)

Plan for design §13 step 6c: give the colour-first pages (`dashboard_design/16_pages.md`, D-512) real data, read only. The pages exist as TS views over made-up data (`dashboard/web/src/views/`, `preview/*`); 6c adds the typed endpoints, the server-side reads behind them and, per page, a small adapter from the API types to the view's props. Writing is 7a and 7b; isolating project chats is task #131 (both only listed in §7). Each step in §5 is one worker branch of about 60 to 80 turns.

Binding inputs: D-512 (colour-first redesign; Home and the colour picker are the reference), D-433 (short left menu), D-453 (no separate task list; a phase shows its subtasks), D-452 (every notice names its project), D-455 / D-456 / D-448 / D-449 (where chats run), D-457 (each project has its own colour), D-508 / D-509 / D-513 / D-545 / D-569 (Decisions), D-502 to D-506 (priority, highlighting, repeating projects), D-298 / D-299 / D-196 / D-149 / D-192 (who sees what), D-297 (no charts), D-279 (questions in full), D-365 (past items stay reachable), D-538 (a setting with no effect is not shown), D-541 (no smallest-budget setting), D-562 (what the owner settled is not undone), D-198 (machine users can be owners), D-307 (one phase ahead), D-411 (one review per normal step, more for login and live code; finished branches share one full suite run).

## 0. Already decided

- **The views stay; 6c feeds them.** A page's data type in `views/` is the target. The API's models are generated into TS; one adapter per page (`web/src/data/<page>.ts`, on the pattern of `accountPage.ts`) maps them to the view's props. A view changes only where the server knows something it can't show yet, or can't deliver its shape (named per page in §4).
- **One main read endpoint per page**, plus detail endpoints where the content doesn't fit one response (cap 256 KiB, `routes.RESPONSE_MAX`).
- **Two read sources, nothing else** (design §4). DB reads in `dashboard/pages/*` over `read_views.py` (mypy --strict; no model code). Everything that needs model code or host state (`pacing`, `limit_ratio`, `stage_eta`, `keepalive`, `compact_timing`, `run_metrics`, `fillup`, `~/.claude.json`, transcripts, tmux, disk sizes) comes from the `status_snapshot`, written on the runner side. A test walks the imports of `dashboard/*` and `read_views.py` and fails on a model module.
- **Errors (D-235).** A failed DB read is 503 `unavailable`. A snapshot section that failed to build is shown as that error, never as an older value or a default; a section older than 3x its cadence is marked stale. A part of a page that has no data source yet says so or is absent; it is never filled with a sample or a guess. A button whose write does not exist yet (7a, 7b) answers with a visible "not built yet" message.
- **Times are ISO 8601 UTC**; the client formats them in the user's zone (D-148, D-230). The server sends no formatted times. Sentences the server has to word (History, a past night) carry instants as separate fields.
- **Paging:** lists take `limit` and `before` (`api_types.PageParams`, built).
- **Roles are enforced on the server.** A field the reader may not see is absent from the response, not hidden by the page. The router's page restrictions (`shell.ts` `RESTRICTED`) only mirror this.
- **Markdown** is rendered and sanitised on the server (`dashboard/markdown.py`, `SanitizedHtml`, built) for documents, reports and hand-off text. Questions, decision words, prompts and messages reach today's views as plain text.
- **"Holding until"** (D-166, D-200, D-201, D-224): `pacing.next_run()`'s time assuming no more usage; "Running" only while a run goes; "Paused" while paused.

## 1. Today

Built:
- Endpoint table with path and query parameters, paging, roles, project checks, `SanitizedHtml` and codegen (6a; 6c R0).
- Markdown rendering and sanitising (6c R2, Python side).
- The `status_snapshot` table, `actions.snapshot_put` and the runner job `status_snapshot.py` (3a S9(b)), with four sections: `usage`, `next_run`, `threshold`, `runner`.
- `run_log` decisions and `driven_sessions` rows written by the runners.
- Sign-in, set-up and Account are live in the real app (6a, 6b): `app.ts` wires only these.

Not built: every other read endpoint, `read_views.py`, any adapter. All other pages exist only over preview data.

No table or column exists at all for:

| what the pages show | missing | in 6c |
|---|---|---|
| a project's colour (every page, D-457) | `projects.color` | add the column; while empty, a fixed palette by project id |
| highlighted (D-503) | a mark per project | absent (nothing is marked) until 7a |
| repeating projects: steps, nights, last and next run (D-485 to D-487, D-506) | all of it, runner support included | the section is empty; needs its own stage |
| the one priority list with splits (D-490, D-502, D-504) | a stored order below project rank | shows today's `store.execution_order` |
| where chats run (D-455) | settings, place per project, any isolation | "server only" until #131: the choice is not on the page |
| meaning colours, checks for everyone, "only for me" colours (D-472, D-473, D-496) | storage | defaults until 7b |
| invites | a person invite | the list is empty until 7b |
| a message box per project | inbox messages have a session, no project | threads appear under AFClaude's project only |

Data that exists but doesn't fit:
- **All 491 decisions are install-wide** (`project_id` is NULL), so the Decisions page would list everything under "For all projects" until they are sorted into projects.
- Subtasks exist only where stage titles follow "Name N[x]: title" (`export_quickview.PHASE_RE`); any other stage is a phase without subtasks.
- `main` has changes the preview branch lacks (a notice is dismissed as solved or replaced with a reason, D-564 / D-568; keep-alive and fill-up timing). Step S0 merges them first.

## 2. Libraries (D-007)

| need | chosen | state |
|---|---|---|
| markdown to HTML | markdown-it-py with raw HTML off | built |
| HTML allowlist | nh3 | built |
| word diff (decision wording, prompts) | own, already in the views (`typoModel.diffWords`, `promptsModel`) | built |
| charts | none (D-297); the views draw their own bars | n/a |

No new package is needed.

## 3. Design

### 3.1 Endpoints
All under `/api/v1`, all GET. O owner, M manager, E editor, V viewer; "any" = any grant; "per project" = filtered by grant, and an item of a project without a grant is a 404.

| name | path | who | content |
|---|---|---|---|
| `topbar` | `topbar` | any | paused, runner state, Claude login and backup problems, "for you" count, snapshot age |
| `home` | `home` | any; parts per §3.6 | `HomeData` without the past items |
| `past` | `past?before=` | per project | a page of past items with their replies |
| `picture` | `pictures/{id}` | the item's readers | image bytes |
| `decisions` | `decisions?project=&q=&before=` | any; project entries per project | the list: id, title, project, state, date, waiting; with `q`, hits with the field and piece |
| `decision` | `decisions/{id}` | as above | the full entry, its links with titles, open changes |
| `projects` | `projects` | per project | the list and what each block shows |
| `project` | `projects/{project}` | per project | phases with subtasks, threads, lately, goals, report titles, suggestions, place |
| `doc` | `docs/{project}/{name}?before=` | per project | a report rendered, or a page of a log's entries |
| `priority` | `priority` | per project | the order as pieces, marks |
| `chats` | `chats` | per project; stopped part O | stopped chats, rules, running and finished sessions with the latest hand-off |
| `request` | `requests/{id}` | requester, readers of the target | state of a run-now request (7a/7b poll it) |
| `board` | `settings/board` | any | only the tiles the reader may open |
| `settings` | `settings` | O | every registry entry with its value; secrets masked |
| `hours` | `hours` | O | week, zone, the next 7 nights, usual hours, figures, past nights |
| `server` | `server` | O | health facts, copies, history range, move steps |
| `people` | `people` | O all; M their projects' members (D-192) | people, computers (O), projects |
| `history` | `history?before=&q=&actor=&project=` | O all; others their projects, never sign-in rows | worded changes |
| `prompts` | `prompts` | O all; M, E only per-project values (D-197) | texts, variables, projects' values |

Account keeps its built endpoints.

### 3.2 Parameters (built)
`Endpoint.params` is one model for path and query parameters (`extra="forbid"`), validated before the handler; codegen emits the typed client arguments. An endpoint without `params` refuses every query parameter.

One addition (S1): an endpoint that answers bytes (`picture`), because the dispatcher only returns JSON models today: the stored image `mime` as content type, `X-Content-Type-Options: nosniff`, `Cache-Control: private`, the same role checks.

### 3.3 The snapshot
Built: table `status_snapshot(section, account_id, computed_at, state, payload, error, builder, version)`, written by `actions.snapshot_put`, 64 KiB per section, job every minute. S2 adds sections and `dashboard/snapshot_models.py` (one pydantic model per section, checked when the web reads; a failing payload is that section's error, logged as a bug):

| section | from | used by |
|---|---|---|
| `eta` (per stage, plus assumptions) | `stage_eta.gather` | Home, Projects, Priority |
| `fill` (fill, fill-up, expected start) | `export_quickview.fill_block`, `fillup_block`, `next_run_block` | Home |
| `context` (tokens, threshold, break-even, prompt cache) | `export_quickview.context_block`; cache expiry and re-read cost (D-237) from `compact_timing` | Home |
| `split`, `review`, `limits` | `usage_split`, `export_quickview.next_review_block`, `limits_block` | Home, Hours |
| `usual` (hours the owner usually uses Claude, per weekday; empty until four weeks of samples) | `usage_samples` | Hours |
| `runtime` (alive and state per driven session) | `export_quickview.tmux_block`, `driven.py` | Chats, Projects |
| `host` (disk free and size per place, database size, app and Claude versions) | `hostcheck` | Server |

`status.json` of the temp dashboard is not rebuilt on top of this: the temp dashboard is retired after 8d (stage 51), so the earlier idea of moving every block into shared functions is dropped. A section calls the quickview's block function where one exists, so both pages show the same number.

### 3.4 Module layout (lets page steps run side by side)
S1 creates all of these as empty stubs and registers them, so a later step touches only its own files:

- `dashboard/pages/__init__.py`: `ENDPOINTS` = the page modules' tuples; `routes.py` appends it.
- `dashboard/pages/<page>.py`: that page's models, handlers and `ENDPOINTS`.
- `dashboard/web/src/data/<page>.ts`: adapter; `data/index.ts` and `app.ts` list every page once.
- `test_dashboard_page_<page>.py`, `web/src/data/<page>.test.ts`.
- `mypy.ini` lists every stub.

`read_views.py` holds only what two or more pages use (S3): project references (id, name, colour, highlighted, canWrite), phases with subtasks and ETA, order and lineup, message threads, "for you" count, problems.

Generated files (`dashboard/schema.json`, `web/src/api/types.gen.ts`) conflict between parallel branches: never merge them by hand, run `python -m dashboard.codegen` after each merge. `glossary.ts`, `styles.css` and `views/visibility.ts` are shared too; two steps must not edit them at once.

### 3.5 Order, lineup, current project
- **Order:** `store.execution_order` (high, medium, low by project rank; D-064) until 7a stores the one list of D-502. The pages get pieces (project, phase, task) in that order, so later only the server changes.
- **Current project:** the project of the run that is going (`driven_sessions`, `run_log`); otherwise the next pick.
- **Lineup:** the open phases after the current one, with cumulative ETA (D-213), at most 10.

### 3.6 Who sees what
| part | O | M | E | V |
|---|---|---|---|---|
| usage bars, "Holding until" (D-298) | yes | yes | yes | yes |
| owner tiles (split, forecast, context, cache, host, fill, review) | yes | no | no | no |
| questions, threads | all | own projects | own projects | read, no box (D-196) |
| notices of a project | all | own projects | own projects | own projects |
| notices about no project | yes | no | no | no |
| stopped chats and rules (D-299) | yes | no | no | no |
| running chats, documents, phases | all | own | own | own |
| decisions for all projects | yes | read | read | read |
| Hours, General, Server, colours of everyone (D-149, D-473) | yes | no tile | no tile | no tile |
| People | all | own projects | no | no |
| History | all | own projects | own projects | own projects, no undo |
| Prompts | all | values of own projects (D-197) | same | no |

### 3.7 Frontend
The real app routes as the preview does (`router.ts`). A page fetches when opened; the top bar and Home refetch every 60 s while visible; no client cache of truth. Loading and failed states are the views' own (`load: "loading" | "failed"`). The preview keeps its demo data; a test builds each adapter from a fixture of the API model, so a schema change breaks the build.

## 4. Pages

"Settled" = the owner's own decisions say what the page shows, or it is the reference. "May change" = the shape is the task-manager's (D-519) or was rebuilt after a complaint and not answered yet: build it later, and look for new decisions first.

### Settled

#### 4.1 Home (reference; `views/home.ts`, `types.ts` `HomeData`)
| shows | from today | missing |
|---|---|---|
| questions with options, pictures, blocking, in full | `tasks` (`kind='question'`, blocked and forwarded), `tasks.options`, `pictures` | the picture endpoint |
| proposals to confirm (O) | open questions with `decision_id` | none |
| replies for you, threads per project | `store.inbox_threads`, `needs_input`, `answer_parts`, suggested answers | a thread's project (only AFClaude's); `sorting` / `heldUntil` / `noted` mapped from `status`, `verdict`, `hold` |
| notices with their project (D-452) and replies | `store.list_notices`, `inbox_messages.notice_id` | none |
| Past: dismissed notices, answered questions, decided items, closed threads (D-365) | `list_notices(include_dismissed)`, `past_questions`, `past_owner_decisions`, `inbox_past_threads` | one merged, paged list; "solved" / "replaced by" from `main` |
| usage bars, Holding until | snapshot `usage`, `next_run` | none |
| owner tiles | snapshot `threshold`, S2's sections, `host_checks` | S2 |
| problems: login, backup (D-320, D-350) | `claude_auth.state`, `backup.problems()` | the red banner above the top bar |
| plan of the current project, phases' subtasks `{id, title, state}` (D-453), lineup | `store.list_tasks`, `export_quickview.build_stages` | §3.5; the grouping moves to `read_views` |
| Last run: per project what was done, what stopped it | `tasks.done_at` / `result_summary`, `agent_runs.summary`, `run_log`, `run_metrics` run ends | nothing computes it |

#### 4.2 Colours (`projectSettings.ts` `ColoursPage`, `palette.ts`)
Shows each project's shared colour and the default it was given, the meaning colours, the checks, "only for me" and the animation level (kept in the browser). Today there is nothing but project names. 6c delivers `color` and `defaults` through `projects`; the rest stays at its defaults. All saving is 7a/7b.

#### 4.3 Decisions (`views/decisions.ts`, `decisionModel.ts`)
| shows | from today | missing |
|---|---|---|
| projects with counts, "For all projects" (D-508) | `decisions.project_id` | the entries are unsorted (all install-wide) |
| title, words (never rewritten) | `title`, `words` | none |
| later quotes ("Added later", "Clarified", "Owner's addition") | extra lines in `body` | a parser, tested over every stored body |
| the rule; AFClaude's reading; applies to; source; state | `summary`, `interpretation`, `scope`, `source`, `status` / `state` | `source` and `updated_by` in plain words |
| what touches it, both ends, with the replaced part | `decision_links` (refines, requires, conflicts), `supersedes` text, D- numbers named in the text | parse `supersedes` into links with `part`; the view's `needs` = `requires`, `replaces` = supersedes |
| effective keywords, topics | `keywords` + `keywords_added` - `keywords_removed`, `decision_topics` | none |
| previous wording, last change | `audit_log` rows of `decision.edit` | none |
| who, when, confirmed | `author`, `date` (as written), `confirmed_at/by` | date to ISO; a person's name instead of "owner" |
| "To confirm": proposals and waiting changes | `state='proposed'`, questions with `decision_id` | none |
| search over all fields | done in the browser in the preview | the data (about 300 KB) exceeds the response cap: search moves to the server (`q=`, FTS or LIKE, with the hit's field and piece) and an entry loads when opened |

View changes: ids become strings (`D-`, `M-` entries) instead of numbers; `search` / `hits` take the server's hits. New, talk, fix typos, confirm: 7a.

#### 4.4 Projects and a project's page (`projects.ts`, `projectPage.ts`, `projectTypes.ts`)
| shows | from today | missing |
|---|---|---|
| blocks: name, colour, x/y, state (working, for you, turn, idle, paused), step marks, what runs and for how long | `projects`, `project_pauses`, `tasks`, snapshot `runtime`, `eta` | the colour column; the state rule (run going, then open question, then next in lineup, then idle) |
| repeating section (D-506) | nothing | no storage: absent |
| messages at the top, newest first (D-461) | as Home | per-project threads |
| phases with status colours, count, what comes next (D-546), subtasks | as Home | none |
| Lately | done `tasks` | none |
| Goals | a project's `docs` "goals", `export_quickview.parse_goals` | move the parser to `read_views`; no goals document = empty |
| Reports: all the project's documents (D-084) | `docs` / `doc_entries` (progress, alerts, exceptions, `review:*`) | repository Markdown mirrored into `docs` (kind `file`; 512 KiB per file, 400 per project, over the cap = alert) |
| Decisions count, opens there (D-555) | `decisions` | none |
| Suggestions while proposals wait | `agent_proposals` with status `proposed` | its `summary` is the sentence |
| where chats run, who would newly reach the server (D-455) | grants | "server" until #131; AFClaude's own project has no choice |
| built in, about | AFClaude's project, `projects.description` | a flag in the response |

#### 4.5 Priority (`priority.ts`, `priorityModel.ts`)
| shows | from today | missing |
|---|---|---|
| one list of pieces (project, phase, task), no repeating ones | `store.execution_order`, `tasks` | the stored list (7a) |
| highlighted on top | nothing | marks (7a) |
| banner "order changed, waits for the task-manager" (D-535) | nothing | `confirmed` = the current order until 7a |

#### 4.6 Chats (`chats.ts`, `chatsModel.ts`; D-547, D-565)
| shows | from today | missing |
|---|---|---|
| stopped: title or first words, folder, stopped and reset times, remote, answer (O) | `stalled_sessions`, `effective_decision`, `sessions` | `sessions.first_prompt` (200 characters, written by `stalled.scan`); the remote-control flag from the dispatcher's state |
| rules | `store.list_rules` | none |
| running and finished: plain name, Claude name, kind, project colour, state, times | `driven_sessions`, `names.py`, snapshot `runtime` | the states `saving` / `waiting` from that section |
| link into Claude | `driven_sessions.rc_url` (`status_snapshot.py`, from the session registry; S8b) | none; without a link "Find it in Claude by this name" |
| latest hand-off: summary, done, doing, next | `store.latest_handoff` | none |

### May still change

#### 4.7 Settings board (`settingsBoard.ts`)
Eight tiles, each with a small picture of its page, from the same read functions as the pages; the server sends only the tiles the reader may open (§3.6).

#### 4.8 General (`general.ts`, `generalModel.ts`)
| shows | from today | missing |
|---|---|---|
| every setting with value, default, bounds, choices, section | `actions.settings()` | the endpoint; secrets masked |
| "Changed by you" | setting rows | telling the owner's changes from what set-up wrote |
| hidden while without effect (D-538) | `views/visibility.ts` | none |

`shell.ts` lets a manager open General; D-149 allows owners (and co-owners) only: change it to owner.

#### 4.9 Hours (`hours.ts`, `hoursModel.ts`)
| shows | from today | missing |
|---|---|---|
| the week: start and session count per day, or off (D-539) | `window_days`, `window_tz` | none |
| the next 7 nights with clock changes; the weekly-reset marker (design §3 F4) | `schedule.windows`, the reset from `usage` | the endpoint sends both; the view shows neither yet |
| usual hours hatched, the sentence's warning | nothing | snapshot `usual` |
| Kept for you, last hours; the figures behind them | `reserve_threshold`, `last_mile_hours`, snapshot `threshold`, `limits` | words for "a full session has cost ..." from the numbers; "insufficient data" passed through |
| a past night: what it did or why it did not start | `run_log` decisions, done tasks | one sentence per night |

#### 4.10 Server (`server.ts`, `serverModel.ts`)
| shows | from today | missing |
|---|---|---|
| verdict and checks with fixes | `host_checks`, `runner_jobs`, the heartbeat | the check `e2e` of `hostcheck.py` is not in the view's `CheckName` |
| copies, "go back" bar with gaps | `backups`, `backup_problems`, the WAL archive state | the oldest restorable moment and the gaps |
| free space, database size, last copy, version, folders | settings, `backups` | snapshot `host` |
| Move | steps done on the server | progress can't show while the move lock stops the web service: 6c shows the steps only |

#### 4.11 People (`people.ts`, `peopleModel.ts`)
People and their grants (with the group a grant comes from), owners, computers (machine users, last seen), projects with colour and place, the public address: from `list_users`, `list_grants`, `machine_tokens`. Missing: invites (none stored), pictures of people (none). Managers get only their projects' members. The computers may move to Server (open in task #143).

#### 4.12 Prompts (`prompts.ts`, `promptsModel.ts`)
| shows | from today | missing |
|---|---|---|
| moments, each text with a plain name and one line | `prompts.PROMPTS` | per prompt `name`, `moment`, `what` (a test requires all three) |
| default, override, "default changed", who gets it | `prompts/*.md`, `prompt_overrides.base_outdated`, `used_by`, `BUNDLES` | none |
| placeholders: system sample, project values | `prompt_vars`, the variables' docs | a sample per system variable |

The route is owner-only although managers and editors set project values (D-197): S14 opens it for them with values only, no overrides.

#### 4.13 History (`history.ts`, `historyModel.ts`)
| shows | from today | missing |
|---|---|---|
| days; who (person, chat, AFClaude), project colour, one sentence, old and new value | `audit_log` (about 21,000 rows) | a sentence per action (every registered action is either worded or listed as hidden, tested); the project from the target; secrets never sent |
| Undo, why not, "changed since" | nothing | 7b: `can: false`, "Undoing comes later" |
| search, older | nothing | server-side `q`, paging |

#### 4.14 Account
Live. Only its board tile is new (from the account overview and passkeys), in S9.

## 5. Steps

Sizes are worker turns. Every step: its page test, the TS tests, `test_dashboard`, `test_typing`, `check_public`; the task-manager redeploys the preview (D-211). "Live" = changes modules the running system imports, so a worktree and its own review (D-411).

A step that adds a route runs `test_dashboard_sessions`, `test_dashboard_stepup` and `test_dashboard_read_views` too.

| step | content | files | size | runs beside |
|---|---|---|---|---|
| S0 | merge `main` into the preview branch | conflicts only | 20 | alone |
| S1 | frame: page and adapter stubs, app wiring, the bytes endpoint and pictures, `projects.color` (additive) | `routes.py`, `dashboard/pages/*`, `web/src/app.ts`, `web/src/data/*`, `store.py`, `mypy.ini` | 70 | alone; live |
| S2 | snapshot sections and their models; `sessions.first_prompt` | `status_snapshot.py`, `dashboard/snapshot_models.py`, `stalled.py`, `store.py` | 70 | S3; live |
| S3 | `read_views.py` (project references, phases, order and lineup, threads, problems), import-boundary test, `topbar` | `read_views.py`, `pages/topbar.py`, `data/topbar.ts`, `shell.ts` | 70 | S2 |
| S4 | Home: questions, proposals, threads, notices, past, login and backup banner | `pages/home.py`, `data/home.ts` | 80 | S6, S7 |
| S5 | Home: usage, Holding until, owner tiles, plan, lineup, Last run (after S2 and S4) | same | 60 | S6, S7 |
| S6 | Decisions: parsers, list, entry, server search; the view's string ids (built 1.1.) | `pages/decisions.py`, `data/decisions.ts`, `decisionModel.ts`, `decisions.ts`, `preview/recordsDemo.ts`, `recordSamples.ts` | 80 | S4, S5, S7 |
| S7 | Projects list and page: blocks, phases, lately, goals, suggestions; colours for the Colours page | `pages/projects.py`, `data/projects.ts` | 70 | S4 to S6 |
| S7b | documents: the `doc` endpoint and the repository Markdown mirror | `pages/docs.py`, `project_docs.py` | 60 | S8; live |
| S8 | Priority, Chats, `requests/{id}` | `pages/priority.py`, `pages/chats.py`, their adapters | 70 | S7b |
| S8b | the Claude link of a session: spike (does a remote-control session give its id to the SessionStart hook?), then the writer | `docs/rc_server_mode.md`, `identity_hook.py`, `actions.py` | 60 | page steps; live |
| S9 | Settings board and General; owner-only route | `pages/settings.py`, `data/settings.ts`, `shell.ts` | 60 | S10 to S13 |
| S10 | Hours, with the seven nights and the reset marker | `pages/hours.py`, `data/hours.ts`, `hours.ts` | 70 | S9, S11 to S14 |
| S11 | Server | `pages/server.py`, `data/server.ts` | 70 | S9, S10, S12 to S14 |
| S12 | People | `pages/people.py`, `data/people.ts` | 50 | S9 to S11, S13, S14 |
| S13 | History | `pages/history.py`, `data/history.ts` | 70 | S9 to S12, S14 |
| S14 | Prompts: names and moments in the registry, values for M and E | `pages/prompts.py`, `data/prompts.ts`, `prompts.py`, `shell.ts` | 60 | S10 to S13; live |
| S15 | role matrix over all pages, a browser run of every page at 390 px against a fixture DB (no CSP violation), README file table, design §3 / §8 / §13 | tests, docs | 60 | alone, last |

`shell.ts` is touched by S3, S9 and S14: not at the same time. `store.py` by S1 and S2: S2 starts after S1. No dashboard deploy before 8b; only the live steps reach the running system.

State: each project's own context, clearing point and cost after a clear built (branch `6c-ownpoint`, 2.1.2027): snapshot section `contexts`, three small tiles on the project's page for owners; the colour limits come from the server. S8b built (branch `6c-claudelink`, 2.1.2027): no hook; the status snapshot job stores the link from the session registry (`docs/rc_server_mode.md` 4.4). S14 built (branch `6c-prompts`, 1.1.2027): `prompts`, reading only; managers and editors get the texts with project values and their own projects' values. S5 built (branch `6c-home2`, 1.1.2027): `home` also carries usage, "Holding until", the owner tiles (null for others), the current project's phases, the lineup and the last run (`pages/home_status.py`); the last run is the `fill` section's run with the stages done and blocked in its time (not `agent_runs`). S7 built (branch `6c-projects`, 1.1.2027): `projects`, `projects/{project}` and its `lately` and `threads`; documents listed by title only (S7b). S4 built (branch `6c-home`, 1.1.2027): `home`, `home/questions`, `home/notices` and `past`, conversations from `project_threads`; snapshot sections `login` and `holds`. Putting a notice away for oneself (D-635) and the postbox's server side (D-634) are built (branch `6c-postboxb`, 1.1.2027: `pages/postbox.py`, tables `notice_put_away` and `postbox_put_away`); these two presses are the new dashboard's first writes. Still without storage: files on messages (D-579). S8 built (branch `6c-prio`, 1.1.2027): `priority`, `chats` with `chats/finished`, and `requests/{id}`, reading only; no storage for marks, the one list or repeating projects. S10 built (branch `6c-hours`, 1.1.2027): `hours` (owners only) with the week in the page's rows, the next seven nights and the weekly reset (sent, not drawn: D-630), Automatic's figures and each day's last night; reading only. The store holds one start per weekday: a window the rows can't show is named above the page (needed for D-582: a row and its carried-over neighbour both set).

S9 built (branch `6c-settings`, 1.1.2027): `settings` (owners only, route too) and the Config page; the board has no endpoint of its own, each tile reads what its page reads (projects, history, account, and for owners `settings`), so the tiles of Hours, Server, People and Prompts stay their names until those pages are built. S12 built (branch `6c-people`, 1.1.2027): `people` (owners everyone, a manager their own projects' people and rights), paged, and the People tile; reading only. Computers are left out (Server page, D-574; `server` lists them). Backend needs: invites and pictures of people (nothing stores them). S11 built (branch `6c-server`, 1.1.2027): `server` (owners only) and the Server tile; stored check results, copies, disk and versions, the moments to go back to as a new snapshot section `history` (rollback.ranges); what is old or unknown stands against All fine; computers listed on this page. Not built: a name of the server, the data folder inside a container, a move's progress (D-379).

S13 built (branch `6c-history`, 1.1.2027): `history` words each change (`pages/history_words.py`: every audit action is worded or hidden, old and new value by an allow-list, links, addresses and keys cut out), searches on the server (at most 20,000 rows looked at per request, `stopped` says so) and the History page reads it; reading only, `can: false` until 7b. Old and new values of free text (descriptions, answers, decision wording, prompts) are not shown. Backend needs: a stored highlight for projects (7a), undo and "changed since" (7b).

Tests per page, beside the contract test: each role of §3.6 including "viewer on A, manager on B"; a response without the fields the role may not see; empty data; a failed snapshot section; paging where there is any.

### Who did it (the postbox, D-634)
- A decision has no "created by user": `decisions.author` says owner or task-manager, `updated_by` is the last actor. The trace is the audit log: one row per change (never pruned) with `actor`, and before / after.
- `user:<id>` is a signed-in person. `owner` (the temporary dashboard), `cli`, `task-manager:`, `agent:`, `mcp:` and `machine:` name no person.
- Claude recording for a user: the row's `evidence` is the owner message it rests on. `inbox:N` leads to `inbox_messages.created_by`, a user if the new dashboard wrote it; `chat:<session>:<uuid>` (a transcript) leads to nobody.
- Answered questions: `question.answer`, `question.decide`, `task.answer` with the same actor rule. One `question.decide` is one entry (its decision rows are left out).
- No person behind a row: no entry, since it may have been the reader's own (D-634: "other users"). So today, before the new dashboard writes (7a), the postbox stays nearly empty.
- Gaps: a chat or terminal statement can't be tied to a user; deleted and expired decisions have no entry (nothing to lead to).
- First sign-in (D-637): the first `auth.session_login` in the audit log, or an earlier session row; every way of signing in goes through that action.

## 6. Questions for the owner

Already asked and waiting (task #143): tall hints, the order inside a conversation, computers on the Server page, one ordered list instead of high / medium / low, changes in a decision chat counting at once.

New; both can wait until their step:
1. **Decisions per project.** All 491 decisions are stored as "for all projects", so the new page would show one long list there. Should the task-manager sort them into their projects (only the clear cases, the rest stays "for all")? Suggestion: yes, before S6 is shown.
2. **Repeating projects.** The pages show them, but nothing on the server can run one yet. Should this be a stage of its own after 7b? Suggestion: yes; until then the section is not shown.

## 7. For later stages

Not planned here (D-307).

- **7a / 7b (writing):** every button on the pages; the stored priority list, splits and highlighting; project colours, meaning colours and per-user colours; a message box per project (messages need a project); files both ways (D-451, D-560, D-579): sent from the dashboard, and any type sent by the task-manager (`inbox reply`, `question ask`, `notice post`, MCP; today only png, jpeg and webp pictures of 2 MB are stored), shown with a preview wherever possible; a stored file is never served as something the browser runs on the dashboard's own origin (HTML, SVG, scripts: as text or download only); confirm and change-by-chat for decisions, typo runs; invites and reset links; undo in History with an answer for conflicts; checks, copies, move progress. `phase7_plan.md` predates the redesign and needs this same comparison first. To settle there too: who may reorder the one list (the preview lets managers, `phase7_plan.md` says owners), and who confirms a project decision's proposal (D-192: editors and managers; D-322: the owner, for changes of the owner's own).
- **#131 (isolation):** the settings `chat_places` and `chat_place_default`; a place per project, written only by owners after a fresh sign-in check; grant or invite with "move the project too" as one atomic write; AFClaude's own project fixed to the server; a non-owner's new project never gives them server access (on an install that offers only the server, only owners create projects); the warning with names (D-455), after which a manager too may add people who write, not only owners (D-571); the server as this install's default (D-456).
- **Own stage:** repeating projects (flow, schedule, run on press; D-485 to D-487).

S7b built (branch `6c-docs`, 1.1.2027): `projects/{project}/docs/{name}` (`d<id>` a doc, `f<id>` a file) and the mirror in the scheduled docs import. Differs from the lines above: the files are in a table of their own, `project_files` (a `docs` kind would need a non-additive change, docs are never deleted and keep every version); a document is sent as elements (`DocNode`), not as `SanitizedHtml` text, since the page may hold no HTML sink (CSP Trusted Types). Not built: the mirror reading through the host kit (the runner's container reads the repo mount; other projects' folders count as unreadable there).
