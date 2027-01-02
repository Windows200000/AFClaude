# Phase 7: writes from the dashboard (implementation plan)

Plan for design §13 steps 7a (work writes) and 7b (control writes). 7a was written anew on 2.1.2027 against the dashboard as built (6c); the parts for 7b (§2.2, §3.2, §3.5 to §3.9, the Y steps) are of 23. to 26.12. and get the same comparison before 7b starts. Plan only; each step in §5 is one worker branch.

Binding for 7a, read in full before a step that rests on one (`tasks.py decision show`): D-154 (one write path with audit), D-172 (owners), D-184 / D-190 / D-334 / D-335 (manager and editor), D-186 / D-192 / D-196 (editors' messages wait, editors decide, viewers read), D-104 / D-322 (changing what was decided needs a yes), D-235 (fail fast), D-241 / D-244 / D-246 / D-248 / D-250 / D-252 (sorting and the states of a message), D-304 / D-324 / D-377 / D-387 / D-409 / D-440 (threads), D-444 (one box per project), D-545 / D-578 (decisions by chat), D-635 / D-636 (notices), D-562 / D-617 / D-630 (the look stays), D-679 (review fixes stay). In the 7b parts only the numbers of decisions tidied away since were replaced.

## 0. Already decided

- **One way for every write:** one endpoint in the endpoint table, one action in `actions.py`, one transaction, one error shape (§3.1). Where a write needs two effects it is one new action, never two `perform()` calls in a handler.
- **The pages are finished (D-630).** 7a fills in what a press does. A view changes only where it can't pass on what the server needs (named per step), never in its look.
- **A page reads again after a write**, as `Loader.reload` does today; a write answers with the id it touched, not with the page's new state.
- **The dashboard executes nothing.** What the runner has to do is a stored row plus a wake (§5.1 of the design); a lost wake is caught by the runner's next minute.
- **One box per project** (D-444: "Merge"): the sorting decides between now and the next run. No instructions, no task list: see "Cut" below.
- **The server decides who may.** A hidden button is only the mirror of `permissions.py`.
- **Stalled sessions are owner-only and belong to no project** (D-299); **prompt overrides are system-wide**, a project only fills variables (D-193, D-197); **no direct edits of documents** from the dashboard (D-182); **restore stays in the setup** (design §11.3).
- **High-impact writes are design §9.5's**, nothing more. In 7a that is one press: saying yes to a changed decision. What can be undone with one press (a tidy-up, a typo fix, a change asked for in a decision's chat) needs no fresh sign-in. *Own choice; the security review (8a) checks it.*

**Cut from the old plan for 7a.** No page offers them, and most contradict a later decision: the instruction box and `task.instruct` (D-444); adding, editing, cancelling and reopening tasks (D-453: no task list); high / medium / low for stages and projects (D-575); adding, editing, expiring, deleting and linking decisions by hand (D-545); a project's path and task-manager session (only the CLI sets them). Also cut: the "apply mine onto it" card for conflicts (the server's sentence, a fresh read and the typed text are enough), `wake=True` on actions, a table for the write limit, and the preview step X6 (the preview runs on its own model of every press already).

## 0a. Decisions that bind the server (D-665)

Every decision of the list of 26.12. with the step that fulfils it; a phase isn't done while one of its lines is open. "List", "Repeating" and "Isolation" are the stages of their own in §4.

**Built since (6c), only to be kept; X11 checks them per role:** D-620, D-634 to D-637, D-436, D-452 (who sees what), D-446 and D-148's question at the first sign-in, D-237, D-603 (with the former D-606), D-608, D-618, D-652, D-137 (usage and context), D-569, D-508 (decisions), D-574's list, D-150, D-071 (sign-in), D-440's server side.

| step | decisions |
|---|---|
| X1, X2 | D-444, D-230 (any project), D-440 (the click) |
| X3 | D-545 (with the former D-513), D-578 |
| X4 | D-484 (a project without work), D-496 (the colour at creation) |
| X5, X9, X10 | D-509 (with the former D-599); also D-706 to D-711, D-725 to D-728, which came later |
| X6, X7 | D-451, D-560, D-579 |
| X8 | D-457, D-472, D-473, D-496, D-557, D-526, D-624 |
| List | D-575, D-502, D-503, D-504, D-505, D-594, D-490, D-491, D-535 (D-488 is gone; D-575 covers it) |
| Repeating | D-485, D-486, D-487, D-644 |
| Isolation (#131) | D-448, D-449, D-455, D-456, D-571 |
| 7b, Y4 | D-582, D-583, D-148 (changing the zone) |
| 7b, Y5 | D-111 |
| 7b, Y6 | D-075, D-479, D-541 (no such setting; check the gate's floor) |
| 7b, Y7 | D-622 (the sign-in page over the endpoints built in 6b), D-439, D-574's one-time code |
| 7b, Y8 | D-174, D-164 (running the checks again) |
| X11 and Y9 | D-622's "just sees and empty dashboard and cant create anything", as a test |
| after the go-live (8d) | D-065, D-167, D-268 |
| no step of this phase | D-145, D-168 (8a), D-157 (8b to 8d), D-430 (the usage review); D-562, D-617, D-630, D-665 are rules for every step |

## 1. Today

**What exists for writes:** the dispatcher checks origin, CSRF token, role, project, fresh sign-in, body and `Idempotency-Key` (`routes._dispatch`); `actions.perform` keeps a key per actor already (another actor's key is a conflict). Writes built outside sign-in and account: `postbox_put_away`, `notice_put_away`, `server_renew`, each with a helper of its own. Every other press ends in `UNBUILT` ("This isn't built yet. Nothing was changed.").

**What the pages offer and can't do** (who: O owner, M the project's manager, E its editor or higher):

| press | page | action | in `actions.py` | who | step |
|---|---|---|---|---|---|
| answer a question, pick an option | Home | `question.answer` | yes | E (D-196) | X2 |
| confirm or keep a changed decision | Home | `question.decide` | yes, but its rule lets editors: X1 | O (D-322), question 3 | X2 |
| write to a project, follow up, pick a suggested answer | Home, project | `inbox.post` | yes, treats every sender as the owner | E | X1, X2 |
| reply to a notice | Home | `inbox.post` with `notice` | yes | E; no project: O | X2 |
| put a conversation away, try a failed one again | Home, project | `inbox.dismiss`, `inbox.retry` | yes | E | X2 |
| say a new decision, ask for a change, undo it | Decisions | `inbox.post` with a decision; **new** `decision.undo` | partly | E; what others decided: question 3 | X3 |
| rename, describe | project | `project.edit` | yes; no word to the task-manager yet | M (D-334) | X4 |
| take or refuse a suggestion | project | `proposal.review` | yes | E (D-190); the page shows it to managers only | X4 |
| new project | Projects | `project.add` | yes; no colour, no folder, nothing to start with | O, question 2 | X4 |
| tidy-up: yes, no, undo | Decisions | `decision.compact_approve / _reject / _undo` | yes, owner only | O; in a project others too: question 3 | X5 |
| tidy-up: start, the offer; yes to a global decision | Decisions | **new** | no | E in a project; global: O (D-708) | X9, X10 |
| typos: look, take, write, dismiss, undo | Decisions | **new** | no | look: E; the rest as changing the decision | X9, X10 |
| attach files | every message field | **new** | no | who may write there | X6, X7 |
| colours for everyone; own colours | Personalisation | **new** | only the column `projects.color` | O (D-473); everyone | X8 |
| order, highlight | Priority | **new** | no | question 1 | List |
| steps, nights, Run of a repeating project | project | **new** | no | M | Repeating |
| where a project's chats run | project, People | **new** | no | O | Isolation |
| pause, run now, rules and stopped chats, hours, config, prompts, people, sign-in, one-time code, checks, copies, going back, undo in History | top bar, Chats, Settings | §2.2 | mostly | §2.2 | 7b |

## 2. The writes

Roles: **O** owners, **M** the project's managers, **E** its editors (E+ = editors, managers, owners). Paths are under `/api/v1`.

### 2.1 Step 7a: work writes

All are `POST`, as every write built so far, carry an `Idempotency-Key`, and answer `{id}`.

| endpoint | action | role | notes |
|---|---|---|---|
| `questions/{id}/answer` {text \| option} | `question.answer` | E+ | `option` is the index; the same answer twice is no error |
| `questions/{id}/decide` {accept, version} | `question.decide` | E+ of the decision's project; all projects: O (D-735) | fresh sign-in for a yes; `version` of the entry shown, which the page's read has to carry |
| `projects/{project}/messages` {text, files} | `inbox.post` | E+ | |
| `messages/{id}/replies` {text, files} or {text, option: true, seen} | `inbox.post` with `parent` | E+ | `seen`: the replies the card showed |
| `messages/{id}/dismiss` {seen}, `messages/{id}/retry` | `inbox.dismiss`, `inbox.retry` | E+ | `seen` as above: with a newer reply nothing is put away |
| `notices/{id}/replies` {text, files} | `inbox.post` with `notice` | E+; no project: O | |
| `decisions/messages` {project \| null, text}, `decisions/{id}/messages` {text} | `inbox.post` with `decision` | E+ in a project, O for all projects | |
| `decisions/{id}/undo` {version} | **new** `decision.undo` | as above | only the last change made through its chat |
| `projects` {name, about, color} | `project.add` | by the new setting: owners, or managers too (D-732) | default owners; a manager who creates one is its manager |
| `projects/{project}/edit` {name \| about, version} | `project.edit` | M+ | |
| `suggestions/{id}/review` {take} | `proposal.review` | E+ | a decision's: as `decide` |
| `projects/{project}/tidy/{n}` {approve \| reject \| undo} | `decision.compact_*` | E+ of that project; all projects: O (D-735) | |
| `decisions/runs` {kind: tidy \| typos, project \| null}, `decisions/offer` {project, start} | `request.add`, **new kinds**; **new** `decision.offer_answer` | E+ in a project, O for all projects | |
| `decisions/{id}/typos/{at}` {take \| write \| dismiss \| undo, word?}, `decisions/{id}/global` {accept} | **new** `decision.typo`, `decision.global` | as changing the decision; global: O | |
| `files` (the bytes), `GET files/{id}` | **new** `file.add` | E+ in some project | §3.4a |
| `colors` {projects, meanings, checks, version}, `me/preferences` {key, value} | **new** `colors.share`, `user.set_preference` | O; oneself | |

### 2.2 Step 7b: control writes

| write | endpoint | action | role | step-up | idempotency / conflict | live feedback | needs |
|---|---|---|---|---|---|---|---|
| stall decision (continue / ignore) | `PUT stalls/{session}/decision` {decision, stall_ref, note} | `session.decide` (built) | O (D-299) | no | `stall_ref`: 409 if it stalled again; version | F2 | — |
| clear a stall decision | `DELETE stalls/{session}/decision` | `session.clear` | O (D-299) | no | no-op if none | F2 | — |
| standing rule add / remove | `POST rules`, `DELETE rules/{id}` | `rule.add`, `rule.remove` (built) | O (D-299: a rule's cwd is not a project scope) | an "always continue" rule: yes | same scope + match replaces; version | F2 | 6b P7 |
| run now | `POST requests` {kind, target} | `request.add` | `work_on_now`: O + M (D-153/D-190); `continue_now`: O only (D-299: a stalled session has no project, so no manager can hold this); `review_now`: O | yes | one open per (kind, target): returns it | request card polls `requests/{id}`: open → started (tmux name, RC link) / refused (reason) / failed (reason, pause shown, D-282); the confirm dialog shows session % and week headroom (§5.4) | 3b S5, 6b P7 |
| pause / resume all | `PUT automation` {paused, reason} | `automation.set` | O | resume yes, pause no | idempotent | top bar dot and toggle | — |
| pause / resume a project | `PUT projects/{id}/automation` | `automation.set_project` | M+ (§3.6) | resume yes | idempotent | F3, top bar | — |
| window (F4) | `PUT settings/window` {day, start, n, mode, group?} | `window.set` (built) | O | yes | version of `window_days` | the 7-night preview re-read; runner woken | 6b P7 |
| window preview (no write) | `POST settings/window/preview` | none (`schedule.py` over the candidate value) | O | no | — | the 7 nights incl. DST and the weekly reset | — |
| prompt override set / reset | `PUT prompts/{name}`, `DELETE prompts/{name}` | `prompt.set`, `prompt.reset` (built; 4a P4 test-renders every bundle) | O (D-193) | yes | version; `base_outdated` shown as a three-way view | F8 | 4a P4, 6b P7 |
| prompt validate (no write) | `POST prompts/{name}/validate` | none (`check_prompt` + bundle render) | O | no | — | errors inline | 4a P4 |
| prompt variable set / reset | `PUT projects/{id}/prompt-vars/{name}`, `DELETE …` | `prompt_var.set`, `prompt_var.reset` (built) | E+ (D-197) | no | version | F8 rendered per project | 4a P3 |
| setting set / reset | `PUT settings/{key}`, `DELETE settings/{key}` | `setting.set`, `setting.reset` (built) | O | `auth_*`, host and backup keys (§9.5) | version | F10 | — |
| reset a section / all | `POST settings/reset` {section \| all, versions} | **new** `setting.reset_many` | O | if the set holds a step-up key | `versions` = what the warning showed; any change since → 409 | warning from `POST settings/reset/preview` (no write); then a one-tap undo | — |
| undo | `POST audit/{id}/undo` | **new** `audit.undo` (§3.7) | the original action's role | the original's | the current state must equal the row's `after`, else 409 | F12, the undo toast | — |
| own display settings (time zone, theme, verbose tooltips D-464) | `PUT me/settings/{key}` | the per-user setting action of 6a W7 / 6b P8, extended | self | no | version | the app | 6a W7 |
| grant / revoke access | `POST grants`, `DELETE grants/{id}` | `grant.set`, `grant.remove` (5a A1) | O; M: editor/viewer on their project (D-192) | yes | unique; last-owner guard → 409 (D-172) | F10 | 5a A1, 6b P7 |
| invite a person | `POST users` {label} | **new** `user.invite` (§3.8) | O | yes | key | the one-time enrolment code shown once | 6a W7, 6b P8 |
| rename / revoke a user or machine; reset someone's login | `PATCH users/{id}`, `POST users/{id}/revoke`, `POST users/{id}/auth-reset` | `user.rename`, `user.revoke` (5a A1), `auth.reset_user` (6b P8) | O | rename no; revoke, reset yes | version; last-owner guard | F10 | 5a A1, 6b P8 |
| machine registration code (new or re-issue) | `POST machines/codes` {machine?} | `machine.code` (5a A1) | O | yes | key | the code shown once, held in component memory only | 5a A1 |
| backup now / export now | `POST requests` {kind: backup_now \| export_now} | `request.add`, **new kinds** | O | export yes, backup no | one open per kind | request card; the finished row links its download | 5c B3, 5d export |
| download a backup or export | `POST backups/{id}/download-ticket`, then `GET backups/{id}/download` | **new** `backup.download` (audited, alerted) | O | yes | single-use ticket in the session row, 60 s, never in the URL | the browser's download | 5c B3 |
| rollback to a moment | `POST requests` {kind: rollback, at} | `request.add`, **new kind** | O | yes + the time typed again | one open | request card; the result after the restart from `meta.restored_from` (§3.9) | 5c B5 |
| run host checks | `POST requests` {kind: host_check, name?} | `request.add`, **new kind** | O | no | one open | request card; F13 re-read | 5b K6 |

## 3. Design details

### 3.1 The write plumbing (X0)
- **One helper for every handler** (`dashboard/writes.py`): `perform(call, action, params, wake=False)` runs the action in a thread as `user:<id>` with the request's key, and turns the action's errors into the one error shape: `store.NotFound` → 404; `Conflict`, `InvalidTransition` → 409 with the action's sentence; `Forbidden` → 403 (built); any other `ValueError` of the action → 422 with its sentence; a database error → 503 (built). Only inside this helper: a `ValueError` anywhere else stays a 500. `Forbidden` and `InvalidTransition` are `ValueError`s too, so the narrow ones are caught first. `postbox`, `notice_put_away` and `server_renew` move onto it and lose their own helpers.
- **Sentences a person can read.** Many actions word their errors for the CLI ("use `tasks.py …`", "close question #12"). Every sentence a page can trigger is either plain or replaced in the endpoint; the error test fails on a command, a path, SQL or a traceback.
- **Wake:** `wake=True` calls `runner.wake()` after the commit, as the temporary dashboard's API does; the web service sees the socket in the data folder.
- **The key belongs to one press.** `RequestCore` keys a retry by its path alone. A message that got through while its answer was lost, followed by a different text to the same project, would reuse the key and be refused. The retry key becomes path plus body.
- **Write limit:** 120 a minute per person, counted in the web process's memory (one process, no table), 429 `rate_limited`. The design's 30 would stop someone who swipes a full postbox. Messages keep their own hourly cap, because each costs a Haiku call (X1: per person).
- **Lengths** come from one place: the pydantic `max_length` equals the action's limit. The message limit is `store.INBOX_TEXT_MAX` (4,000 characters), not `DASHBOARD_LIMITS["answer"]` (8,192): the answer to a question becomes a message too.
- **Web** (`data/write.ts`): one function that sends, asks for the fresh sign-in where the server wants it (today inside `askRenew`), reloads the page on success, and on failure brings the block back (as `dismissNotice` does) and says why, with what was typed, where the "not built" line stands today. Nothing typed is ever lost (D-235).
- **Right per project:** managers' buttons go by the reader's highest role today (`mayManage`), so a manager of one project sees them in another where they only edit. `read_views.ProjectRef` gets `can_manage` next to `can_write`.

**As built; how a page adds a write.**
- Server: a `POST` row in the page's `ENDPOINTS` with `role`, `project` and `idempotent=True`; the request model takes `max_length` from `writes.LENGTHS[field]` (every str field has one).
- The handler checks what is there (404), then `await writes.perform(call, action, params, wake=..., says={409: "..."})` and answers `{id}`; `says` replaces by status (404, 409, 422) a sentence worded for the terminal.
- Wake and audit come with it; a test walks the table (`test_dashboard_writes.py`). The three older writes have no retry key: a press repeated after a lost answer changes nothing there.
- Web (`data/write.ts`): `write({send, otherwise, onSignedOut: ctx.onSignedOut, confirm: ctx.confirm, typed: {user, text}, done, failed})`; `failed(line)` brings the block back and shows `line` (what was typed is in it).
- A screen with typed presses starts its line with `takeKept(ctx.user.id)`: what was typed when the sign-in had ended.

### 3.2 High-impact writes (Y0)
`Endpoint.step_up` (6b P7) set per §2's column; `Endpoint.confirm` carries the consequence text the client shows (D-230: noun-style title, the explanation in the dialog body, e.g. "starts the task-manager now, outside the window and the budget"). `Spec.high_impact` in `actions.py` makes `_perform` append an alert entry (actor, action, target; never the payload text) to the alerts doc of the target's project, or AFClaude's for install-wide writes, in the same transaction. The route-table test asserts that every endpoint whose action is on the §9.5 list has `step_up=True` and a confirm text.

### 3.3 Who wrote a message (X1)
Until now every message came from the owner, and the code says so. With people signed in this must be right before any page sends one:
- **Evidence.** `owner_words.inbox_messages` takes only `created_by = 'owner'`. Words of a signed-in owner would not count, so the task-manager could record nothing they say. They count as the owner's. An editor's or manager's typed words count for decisions of a project they can write in: recording a new one and changing or replacing any there, the owner's included, without an owner's extra yes (D-735: "Managers and editors too, in their project"). Never for one that holds for all projects or of another project. The entry names who said it. A viewer's words, or those of someone whose role is gone, cover nothing. A click on an option stays what it is: never the person's own words (D-285).
- **What the task-manager reads.** `prompts/inbox_now.md`, `inbox_notes.md`, `inbox_held.md` and the delivery lines in `inbox.py` / `inbox_worker.py` say "The owner wrote this". They name the person and, when it isn't an owner, what their word covers.
- **When it goes in** (D-186: "with editors waiting and project manager snot waiting"): owners and managers as built, sorted by Haiku (D-241); an editor's message is noted at once without the sorting, and goes straight in only while the task-manager is working anyway (D-252). The role is looked up when the message is sorted, not stored. An editor's answer to a question follows the same rule.
- **Confirming.** `question.decide` on a decision and `decision.confirm` take whoever may write in that decision's project; for all projects only an owner. A task-manager's own idea that changes a person's decision still waits for a person's yes (D-322), and a conflict is still put to a person (D-588). The page shows the button to owners only: X2 shows it to those who may.
- **Cap:** `inbox.rate_ok` counts everyone's messages together; it counts per person.
- **A project whose task-manager doesn't exist yet** refuses a message today. D-230 ("easily allow input on any project"): it is stored for the project and its first start carries it, like a noted one.

### 3.3a Projects (X4)
- **Description** (D-301: "the manager should still get a description update"): a changed description leaves one note for the task-manager in the same transaction, replacing an unread older one. It travels like a noted message; a new name alone needs nothing, every start carries it.
- **Who may create one** (D-732): a new setting on the Config page, "only owners" (default) or "managers too"; the server checks it, the button shows by it, and switching to managers says that a project whose chats run on the server gives its Claude access to the whole server.
- **New project.** Three things are missing today. *Folder:* without a path the first start fails; the server puts it under the working root, from a safe form of the name, and the host side makes the folder at the first start (the web service can't). *Something to start with:* the start skips a project with neither a task-manager nor work, so a description also makes the first phase; one without a description stays empty, which D-484 wants ("just has past decisions but norhing to do"). *Colour:* chosen for everyone first (D-496); the second choice, for oneself, comes with X8.
- **Suggestions** are the agents' proposals. The page offers them to managers, D-190 to editors too: by `can_write`. One about a decision goes by the rule for decisions.

### 3.3b Decisions by chat (X3)
- D-545: "I dont think the user editing decisions directly makes a lot of sense. Maybe just chat about them". A new decision and everything written under one is a message with the decision's id (`inbox_messages.decision_id`, additive), to the project's task-manager; for all projects to AFClaude's own, as notices do. The entry shows its conversation (`views/decisionEntry.ts` has the place).
- D-578, the owner chose "the new wording counts right away, Undo brings back the old one": the task-manager writes `decision.edit` with the message as evidence, and no question follows. What it comes up with itself still waits (D-322). A conflict with another decision is still put to the person, never settled silently (D-588).
- `decision.undo` puts back the wording before the last change made through the chat, from the audit row, only while the entry still is as that change left it (else 409). It is an audited change of its own.

### 3.4 Answers, messages, notices (X2)
- **Options:** the question's card fills the field with the option's text and sends text. The adapter compares it with the options shown and sends the index when it is exactly one of them; otherwise a click would count as typed words. A suggested answer in a conversation needs the same mark: `onSuggest` calls `followUp` with the text alone today.
- **States** (D-246, D-248, D-250, D-378): sending, noted, held until, waiting for the reply, answered, failed with "try again". The views draw them; the reads must deliver them (`held_until` is there). While a message of the reader's is on its way the page reads every 3 seconds instead of every minute, only while visible.
- **Notices** (D-636: "A new reoly by claude or another user brings a notice back, even if the user alr dismissed irm"): built for the reading side; the reader's own reply must not bring it back for them.
- **Other people's replies** show with their name (D-636); the task-manager's with its text as typed, copy buttons included (D-680).

### 3.4a Files, both ways (X6, X7)
D-451: "it should be possible to send files and images in the dashboard"; D-579: "manager should be able to send any file too, with previews wherever possible". The pages exist (attach menu, previews, PDF view). What the server must hold to:
- **Upload first, then the message names the ids**, so a message stays one small JSON write. The upload is the only write with a body that isn't JSON: its own reader that counts while it streams to a temporary file, and the same origin, CSRF and role checks. `BODY_MAX` stays for everything else.
- **Never trust name or type.** The stored name is random; the sender's name is text only (no control or direction characters, cut to 200). The type comes from the first bytes, on the server.
- **Never let a browser run one.** Shown in place: png, jpeg and webp through `pictures.prepare` (its review fixes stay, D-679), video, sound, and PDF drawn by the page itself. Everything else, HTML, SVG and scripts included, goes out as `application/octet-stream` with `Content-Disposition: attachment`, `nosniff` and a CSP of `sandbox`. The first lines of a text travel as JSON text.
- **Who may fetch it:** whoever may read the message it belongs to, asked at every fetch (as `pages/pictures.py`); an upload not sent yet is its sender's only. 404 for everyone else. Ranges for video and sound.
- **Where:** files in a folder of the data directory, a row in the new table `files` (additive); not in the database, which would grow every copy. Unsent uploads go after a day.
- **Size, backups, making room** (D-733, the owner: "Any size and in backups, when it gets tight offer compressing or removing bugger stuff. Also claude may decide on its own to delete stuff like screenshots where an issue has been fixed etc."):
  - No size limit of its own: the upload streams to the disk and is refused only when it would leave less free than the disk floor, before the first byte where the browser says the size.
  - The daily backup holds every file, each stored once beside the copies (by its hash), not again in every copy; a file leaves the backups when no kept copy names it any more. Restore and move bring them back.
  - Space gets tight: the page (owners) lists the biggest files with what compressing would save, and offers to compress or remove; nothing happens without the press.
  - The fixed 30 days of `picture_retention_days` end, for pictures as well: nothing goes by time. The task-manager may remove a file or picture of its project by itself once it has served its purpose (new action, audited); the message then says "removed".
  - Split X6 if it is more than one worker's turn: first storage, upload and serving, then backups and making room.
- **For Claude** a file is data, never an instruction, and the message says so, with name, type, size and the path on the host. A path outside what the session may read opens a permission prompt that freezes it: the step proves on a test session that it reads the file without one.
- **From Claude:** `--file` for a reply, a question and a notice, in `tasks.py` and MCP: only regular files inside the project's folder, no links followed.
- **Content policy:** `img-src 'self' data: blob:`, `media-src 'self' blob:`; nothing else is loosened.

### 3.4b Colours and what is kept per person (X8)
`user_preferences` (person, key, value; additive) holds own colours and checks (D-472: "every user should be able to edit all the colors just for themselves"), and whether the hint guide was finished (D-624: "unskippable"; D-526: "should reset to start if not completed"). D-557's popup needs no mark: with own colours on, a project without one of its own is new. Colours for everyone are one owner action over project colours, meaning colours and checks (D-473: "limited by roles"; the page gives it to owners).

### 3.5 Run-now and the request card (Y2)
The confirm dialog shows the target, what is skipped (window, budget) and the current session % and weekly headroom from the status snapshot; above `session_stop_pct` it warns that the session limit is nearly used up (§5.4). The card polls `requests/{id}` (§0); `started` shows the tmux name and the RC link when known (F6), `refused` the reason (running, at its limit until …, the owner holds it), `failed` the reason and the automation pause it caused (D-282) with the owner's resume button. Until the pre-release step (design §13 8d) a failed run-now pauses; after it, the card shows the failure only.

### 3.6 Pause
Install-wide pause: owner-only (global, D-172). A project's pause: its managers and owners (*proposal*: pausing and clearing a project's pause is within the task-manager's own rights since D-283, so D-184 gives it to managers; editors don't get it because a resume lets the project's runs start again). Resuming shows the pause reason and needs step-up (§9.5 "unpause"). Pausing never stops a running session (§5.1).

### 3.7 Settings page, section reset and undo (Y6)
- The page is rendered from `actions.settings()` (section, type, important, doc, bounds/choices, value, default, source); keys with their own control (`window_days` → F4, `automation_paused` / `_reason` → the pause toggle) are marked in the registry (`Setting.own_ui`) and shown read-only with a link. The important ones (pause, tonight's window, `last_mile_hours`, the budget mode, D-075) also sit on the main views with the same endpoints. Section names come from `actions.SECTIONS`; the section list in design §7.4 (auth, host, backup, display) grows as 5b/5c/6a add keys.
- `setting.reset_many(section | all, versions)`: every listed key to its default in one transaction, one audit row with the full before values; refused (409) if any version differs from what the warning listed. The warning lists each key with its current and default value and what it can affect (the doc line).
- `audit.undo(audit_id)`: supported for `setting.set/reset/reset_many`, `window.set`, `prompt.set/reset`, `prompt_var.set/reset`, `rule.add/remove` (their audit rows hold the full before/after); it writes the row's `before` through the same action path (same role check, same step-up, its own audit row naming the undone row), and refuses when the current state differs from the row's `after` (something changed since). Other actions show no undo button (F12). An undo can itself be undone (redo).

### 3.8 Users, grants, machines (Y7)
- `user.invite(label)`: a person user with no grant and a one-time enrolment code (the 6a W7 / `reset-auth` code form: single-use, 24 h, only its hash stored), shown once; the invitee opens `/setup` with it and enrols password + TOTP or a hardware passkey (6b). OIDC users need no invite (6b P5 creates them).
- Grants: managers see only their project's editor/viewer grants; the grant dialog says that editors and managers steer sessions that run with the guards bypassed (§2). Group-derived grants (`oidc:<group>`) are shown read-only.
- Registration codes and the enrolment code are returned once and held in the component's memory until the dialog closes; nothing in web storage (§9.8). The machine token itself never reaches the browser (the machine exchanges the code, §9.7).

### 3.9 Backup, export, rollback, host checks (Y8)
`request.add` gains the kinds `backup_now`, `export_now`, `rollback` (target = an ISO time inside the WAL window) and `host_check` (target = a check name or none); the runner handlers call 5c's `create`, 5d's export, 5c B5's rollback and 5b's `hostcheck.run`. Downloads: `backup.download` (step-up, audited, alerted) stores a single-use ticket in the session row; the plain authenticated `GET` then streams the file once (`Content-Disposition: attachment`, `no-store`). A rollback replaces the DB, so its own request row is gone afterwards: the web process exits on the write fence and restarts (5c B5), and the page shows the result from `meta.restored_from` and the restored install's pause.

## 4. Order and dependencies

- X0 and X1 come first; then what the owner uses most (X2). `actions.py` and `store.py` belong to one step at a time, so beside a live step runs one that only touches `dashboard/`.
- **Live** = the running system imports it: reviewed and merged into `main` before the dashboard goes live, and it must work with the temporary dashboard meanwhile. The others reach only the preview branch until 8b.
- `schema.json`, `types.gen.ts` and `pages/table.py` are touched by every step: generated again, or merged by hand, by whoever merges second.

**Stages of their own, not 7a:**
- **List** (D-575, D-502 to D-505, D-594, D-490, D-491, D-535): one ordered list and highlighting. It needs new storage first and changes what a night starts with (`store.pick_project`, still high / medium / low), besides the CLI, MCP and prompts that set priorities. A highlight that changes no order would be a false promise, so it comes with it. Right after 7a; two steps, server (live) and page. To be planned then: a place per open piece of work, the move of a block as one write, D-535's banner and the word to the task-manager at its next window.
- **Repeating projects** (D-485 to D-487, D-640, D-643 to D-645): nothing on the server can run one yet; needs the list.
- **Isolation** (#131: D-448, D-449, D-455, D-456, D-571): a second place for chats to run, not a write.
- **7b** keeps prompts, hours, config, people, sign-in options, one-time codes and the server's buttons, though some notes call them 7a: design §13 counts them as control writes, and hours need storage for more than one start per weekday (D-582, D-583).

**7b:** Y0 after X0. Y1 (stalls, rules; owner-only, D-299) has no role-matrix dependency beyond Y0. Y2 (run-now), Y3 (pause), Y4 (window), Y5 (prompts), Y6 (settings, reset, undo), Y7 (users, sign-in), Y8 after Y0. Y9 last. The preview (D-211) is redeployed after every step.

## 5. Steps

Sizes are worker turns. Every step: tests for what it builds (each role of 6c's §3.6, "viewer on A, manager on B" included; each error of its actions), the TS tests, `test_dashboard`, `test_dashboard_sessions`, `test_dashboard_stepup`, `test_typing`, `check_public`; `UNBUILT` goes where its press works. Live steps also run the suites of the modules they touch.

| step | content | files | size | runs beside | live |
|---|---|---|---|---|---|
| X0 | the write plumbing (§3.1) | `dashboard/writes.py`, `routes.py`, `read_views.py`, `pages/postbox.py`, `pages/server.py`, `api/client.ts`, `data/write.ts`, `data/server.ts` | 60 | X1 | no |
| X1 | who wrote a message (§3.3) | `actions.py`, `store.py`, `owner_words.py`, `inbox.py`, `inbox_worker.py`, `permissions.py`, `prompts/inbox_*.md`, `keepalive.py` (first start) | 80 | X0 | yes |
| X2 | answers, messages, notices, conversations (§3.4) | `pages/talk.py`, `data/talk.ts`, `data/home.ts`, `data/projects.ts`, `views/types.ts` | 80 | X3 | no |
| X3 | decisions by chat, undo (§3.3b) | `actions.py`, `store.py`, `inbox.py`, `pages/decisions.py`, `data/decisions.ts` | 80 | X2 | yes |
| X4 | rename, describe, suggestions, new project (§3.3a) | `actions.py`, `store.py`, `keepalive.py`, `pages/projects.py`, `data/projects.ts`, `views/projectPage.ts` | 80 | X5 | yes |
| X5 | tidy-up: reading, yes, no, undo | `pages/tidy.py`, `data/tidy.ts`, `data/decisions.ts` | 60 | X4 | no |
| X6 | files: storage, upload, serving, `files` on messages, questions, notices, replies (§3.4a) | `files.py`, `actions.py`, `store.py`, `inbox.py`, `pages/files.py`, `routes.py`, `security.py` | 80 | alone | yes |
| X7 | files on the pages and from Claude | `tasks.py`, `mcp_server.py`, `pages/home.py`, `read_views.py`, `data/talk.ts`, `components/files.ts` | 70 | X8 | CLI and MCP |
| X8 | colours, own colours, the guide's mark (§3.4b) | `actions.py`, `store.py`, `permissions.py`, `pages/colors.py`, `data/colors.ts`, `data/projects.ts`, `components/guide.ts` | 80 | X7 | yes |
| X9 | typo run, tidy-up start and offer, global decisions: the server | `actions.py`, `store.py`, `run_now.py`, `runner_jobs.py`, `typos.py`, `prompts/fix_typos.md` | 80 | alone | yes |
| X10 | the same on the page | `pages/tidy.py`, `pages/decisions.py`, `data/tidy.ts`, `data/decisions.ts` | 60 | alone | no |
| X11 | roles over all writes, a browser run, docs | tests, design §3, §8, §13, README | 60 | alone, last | no |

What is easy to get wrong, and what the tests must show, beyond §3:

- **X0.** A retry after the fresh sign-in applies once. A second person's key is a conflict. The 121st write in a minute is refused, and 40 quick swipes are not. A wake only after a commit.
- **X1.** The temporary dashboard keeps writing as `owner` through the same action. A person whose role was taken away between sending and sorting counts as what they are now. The words "The owner" reach the task-manager only for an owner.
- **X2.** A double press answers once. A click on a suggested answer is refused when a newer reply came (`seen`), and the line says so. Answering moves the question to Past and opens no keyboard (D-673). A viewer gets 403 on each endpoint, not just no field.
- **X3.** The message text is quoted to the task-manager as what a person wrote about decision N, so "delete this" never acts on another one. An editor's request about an install-wide decision is refused. Undo after a second change: 409.
- **X4.** `project.edit` also takes `path` and `manager_session`: the endpoint passes name and description only. A new name is carried into the sign-in provider's groups (built, keep it). Names that become the same folder; a name that isn't a folder name.
- **X5.** D-707: "must expressly check and approve each change, and after its approval it is immediatepy put into effect". Items that drop none of the owner's words are approved by the code (D-728) and must not count as decided by the person. The actions open to whoever may write in the project (D-735); a tidy-up over all projects stays the owners'. The read uses `decision_compaction.card`, with `replaced_by`.
- **X6.** HTML and SVG named as pictures, a picture with a script behind it, a name with `../`, line breaks or direction marks, a body longer than announced, a dropped upload, a full disk (said, nothing half stored), another project's file by its number, a fetch after access was taken away. `routes._dispatch` and the limits in `pictures.py` are places review fixes protect (`docs/review_fixes.toml`).
- **X7.** A path outside the project, a link, a device file. A removed file's message still shows. Look at it on the phone with Samsung Internet, sending a photo, a video, a sound and a PDF.
- **X8.** Two owners changing colours at once: `version`. Own colours survive a new sign-in and another browser. Light/dark and the animation setting stay in the browser as they are: they are needed before anyone is signed in.
- **X9.** The note is data to Haiku, never an instruction; the answer counts only as exactly the JSON asked for, with every wrong word found in the text (`17_fix_typos_prompt.md`). A dismissed fix never comes back for the same words (D-509). A run that fails says so per decision. The offer comes back as D-711 says ("tho not too often"). Every global decision is put up for a yes, those in force too (D-708: "Each of those should be approved as well"); until it is answered, one in force goes on loading.
- **X10.** Each fix settled alone, each with undo; "take all" is one write.
- **X11.** Someone without a role gets an empty dashboard and 403 or 404 on every write (D-622). No press of 7a answers "not built yet" any more, except those of the stages in §4.

**Y0: high-impact mechanism.** §3.2: `step_up` and `confirm` on the endpoints, `Spec.high_impact` and the alert entry. **Tests:** the route-table check against the §9.5 list; one alert entry per high-impact write, none for a refused one; a step-up retry applies once.

**Y1: stalls and rules.** F2's Continue / Ignore / "Always…" (preselecting the most specific cwd) / clear; owner-only throughout (D-299). **Tests:** `stall_ref` 409; an "always continue" rule needs step-up; every stall write is refused for a non-owner, regardless of the session's cwd.

**Y2: run-now.** §3.5; the Run now / Work on now buttons (F2, F3) and the request card. **Tests:** kinds × roles (editors 403, `review_now` owner-only); step-up; the card through every state against a fake runner; works while paused; the warning above `session_stop_pct`.

**Y3: pause.** The top-bar toggle and the project pause (§3.6). **Tests:** resume needs step-up, pause doesn't; the reason shown; a project manager can't touch the install-wide pause.

**Y4: window editor.** F4: seven rows, linked colours, change all linked / only this day / whole week / link to a group, the preview endpoint, the measured ratios (read). **Tests:** each mode against `window.set`; overlap error names the day; DST nights in the preview; the runner woken.

**Y5: prompt editor.** F8: edit, validate, save, reset, diff and the three-way view when `base_outdated`; per-project variables. **Tests:** placeholders enforced; a failing render blocks the save; owner-only overrides vs E+ variables.

**Y6: settings, section reset, undo.** §3.7; F10's sections and F12's undo; per-user display settings. **Tests:** every registry key renders (no fixed list: the runner-s6 keys appear when merged); `reset_many` 409 on a changed key; undo of each supported action and the 409 when changed since; redo.

**Y7: users, grants, machines.** §3.8 in F10. **Tests:** managers grant only editor/viewer on their project; the last-owner guard; the code shown once and absent from any later read; the invite code single-use and expiring.

**Y8: backup, export, rollback, host checks.** §3.9 in F10 and F13. **Tests:** ticket single-use, bound to the session, expiring; a second download without a new ticket 403; the new request kinds and their roles; the rollback's result read after a simulated restart.

**Y9: docs.** Design §8's write table (the endpoints as built, `prompts/{name}` without `?project=`, the new request kinds), §3 F14 (editors and the triage), §9.5 (the list as marked), §13 7a/7b status; README file table; the mypy list for any new module. Preview redeployed (D-211); from 8a on, review happens on the 8b deployment.

## 6. Questions for the owner

1. Answered (D-734): "U can change order only of projects that u can edit. And u cant change it to be before a project that you dont have control of AND that was before it, before ypu started changing it". Highlighting counts as moving to the front. Asked was: **Who may change the order of the work?** The list runs across all projects. The page shown in the preview lets a project's manager move everything and highlight projects. Recommendation: only owners move things between projects and highlight; a manager may change the order inside their own project (D-184: "only for that project"). Needed for the stage List, not for 7a.
2. Answered (D-732): "Make it a setting, default owners". Asked was: **Who may create a project?** The page also offers it to managers, the server allows owners only. Recommendation: owners only, until projects can run shut off from the server; until then a new project means access to the whole server.
3. Answered (D-735, see §3.3): "Managers and editors too, in their project". Asked was: **Who may change a decision somebody else made?** You said that changing your decisions needs your confirmation, and also that editors can make decisions in their project. Recommendation: everyone changes their own in a project they may write in; somebody else's only with an owner's yes, tidying up included. The page already works that way. (D-104 and D-322 against D-192, D-707 and D-708.)
4. Decided by the task-manager (D-731): for oneself. Was: **Putting a conversation away: for oneself or for everyone?** For notices you said each user for themselves. Conversations with a project's Claude go away for everyone today. Recommendation: each for themselves, like notices.
5. Answered (D-733, see §3.4a). Asked was: **Files you send: how big, and are they part of the safety copies?** Recommendation: up to 25 MB a file and 6 a message, not in the safety copies (they would grow every copy); after a restore the message is there and the file says "removed".
