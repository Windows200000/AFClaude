# Phase 6a: dashboard skeleton and local login (implementation plan)

Plan for design §13 step 6a: the JSON API with its typed schema, the TypeScript frontend, browser sessions, password + TOTP + recovery codes, the first owner's setup link, the image and web service that serve it, and the first owner preview. About half of it is built and on main (§1). The rest is cut into the steps S1–S12 (§4, §5), one worker each. State: 23.12.

Binding inputs: D-070 (built from scratch, not from the temp dashboard), D-071 (generic SSO plus username/password), D-072 / D-073 / D-157 (no internet route before the gates 8a–8d; reachable behind its login after them), D-074 (purple accent, vibrant status colours, rigid but sleek), D-075 / D-146 (settings live in the DB registry with default, reset, undo and explanation), D-148 (time zone from the browser at the first login, by a popup), D-150 / D-159 (password only with a second factor; passkeys and OIDC are 6b), D-154 (one write path with audit), D-162 / D-179 (session lifetimes are settings; remember-device 7 days), D-163 (containers, few env vars), D-172 / D-183 (several owners; the last manual owner stays), D-208 / D-209 (Python keeps auth, API and writes; TypeScript frontend only; strict types on both sides), D-211 (owner previews behind /private, disconnected from the backend, never blocking), D-230 / D-249 / D-250 / D-297 / D-298 / D-300 / D-324 / D-365 / D-378 / D-387 / D-409 (what the pages look like: simple numbers, instant tooltips with a "?" toggle, no filler text, no charts, the message box and inbox rules), D-235 (fail fast), D-292 (pinned Node.js in AFClaude's folder), D-293 (the first owner is whoever holds the setup link), D-307 (Sonnet builds, Opus reviews; only the current phase and the next), D-345 / D-347 (notices in plain words), D-411 (one review per normal step, an extra one for login and other risky parts).

## 0. Already decided

- **The schema is pydantic models, published as OpenAPI 3.1**, committed as `dashboard/schema.json`; the TS types come from our own small generator (`dashboard/codegen.py`), which refuses any construct it doesn't know. Every step that adds an endpoint regenerates both files.
- **One `Endpoint` table** (`dashboard/routes.py`): routes, schema, route-table test and role matrix derive from it. `public` is allowed only for the names in `PUBLIC_ALLOWED`; every step that adds a public endpoint extends that list and says why.
- **Sessions are server-side rows; pre-sessions are stateless** signed tokens. The CSRF token is derived from the cookie, returned only by `me`, held in memory by the client.
- **Every CSRF failure is a 403 `forbidden`**; `Origin` is required on every write; `Sec-Fetch-Site`, when sent, must be `same-origin`. *Interpretation, 8a checks it.*
- **`last_seen` is written at most once a minute per session**, without an audit row (the session row is its own record). *Interpretation, 8a checks it.*
- **Login name is a username**; e-mail is display only and never links identities. Password 12–128 characters, no composition rules.
- **No new Python dependency except the QR encoder** (§2).
- **Our Python runs on 3.12** (`.venv` and image): dashboard suites run with `.venv/bin/python -m unittest …`.
- **The setup link replaces the typed setup code now, not in 6b.** `dashboard/setup.py`'s typed code is wired to nothing, so S7 builds D-293's link directly. 6b P10 keeps only the passkey offer on that page and the invite links.
- **The browser wizard is small.** The data folder, working root, Claude config, plan (D-229) and host checks are asked by `afclaude setup` (5c/5d, built), and a restore also starts there. The dashboard's setup is the first owner's registration, a read-only status of that setup, and the time-zone popup.
- **The dashboard gets its own listener, never the inbox socket.** The temp dashboard's proxy forwards `/afclaude/api/` to `data/api/inbox.sock`; anything mounted on that app would be reachable from the internet before the gates.
- **Off until 8b.** The dashboard is served only when `AFCLAUDE_PUBLIC_URL` is set in the web service. Unset (today's state, so compose keeps it optional) = the web service does what it does now.

## 1. What exists and is reused

| what | where | state |
|---|---|---|
| API skeleton, errors, headers + CSP, Host check, write guard, body cap | `dashboard/app.py` (`create_app`), `errors.py`, `security.py`, `routes.py` | built (W1); endpoints so far `health`, `api_schema`, `me` |
| typed schema, generators, contract tests | `dashboard/api_types.py`, `codegen.py`, `schema.json`, `web/src/api/types.gen.ts` | built (W2) |
| TS scaffold: client, router, shell, tooltip with "?" toggle, styles, source checks | `dashboard/web/`, `test_dashboard_web.py` | built (W3). Views are empty placeholders; no login or setup view; some labels and tooltips show command, file or phase names |
| preview build with mock transport and typed fixtures | `dashboard/web/src/preview/`, `npm run build:preview` | built (W4) |
| preview publish | `tools/build_preview.py`, `export_quickview.preview_block()` | built, never run; can't work under a sub-path yet (§3.1) |
| pinned Node.js | `tools/node.py` (into `dashboard/web/.node/`) | built (W0); 24.22.1, arm64 hash only |
| sessions, CSRF token, lifetimes, role gate, route × role matrix | `dashboard/sessions.py`, `auth_sessions`, actions `auth.session_*`, settings `auth_*` | built (W5, W9). The hook `sessions.no_roles` still raises |
| project visibility | `routes.VisibleProjects` | the hook `routes.no_grants` still raises |
| password, TOTP, recovery codes, factor rule, rate-limit rule | `dashboard/auth/passwords.py`, `totp.py`, `recovery.py`, `factors.py`, `ratelimit.py` | built as pure functions (W6, first part); no tables, actions or endpoints |
| setup: begin / confirm, one-transaction race guard, reset-auth | `dashboard/setup.py`, `setup_codes`, actions `setup.mint_code` / `setup.claim_code`, `tools/afclaude_admin.py` | built over a fake owner registry (W7, first part); no endpoints |
| users, grants, roles, last-owner guard | 5a: `users`, `grants`, `roles.py`, `permissions.py`, actions `grant.*`, `user.rename`, `user.revoke` (also ends browser sessions) | built and enforced. No action creates a **person** user |
| master key | 5b: `masterkey.py` (`ensure`, `seal`, `open`), in every bundle | built; nothing is sealed with it yet, no rotation |
| web service | 5b: `web.py`, `service.py`, `afclaude-web` in `docker/compose.services.yml` (read-only, 256 MB, 128 pids, no port) | live, serves `/health` and the inbox API on a unix socket |
| ahead of 6a | 6b: `auth/mds.py`, `passkeys.py`, `oidc.py`, `oidc_groups.py`; 6c: query params, paging, `SanitizedHtml`, `markdown.py`; `requirements-dashboard.txt` | pure parts, built |
| temp dashboard | `export_quickview.py`, `quickview/` | stays until design §10.7; not part of 6a |

The names W0–W11 in code comments, the README and the 6b/6c plans mean the old steps. What was left of them: W6 → S4, S6; W7 → S7; W8 → S2, S8; W10 → S3, S9; W11 → S12.

## 2. Libraries (checked 23.12. against PyPI, npm and nodejs.org; no known vulnerability in any pinned Python version)

| need | library, version to pin | licence | note |
|---|---|---|---|
| web framework | starlette 1.10.0 (in the image; latest 1.11.2) | BSD-3-Clause | |
| server | uvicorn 0.54.0 (in the image; latest 0.58.0) | BSD-3-Clause | |
| models | pydantic 2.14.3 (in the image; latest 2.14.4) | MIT | |
| Argon2id, TOTP, sealing | cryptography 50.0.2 (in the image; latest 51.0.1) | Apache-2.0 or BSD-3-Clause | fido2 2.2.1 needs < 52 |
| QR code for TOTP | **segno 1.6.6** (new; March 2025) | BSD | typed, no dependencies, draws SVG itself. Its last release is old, but the QR standard doesn't move; `qrcode` 8.3.1 (BSD-3-Clause, December 2026) is the untyped alternative |
| 6b / 6c, already chosen | fido2 2.2.1, Authlib 1.9.1, markdown-it-py 4.2.0, nh3 0.3.7 | BSD / BSD-3-Clause / MIT / MIT | newer releases exist; bumped with S9 |
| build tool | **Node.js 24.24.0** (LTS until April 2028) | MIT | replaces 24.22.1: security release of 07.12. |
| frontend runtime | preact 11.3.0 (ours 11.0.2) | MIT | |
| frontend build and tests | typescript 7.0.2 (7.1.2 is days old), esbuild 0.28.2, preact-render-to-string 6.8.4, @types/node on the 24 line | Apache-2.0 / MIT / MIT / MIT | |
| browser check, dev only | playwright 1.66.1 | Apache-2.0 | S12 only; never in the image or `package.json`'s runtime part |

- All are maintained; none needs replacing. Rule for bumps: no release younger than two weeks unless it fixes a vulnerability.
- starlette, uvicorn, pydantic and cryptography reach the image only through `mcp==2.2.0` today. S9 names them in `docker/requirements.in`.
- The `.venv` has drifted from the image (starlette 1.7.0 against 1.10.0, among others), so tests run on other versions than production. S3 fixes that.

## 3. Design details of what is left

### 3.1 The first owner preview (S1, S2; D-211)

**Reply options (D-440).** Thread cards need the suggested-answer buttons the temp dashboard has: a thread's `options` (`inbox.thread_view`), a click posted as a follow-up with `option: true` and `seen` (the replies the card showed); a refused click (a newer reply) is said on the card.

**Content.** Static files with dummy data, no backend: the preview build has no API client transport but the mock, and its page forbids every connection (`connect-src 'none'`). Screens in S1: the frame with the top bar, and Home (inbox with one answer field per question, one message box per project (D-444) with its collapsed list of queued messages (D-250), reply bubbles and the yellow "waiting" state, the two usage lines, "Holding until", the lineup). In S2: sign-in, second step, setup link page, recovery codes, account, time-zone popup.

**Screens without endpoints.** Views are pure functions of their props (`src/views/*.ts`). Home's dummy data lives in `src/preview/samples.ts`; 6c swaps the props for generated types and keeps the views. A test asserts that the real build imports nothing from `src/preview/`.

**How it gets behind /private:**
1. `tools/build_preview.py` builds on the host and publishes into the temp dashboard's output folder, `AFClaude-preview/`. The temp dashboard's nginx serves it behind the existing key, as it does the page itself.
2. The task-manager recreates the temp dashboard's nginx container once. The running one predates the JavaScript and CSS types in `quickview/nginx.conf`, so browsers would refuse the bundle. The page is away for a few seconds; the AFClaude services aren't touched.
3. **The owner adds one rule on the website host, once:** `/private/AFClaude-preview/` → the temp dashboard's `/afclaude/AFClaude-preview/`, with the key header added there, the same way as for the existing page (D-253). It inherits /private's own login.

**What blocks it today (S1 fixes all four):**
- the build writes absolute asset URLs (`/assets/…`), which miss the sub-path → relative URLs in the preview build;
- the router reads `location.pathname`, so every view is "not found" under the sub-path → the preview uses a hash navigation (`#/queue`); the real build is unchanged;
- a request for the folder itself looks for `status.json` → `index index.html status.json` in `quickview/nginx.conf`;
- the source hash ignores `build.mjs`, so a change there wouldn't republish.

**After the move:** the output folder is in no bundle. The task-manager runs `tools/build_preview.py --force` once from the new checkout; the owner's rule stays valid, because the container name and key don't change.

### 3.2 Credentials (S4)
- Additive tables, no schema version bump (like `auth_sessions`): `credentials` (user, kind `password` / `totp`, PHC string or sealed seed, last TOTP step, version), `recovery_codes` (user, peppered hash, used at), `remembered_devices` (user, token hash, created, expires, revoked), `auth_failures` (hashed account or IP key, time; pruned after the longest window), and the login name and display time zone of a person (`person_logins`: user, unique username, display zone).
- Actions, all audited without secrets: `user.create_person`, `auth.set_password`, `auth.set_totp`, `auth.use_totp_step` (compare-and-set, so a code works once), `auth.set_recovery_codes`, `auth.use_recovery_code`, `auth.remember_device`, `auth.forget_devices`, `auth.clear_factors`, `auth.record_failure`, `user.set_display_tz`. Changing or clearing a factor ends the user's other sessions and remembered devices in the same transaction. A machine user sets, clears and uses no factor and mints no setup code; a machine owner may create a person, end sessions and forget devices (D-198).
- TOTP seeds and the recovery pepper are sealed with `masterkey.seal`, with the user id as context, so a sealed value copied to another row doesn't open.
- Nothing calls these actions until S6, so merging S4 changes no behaviour of the live system.

### 3.3 Roles and visibility (S5)
`dashboard/access.py` fills both hooks from 5a's rows: the highest role of a user, and its visible projects through `roles.visible_projects`. Read per request, never cached: a revoked user or grant works at once. A revoked user has no session; a machine user is refused.

The session's role is the user's highest on any project, so it only gates the endpoint. `Visibility.levels` has the role per project, from the same read, and `Call.require_project(id, role)` checks one (404 without a grant there, 403 below the role; a row without a project is owner-only). An endpoint for viewers, editors or managers declares what it touches:
- **Writes** declare `project` (the name of a body or parameter field, or a resolver for an item's id), which the dispatcher checks before the handler, so a refusal writes nothing. `no_project_data=True` is the only other way; without either the endpoint table refuses to build.
- **Reads** declare the same, or call `require_project` (a viewer read may filter by `visible_projects` instead). A reply without a check of at least the endpoint's role is a 500.

### 3.4 Login (S6)
- `auth/login` (username, password) → pre-session with `password` done, or a full session on a remembered device; `auth/factor` (TOTP or recovery code, optional "remember this device") → full session with a rotated id; `auth/logout`. A remembered device skips only the second factor, and never step-up.
- Unknown user and wrong password: same error, same work (a dummy hash is verified).
- **Memory:** one Argon2id check takes 64 MB and the web service has 256 MB. At most two run at once; a third waits up to 5 s, then gets a 503.
- **Rate limits:** `ratelimit.py`'s rules over `auth_failures`, checked before the hash. Repeated failures raise an alert.
- **Known addresses (S7c):** an address the person completed a full sign-in from in the last 30 days (`auth_known_addresses`, keyed) counts their failures on its own, same thresholds, on every path; the per-address limit is unchanged. Failures elsewhere can't lock them out there; reset-auth (with the failures counted there) and a revocation clear it. The person's own changes (password, ending sessions, forgetting devices) keep it: it gives no access, and they need it most while someone is guessing.
- **Client address:** behind a reverse proxy every request comes from the proxy's address, and the per-address limit would lock everyone out together. New owner-only setting `auth_trusted_proxies` (address ranges, default empty): `X-Forwarded-For` counts only when the peer is in it, read from the right.
- The pre-session signing key is derived from the master key, so a restart or a second process doesn't invalidate a login in progress. `AFCLAUDE_PRESESSION_KEY` and the per-process key go away; tests pass a key in.

### 3.5 Setup link and first owner (S7; D-293)
- `afclaude admin setup-link` prints `<public URL>/setup#<token>`; `afclaude setup` prints it as its last step once the dashboard is on. Links are made only at a terminal (D-439), so on the server: `docker exec -it afclaude-mcp afclaude admin setup-link`; without one (a Claude chat, a script, the host wrapper, which passes no terminal) the commands refuse and the setup names this command instead. The token (256 bit) is in the fragment, so no server or proxy log ever has it. It is never written to a service log.
- Stored as a hash in `setup_codes` (kind `first_owner`), single-use, 24 h, a new link ends the old one. Minting is refused once a person owner exists; machine owners don't count.
- The page posts the token with username and password (`setup/begin`), shows the QR code and seed, and `setup/confirm` with the first TOTP code does it all in one transaction: no person owner yet, token claimed, user + owner grant + password + TOTP + recovery codes written. Two racing browsers have one winner; any failure leaves the link usable.
- Then the ten recovery codes, shown once, with a "saved" confirmation. If the answer that carries them is lost, the same browser gets it again for a code of the new app (ten minutes, at most four wrong codes; nothing is written twice). A reload or a closed tab loses them: the person can sign in, and makes new ones on the account page (S7b).
- `setup/status` is public and says only `open` or `done`.
- `afclaude admin reset-auth <user>` (host access) clears a user's factors and sessions and prints a link of kind `reset` for the same page.

### 3.6 Image and web service (S9)
- **Node stage:** the pinned Node, `npm ci --ignore-scripts`, `npm audit`, typecheck, tests, build. Only `dist/` reaches the runtime stage. The version and both hashes come from `tools/node.py`; a test compares them.
- **`.dockerignore`** gains `dashboard/web/node_modules`, `.node`, `dist` and `dist-preview` (missing today: a host build would be copied into the image).
- **Serving:** with `AFCLAUDE_PUBLIC_URL` set, `web.py` starts a second uvicorn server for `create_app()` on a TCP port inside the container; compose publishes no port and adds no route (8b does). Unset = not started, not an error. A dashboard that is configured but can't start fails the service (D-235).
- **Memory limit** measured with two parallel logins and set accordingly (expected 384 MB).
- `AFCLAUDE_PUBLIC_URL` also sets what the MCP service advertises as its own address, so the step checks that turning the dashboard on doesn't change MCP clients.

### 3.7 Machines and key rotation (S10, S11)
5a and 5b left two pieces to 6a: `machines/register` (public, guarded by a one-time code, rate-limited), so another computer can register itself; and `afclaude key rotate`, which matters from the first sealed secret on. Neither is needed for the first login; both must be in before 8a.

## 4. Order, parallel work and deploys

| step | what | size (turns) | model | extra security review | needs | files | merge / deploy |
|---|---|---|---|---|---|---|---|
| **S1** | first owner preview: frame + Home | 70–80 | Sonnet | no | – | `dashboard/web/build.mjs`, `src/`, `tools/build_preview.py`, `quickview/nginx.conf` | **now** |
| **S2** | sign-in, setup and account screens (dummy data) | 60–70 | Sonnet | no | S1 | `dashboard/web/src/` | **now** |
| **S3** | one environment, Node 24.24.0 | 40–50 | Sonnet | no | – | `tools/node.py`, `package.json`, lockfile, `requirements-dashboard.txt` | **now** (no image rebuild) |
| **S4** | credential tables and actions | 70–80 | Sonnet | **yes** | 5a's open cleanup branch merged | `store.py`, `actions.py`, `permissions.py` | build now; see below |
| **S5** | roles and visibility hooks | 30–40 | Sonnet | **yes** | – | `dashboard/access.py` (new), `app.py`, the two stubs in `sessions.py` / `routes.py` | **now** |
| **S6** | login, second factor, logout | 70–80 | Sonnet | **yes** | S4, S5 | `dashboard/routes.py`, `api_types.py`, `sessions.py`, `dashboard/auth/`, `masterkey.py`, one setting in `actions.py` | build now; see below |
| **S7** | setup link, first owner, reset | 70–80 | Sonnet | **yes** | S6, S3 (segno) | `dashboard/setup.py`, `routes.py`, `api_types.py`, `tools/afclaude_admin.py`, `afclaude.py`; `setup_steps.py` | build now; **merge after the move** |
| **S7b** | account page endpoints | 50–60 | Sonnet | **yes** | S7 (S4 provides the actions) | `dashboard/routes.py`, `api_types.py`, `dashboard/auth/` | after S7, before S8 |
| **S7c** | known addresses keep their own failure counter | 40–50 | Sonnet | **yes** | S7b | `dashboard/login.py`, `credentials.py`, `sessions.py`, `actions.py`, `store.py` (new table) | beside S8 |
| **S8** | connect the screens to the API | 60–70 | Sonnet | **yes** | S2, S7b | `dashboard/web/src/`; `me` in `routes.py` | after S7b |
| **S9** | image, web service | 60–70 | Sonnet | **yes** | S3, S8 | `docker/*`, `.dockerignore`, `web.py` | **after the move** |
| **S10** | machine registration over the API | 40–50 | Sonnet | **yes** | S6 | `dashboard/routes.py`, `api_types.py`, `tasks.py` | after S7 (same files) |
| **S11** | master-key rotation | 50–60 | Sonnet | **yes** | S4 | `masterkey.py`, `afclaude.py`, `actions.py` | **after the move** |
| **S12** | browser check and docs | 40–50 | Sonnet | no | all | docs, `README.md`, one dev tool | last |

- **Models:** Sonnet builds everything, Opus does the reviews (D-307). S4, S6 and S7 are the ones to give to Opus if a first Sonnet attempt needs rework.
- **Reviews (D-411):** every step gets one review; the marked ones get a second, independent one that tries to break it. Gate 8a (with D-215's skill) is separate and later.
- **Can start right now, side by side:** S1, S3 and S5 share no file. S4 joins as soon as 5a's cleanup branch is merged.
- **Then:** S2 beside S4 / S6 (TypeScript only against Python only). S6 → S7 → S7b → S8 is one chain, because each regenerates `schema.json` and `types.gen.ts`. S10 runs after S7 in that chain, beside S9 or S11.
- **One branch at a time on `store.py` / `actions.py`:** S4, then S6's setting, then S11. They also wait for any other open branch on those files.
- **While 5e waits for the owner:** S1, S2, S3 and S5 may be merged and used; nothing the runner, the MCP server or the move does depends on them. S4 (tables only, the move bundle carries the whole DB) and S6 don't change behaviour either. But a merge of `store.py` or `actions.py` is live on the host at once and changes the code the move was rehearsed with, so the task-manager merges S4 and S6 either before a fresh rehearsal or after the move, never between a passed rehearsal and the cut-over.
- **Must wait for the move:** S7 (edits the setup the move runs), S9 (image, compose), S11 (the master key travels in the bundle).
- **Before the cut-over** every branch is merged or pushed: the move clones the remote and doesn't carry local worktrees.
- **Nothing here is reachable from the internet** except the preview's static dummy pages. The dashboard itself is switched on at 8b.

## 5. Steps

Common to all: worktree and branch per step; "suites" are run with the `.venv`; `test_typing` and `check_public` green; new Python modules join `mypy.ini`; the README's file table stays current.

**S1: first owner preview.** D-211, D-074, D-230, D-249, D-250, D-297, D-298, D-300, D-324, D-365, D-378, D-387, D-409, D-345, D-347.
- **Build:** the four fixes of §3.1; Home and the frame with dummy data; plain labels and tooltips everywhere (no command, file, phase or decision names); the publish notice in plain words with the link.
- **Tests:** relative URLs in the preview build and absolute ones in the real build; hash navigation under a sub-path; the real bundle contains nothing from `src/preview/`; no static text matches a list of internal words; a tooltip for every element that has one; render tests for each Home state; `test_build_preview`, `test_dashboard_web`, `test_export_quickview`.
- **Done when:** the built preview, served from a sub-folder by a plain local file server, shows both widths (390 px and desktop) in screenshots with working navigation. Then the task-manager merges, publishes, recreates the nginx container, and asks the owner for the one proxy rule.
- **Risk:** Home gets rebuilt in 6c. Limited by keeping views free of data access.

**S2: sign-in, setup and account screens.** D-071, D-148, D-150, D-162, D-179, D-293, D-230.
- **Build:** the screens of §3.1 as views with props and callbacks, including their error states (wrong login, locked for a while, link expired or used, server away) and "no access yet"; routes for `/login`, `/setup`, `/account`; the preview lets the owner click through them.
- **Tests:** render tests per screen and state; nothing auth-related in web storage; `autocomplete` attributes right for password managers; keyboard order.
- **Done when:** the preview is republished with a new non-blocking review item.

**S3: one environment.** D-292, D-235.
- **Build:** Node 24.24.0 in `tools/node.py` with arm64 and x86_64 hashes from the signed checksum file; the npm versions of §2; segno in `requirements-dashboard.txt`; a test that the `.venv` equals `docker/requirements.txt` plus `requirements-dashboard.txt`, and one command in the README that makes it so.
- **Tests:** wrong checksum refused; both platforms resolvable; every dashboard and MCP suite in a fresh venv.
- **Done when:** all suites pass in a venv built from the two files. The live `.venv` is synced by the task-manager at a quiet moment, because the host's MCP server may run from it. Merge S3 before or after S1, not in the middle of its review (both build the bundle).

**S4: credential tables and actions. Extra security review.** D-150, D-154, D-162, D-172, D-179, D-183, D-235.
- **Build:** §3.2.
- **Tests:** no plaintext seed, password or code in the DB file, WAL or audit log; a sealed seed moved to another user doesn't open; a TOTP step and a recovery code work once under two racing connections; a factor change ends the other sessions; usernames unique regardless of case; permission entries for each action (agents refused; machines too, except that a machine owner creates persons, ends sessions and forgets devices, D-198); the last-owner guard with person owners; bundle and restore keep the new tables; full suite.
- **Done when:** the full suite passes and an old checkout still opens the DB.

**S5: roles and visibility hooks. Extra security review.** D-149, D-172, D-183, D-196, D-298.
- **Build:** §3.3; `create_app` uses them by default and the raising stubs go away.
- **Tests:** the route × role matrix with real rows for owner, manager, editor, viewer, no grant, machine, revoked; a grant removed between two requests takes effect on the second; a DB error is a 503, never "no roles".
- **Done when:** nothing in `dashboard/` raises `NotImplementedError` for roles or visibility.
- **Second line:** `actions.perform`'s permission matrix, which always refuses since 5a A8. The dashboard's own project check stays the first: no write endpoint may go without it.

**S6: login. Extra security review.** D-071, D-150, D-162, D-179, D-235, D-146.
- **Build:** §3.4.
- **From the S5 review:** `auth.session_login` itself requires an active person (not revoked, not a machine; the matrix refuses them too). The dispatcher maps `RoleRefusal` / `Forbidden` to a 403 (today a 500). A database error nobody has reported yet goes to `store.report_db_error(..., write=False)`, at most one per endpoint and kind every few minutes.
- **From the S4 review:**
  - A failure is recorded only for an attempt the rate limit let through. A wrong current password on the account page counts like a failed login. The limits come from the setting `auth_login_rate`, not from `ratelimit.py`'s constants.
  - One name for both the lookup and the limit's key: what was typed, through `credentials.find_login` and `account_key`, trimmed nowhere or in both. The address comes from the client-address rule (§3.4); `address_key` already counts an IPv6 /64 as one.
  - Others can hold an owner's account back (at most 1 h per step of the backoff): a browser with a live remembered device gets its own counter, or this is accepted and written down.
  - The pre-session carries the id and version of the password it was checked against. The factor step, `auth.session_login` and `auth.remember_device` refuse when it changed: a half-done login must not outlive a password change.
  - Password, code and name are cut off by length before any hashing.
  - The endpoints that change a factor ask for a step-up, and after the change the current session gets a new id (`auth.session_rotate`).
  - A new authenticator's seed stays on the server until a code confirmed it, then `credentials.replace_totp` (`auth.set_totp` needs the step of that code).
  - No idempotency key on the actions that use up a code (`auth.use_totp_step`, `auth.use_recovery_code`): a replayed key answers with the stored success.
- **Tests:** design §12's auth list for these factors; equal answer and comparable time for unknown user and wrong password; lockout and backoff with a fake clock; a forged `X-Forwarded-For` ignored without a trusted proxy; the session id changes at every step; a remembered device never skips the password; three parallel logins stay within two hashes; a pre-session survives a restart.
- **Done when:** a full login works against `create_app()` in the test client, with real rows.

**S7: setup link and first owner. Extra security review.** D-293, D-149 (as superseded), D-172, D-183, D-235.
- **Build:** §3.5. The typed-code parts of `setup.py` are removed.
- **From the S5 review:** the user row and its owner grant are written in one transaction. A revoked or machine owner doesn't count as "an owner exists".
- **From the S4 review:**
  - The `setup` actor needs its own entries in `permissions.py` for what a registration writes (`user.create_person`, `auth.set_password`, `auth.set_totp`, `auth.set_recovery_codes`, `grant.set`), allowed only while the link is being spent, in one transaction with it.
  - `setup.py`'s `clear_factors` calls `auth.clear_factors` with the caller's `autonomous` and `session`, as `reset_auth` does for its other two actions (all three refuse an autonomous session).
  - `setup.py`'s `check_username` uses `actions.USERNAME_RE`: it accepts names today that `user.create_person` refuses.
  - `reset-auth` takes a user id. If it takes a name too, that is a separate option: a name can consist of digits only.
  - `auth.set_totp` and `auth.set_recovery_codes`: two parallel replace calls, the last one wins. Pass a `version` (the recovery codes' action has to take one first).
  - A restore ends every session, forgets every remembered device and closes every open setup, reset and registration code (`install.restored`). Recovery codes used since the backup work again, and so do older passwords: the restore's text tells the owner to make new codes.
- **Tests:** link single-use, expiring, only its hash stored; two racing registrations, one winner; closed once a person owner exists; a machine owner doesn't close it; a failure at each point of the transaction leaves nothing behind; the token appears in no log or audit row; `reset-auth` ends sessions and devices; a restored install with an owner doesn't offer setup.
- **Done when:** link → registration → login works end to end in the test client on a fresh DB and on a copy of a migrated one.
- **Risk:** it edits `setup_steps.py`, which the move uses. That is why it merges after the move.

**S7b: account page endpoints. Extra security review.** D-150, D-162, D-179, D-235.
- **Build:** what S2's account page asks for, for the signed-in person only, on S4's actions: change the password (the current one is asked for), replace the authenticator app (the old one stays until the new one's first code is confirmed), new recovery codes, list and end their own sessions, list and forget their remembered devices. Changing a factor ends the other sessions and remembered devices. How they re-authenticate before replacing the app or making new codes is decided in this step (design §9 step-up); S2's screens don't ask yet.
- **Tests:** another person's session or device can't be listed or ended; a wrong current password changes nothing and counts toward the lockout; an unconfirmed new app leaves the old one working; the old recovery codes stop working; no secret or code appears in a log or audit row.
- **Done when:** each action of the account page works against `create_app()` in the test client, with real rows.
- [x] **Built** (`dashboard/account.py`, `test_dashboard_account.py`; screens: `dashboard/web/src/accountPage.ts`, `accountPage.test.ts`). Re-authentication: replacing the app, new recovery codes and changing the password need a full sign-in within `auth_reauth_window_min` (`Endpoint.step_up`, 403 `step_up_required`; a remembered device never starts it); `POST auth/stepup/factor` (password and code, the sign-in's limits) opens it again. Ending sessions and forgetting devices need none. A factor change and the session's new id are one transaction. New recovery codes take two steps, like a new app: `account/recovery-codes/begin` answers with them and a `set_id` (memory only, 10 minutes, bound to the session; the old codes keep working), and `account/recovery-codes/confirm` with that `set_id` ("I saved them") replaces the old set. A lost answer or a closed tab never leaves the person without working codes: a confirmation (the app's too) can be sent again and says that it is done, until something newer is begun. A changed factor raises an alert. The `set_id` keeps two tabs of one session from confirming a set other than the one that was saved.
- **Known gap:** nothing on the server records that the setup's codes were saved.

**S8: connect the screens. Extra security review.** D-148, D-173, D-211, D-293.
- **Build:** S2's callbacks on the typed client; `me` returns the name and display zone; a 401 anywhere leads to sign-in and back; the token is read from the fragment and removed from the address bar at once; the time-zone popup once per person: it sets their display zone; only the first owner's choice at their first sign-in also sets the run windows' time zone (D-446), which otherwise stays its own setting. The passkey offer of D-293 is not part of this step: 6b adds it to these screens.
- **From the join:** §7.
- **Tests:** each flow against the mock transport, including expiry in the middle of a login; no redirect to a foreign address after sign-in; codes and seeds leave memory when the screen closes.
- **Done when:** the real build, served by `create_app()` on localhost in a test, goes from link to Home. Preview republished.

**S9: image and web service. Extra security review.** D-072, D-073, D-157, D-163, D-235, D-292.
- **From the S5 review:** `SessionStore` and `create_app` get one and the same `db_path` (two would read sessions and grants from different databases).
- **Build:** §3.6; the dashboard's dependencies named in `docker/requirements.in`, one recompiled hashed file, versions of §2 bumped under its rule.
- **Tests:** a failing typecheck and a failing TS test each stop the image build (done once on purpose); no Node, sources or tests of the frontend in the runtime image; without the public URL the service behaves as before; the inbox socket never answers a dashboard path; no published port in any compose file; Litestream, MCP and runner suites in the new image.
- **Done when:** the image runs in a throwaway project next to the live one and serves login on the container's own network. Deployed like any rebuild, with the dashboard off.
- **Risk:** the message box shares this service. A memory kill during logins would take it down, hence the measurement.

**S10: machine registration over the API. Extra security review.** D-195, D-198.
- **Build:** `machines/register` on 5a's `register_machine`, `afclaude machine register <URL> <code>`.
- **Tests:** used, expired and unknown codes get the same answer (410); rate-limited; the token is returned once and never logged; no session or CSRF cookie involved; plain http refused except on localhost.
- **Done when:** a second DB-less checkout registers against a test server.
- [x] **Built** (`dashboard/machines.py`, `machine_remote.py`, `test_machine_register.py`). The public endpoint has its own per-address counter (10 refused codes in 15 minutes); 5a's install-wide limit stays with the command line, so strangers can't lock registration for everyone. A code made by a user or machine that is no owner any more is refused. Only the session and CSRF checks are skipped (`Endpoint.no_session`): the Origin and content-type checks of every write stay.

**S11: master-key rotation. Extra security review.** D-161, D-235, D-379.
- **Build:** `afclaude key rotate`: refuses while services run, re-seals every sealed value in one transaction, then replaces the key file; a list of sealed columns that a test compares with the schema.
- **Tests:** a crash at each point leaves either the old key with old values or the new with new; an environment-supplied key gets clear instructions instead; backups made before stay restorable with their own key.
- **Done when:** a rotation on a copy of a real-sized DB passes and login still works.
- **As built (`key_rotate.py`):** "services run" is read from a shared lock every process with the key holds (`<data>/master.key.users`) plus the runner and web locks. The new key is on disk (`master.key.new`) before the one transaction and renamed after it; after a cut the next run finishes or starts over, and the services refuse to start on a committed but unrenamed key. `rollback --at` to a moment before a rotation is refused: the old key is not kept, a bundle made before it carries it. Not revoked by a rotation: older backups (they hold the old key and the same seeds). Reset by it: half-way sign-ins and the sign-in rate-limit counters (their keys derive from the master key).
- **After the security review:** no key file is replaced or removed before a synced commit settled which key the database is on (a commit whose sync failed can still come back from the WAL and would then have lost its key). A rotation stops at a sealed value outside `masterkey.SEALED_COLUMNS`. The action runs only from the command line. **Before the first rotation** all three services must have been recreated with this version: older code doesn't hold the shared lock, and the MCP service has no other one.

**S12: browser check and docs.**
- **Build:** one headless-browser run over the real build and the preview (playwright, dev only, installed outside the repo's dependencies): no CSP or console error, Trusted Types included. If the shell can't run under `require-trusted-types-for`, drop it and say so in design §9.8. Design §8, §9, §10.4 and §13 as built.
- **Done when:** the run is clean and the design matches the code.

## 6. Questions for the owner

None open. One thing only the owner can do, once, after S1: the proxy rule of §3.1. Until then the preview is published but has no address.

## 7. S8: what the join showed

Found when S2's screens and S6's login API were put on one branch; nothing is connected yet. Paths are under `dashboard/` (`web/…` = `web/src/…`); line numbers are of the join.

**Sign-in: change the server (S7b or S8)**
- [x] A 403 `forbidden` means two things the client can only tell apart by the message: no or expired session (`security.py:178`; an expired half login or pre-session answers this, not 401, because `sessions.py:209-211` finds no session) and "no second sign-in step set up" (`login.py:243`). Add a `details.reason` to both. Done: `no_session`, `csrf_token`, `no_second_factor`.
- [x] `me` has no name (`api_types.py:65-67`; `web/views/auth.ts:215` and `web/views/account.ts:18` need it). S8b: `user.name`.
- [x] `me.time_zone` is the run windows' zone (`routes.py:527-535`), not the person's display zone, and nothing says whether the person has chosen one yet (`web/views/auth.ts:247`, popup once per person). No endpoint sets it. S8b: `me.time_zone` is the person's own zone (else the run windows'), `user.time_zone_set` says whether they chose, `POST /api/v1/account/time-zone` sets it (the first owner's first choice also sets `window_tz`, D-446).

**Sign-in: change the screens or the client (S8)**
- [x] Code kinds are `app` / `recovery` on the screen (`web/views/auth.ts:58,76`), `totp` / `recovery_code` in the API (`api_types.py:80,91`); `remember` is `remember_device`, `rememberDays` is `remember_days`. Use the API's names.
- [x] The second step has no prop for the owed `second_factors`, so it always starts with the app code and always offers a recovery code (`web/views/auth.ts:52-93`). With no codes left, trying one counts as a failed sign-in.
- [x] "No second sign-in step" (403) has no state: `SignInProps.error` is a `Failure` without the server's sentence (`web/views/forms.ts:11-15`, `web/views/auth.ts:28`). Add `refused`, as `SetupError` has.
- [x] An expired code step is 401 (`login.py:249-250`, `routes.py:580`) or, once the token itself ran out, 403. Both are `expired`; "Start over" must call `me` again for a new pre-session. The same after sign-out (`LogoutResponse` carries no token) and when the sign-in page stayed open past the pre-session's life: on the 403, call `me` and send once more.
- [x] 429 carries `details.retry_after_s` (`login.py:155`); the screen wants `minutes` (`web/views/forms.ts:13`): round up. `forms.ts:27` then says "1 minutes".
- [x] Wrong name, password or code is 422 `validation` (`login.py:236,275`), and so is an over-long field (`api_types.py:85-92`: name 64, password 512, code 64). The inputs have no `maxLength` (`web/views/forms.ts:98-117`); with it, 422 can safely mean `wrong`.
- [x] 503 `unavailable` (busy, database) and a network error are `away`. A proxy's 502 or 504 page is not JSON and becomes `internal` (`web/api/client.ts:73-76`): map those statuses to `unavailable`. `internal` (500), 413 and an unexplained 403 have no screen state (`web/views/forms.ts:11-15`): add a general one.
- [x] `health`'s 503 has no `error` body, so `send` would throw on it (`routes.py:520`, `web/api/client.ts:78-80`): fix the client before anything calls it.
- [x] The code field's pattern lets 7 digits and 6 spaces through (`web/views/forms.ts:136`); the server refuses them and counts the try (`auth/totp.py:47-50`).

Done on the client side (`web/session.ts`, `web/app.ts`). A 403 is read by `details.reason` (`no_second_factor` shows the server's sentence; `no_session`, `csrf_token` or none asks `me` again and sends once more), so until the server sends the reason (S7), "no second sign-in step" shows the general error. "No access yet" no longer names who is signed in (`me` has no name, above): put it back when it has one.

**Account page: decide in S7b**
- [x] No endpoints yet. `Device` wants a string `id`, `label`, `lastUsed`, `current` (`web/views/account.ts:10-15`). Sessions give a number id, `last_seen_at` and a raw `user_agent` (`credentials.py:229-237`); remembered devices give only `created_at`, `expires_at`, `user_agent` (`credentials.py:223-226`), so there is no last use and no `current`. Screen: show "added" for them (no new column). Server: the label from the user agent. Built: `GET /api/v1/account` (number ids, `label`, sessions `last_seen_at` / `current`, devices `added_at` / `expires_at`).
- [x] `appSince` and `codesLeft` (`web/views/account.ts:22-23`) need an endpoint of their own. `GET /api/v1/account`: `app_added_at`, `codes_left`.
- [x] A refused new password (the server's rule, at most 128 characters) has no state: `password` is a `Failure` or `changed` (`web/views/account.ts:27`), and `NewPassword` has no maximum (`web/views/forms.ts:123-131`). Screen: use `Reply`, which has `refused`. The server answers 422 with `details.field` `current_password` or `new_password`.
- [x] `step_up_required` has no state on any screen (`web/views/account.ts:27-33`). A factor change rotates the session, so its answer must carry the new CSRF token. It does (`csrf_token`); the screen state is for the connecting step (ask password and code, call `auth/stepup/factor`, try again).
- Hint "make new recovery codes" after a setup whose codes step was lost: not built. The server keeps no record that codes were saved; it needs a new column (when the current set was confirmed saved) and a call from the setup and account pages.

**Setup page: check in S7**
- The account step needs `name` and `reset` (`web/views/auth.ts:149`), and `dead` is shown before anything is typed (`auth.ts:148`). `setup/status` as planned in §3.5 says only `open` or `done`: a call that takes the token has to answer whether the link lives, its kind and, for a reset, the name.
