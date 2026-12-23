# X0 spike — findings

**Result (part 2, 2026-12-23): a copied login is unsafe.** The first token refresh in one folder signs the other one out at once. The move does not carry the login (`credentials: none`); the owner signs in once in AFClaude's new Claude folder. Details: "Part 2" at the end.

# Part 1 (no sign-in)

Setup: throwaway dirs `/tmp/claude-1000/afc-x0-spike/{A,B,root/proj,home}` (now removed). Every launch used `env -i HOME=… PATH=… TERM=… CLAUDE_CONFIG_DIR=<abs dir> claude …`, tmux only on the private socket `-L afc-x0-spike`. Not signed in anywhere; no login command run, nothing typed into a login screen.

Version: `claude --version` = **2.1.334** at the start; **2.1.353** from 22:56 UTC on (see "Side effect"). Items 1-5 ran on 2.1.334 (the fake-HOME control, item 1b, and the resume probe on 2.1.353).

## 1. Where files land with CLAUDE_CONFIG_DIR=A — ok
- Commands: `claude auth status`, `claude -p hi --debug-file …`, `claude mcp …`, interactive REPL in tmux, all with `CLAUDE_CONFIG_DIR=A` and the real `$HOME`; then the same with `HOME=<empty throwaway dir>` (control, so the owner's live sessions cannot confound the result).
- Landed under A: `.claude.json` (onboarding/trust/`projects`/`mcpServers`/`userID`/`machineID`/tips/update flags), `backups/.claude.json.backup.*`, `settings.json` (ours), `projects/<encoded-cwd>/<id>.jsonl` + `memory/`, `sessions/<pid>.json` + `<pid>.<hash>.key`, `session-env/<id>/`, `plugins/store/*` (built-in plugin stubs), `cache/` (changelog, model-catalog, closed issues). Not created (not logged in / not used): `.credentials.json`, `todos/`, `statsig` (no such name in 2.1.334), `history.jsonl`, `shell-snapshots`.
- Control with `HOME=<empty dir>` (print mode and interactive): **no `~/.claude` and no `~/.claude.json` created**. Only outside the config dir: `$HOME/.cache/claude-cli-nodejs/<encoded-cwd>/mcp-logs-<server>/*.jsonl` (MCP logs, per cwd), `$HOME/.local/state/claude/locks/<version>[#pid].lock` and `$HOME/.local/share/claude/versions/` + `$HOME/.local/bin/claude` (the shared binary install and its updater), and a `gh` device-id file under `$HOME/.local/state/gh` (some child call; harmless).
- Owner's `~/.claude.json` / `~/.claude` top level: before/after snapshots differ (hash, mtimes of `.credentials.json`, `plugins`, `sessions`, `mcp-needs-auth-cache.json`, remote-settings stamps), but the live task-manager sessions on this host write those constantly; the fake-HOME control shows none of it comes from CLAUDE_CONFIG_DIR sessions. I only read them.
- Verdict: ok. Consequence for X1/X2: the config dir holds everything we care about; the binary install, locks and MCP logs are per-HOME, not per-config-dir (not exported; the locks/auto-update are shared by all dirs).
- Credentials location (`<config>/.credentials.json`): not observable without login -> needs-login.

## 2. Settings and hooks loaded from A — ok (cleanupPeriodDays: inconclusive)
- Commands: `claude doctor` (does not show settings), `claude -p hi --debug-file f` in a trusted dir with A's `settings.json` containing a `SessionStart` hook, `env`, `permissions`, `cleanupPeriodDays`; interactive `/status`.
- Result: debug log "Watching for changes in setting files <A>/settings.json", `settingsEnv keys: X0_MARKER`, user allow/deny rules from A applied (`destination 'userSettings'`), user skills path `<A>/skills`, and the **SessionStart hook ran** (marker file written, in print mode and again in the REPL). `/status`: "Setting sources: User settings". B's settings (different env value) loaded for B alone.
- `cleanupPeriodDays`: A=77 days, B=55 days, seeded transcripts aged 40/66/100 days in both. Nothing was deleted in A or B within ~8 min (print mode and a running REPL, unauthenticated). Cleanup is therefore not observable without login (or runs later) -> needs-login (re-test with a signed-in session left running, check again after a restart).
- Verdict: ok for settings/hooks/permissions/env; cleanupPeriodDays needs-login.

## 3. `claude mcp add --scope user` — ok
- Command: `CLAUDE_CONFIG_DIR=A claude mcp add --scope user x0dummy -- /bin/cat`; then `claude mcp list` with A, with B, and without CLAUDE_CONFIG_DIR.
- Result: "File modified: <A>/.claude.json", `mcpServers.x0dummy` is in A's `.claude.json` (cat is not an MCP server, so "Failed to connect" is expected); A's list shows it, B's says "No MCP servers configured", the default dir (real `~/.claude.json`) has no `x0dummy` (grep 0). `/status` in A's REPL: "MCP servers: 1 failed".
- Verdict: ok.

## 4. Trust flags in a tmux session — ok (stops at "Not logged in", no login screen)
- Observation 1: a fresh A with only `projects[dir].hasTrustDialogAccepted` still shows the **theme picker** (onboarding: "Let's get started"), so the provisioned `.claude.json` also needs `hasCompletedOnboarding: true` (and a `theme`).
- Command: with A = `{hasCompletedOnboarding: true, theme: "dark", projects: {dir: {hasTrustDialogAccepted: true}}}` and B the same but `hasTrustDialogAccepted: false`, `tmux -L afc-x0-spike new-session -d … env -i … claude --name x0-a` (and x0-b).
- Result: A goes straight to the REPL (no trust prompt, no login screen): header "Opus 5.5 · API Usage Billing", prompt `❯`, status line "auto mode on … Not logged in · run /login". B shows "Accessing workspace … Is this a project you created or one you trust? 1. No, exit 2. Yes, I trust this folder" (I did not answer). Auto mode is the default permission mode in this version.
- Verdict: ok. Trust is honoured from the config dir's `.claude.json` without a sign-in. Whether the REPL still accepts a prompt after login: needs-login.

## 5. `claude agents --json` and process lookups — ok, with a blocker-shaped caveat for the kit
- Commands: `claude agents --json` with CLAUDE_CONFIG_DIR=A, =B, unset; `ps`; `/proc/<pid>/environ`.
- Result: the listing is **per config dir**. With A it shows exactly the A session (`pid`, `cwd`, `kind: interactive`, `sessionId`, `name: x0-a`, `status: idle`); with the default dir (the owner's) it does **not** contain it, and A's listing does not contain the owner's sessions. The registry file `<A>/sessions/<pid>.json` has the same fields as `~/.claude/sessions` (`pid`, `sessionId`, `cwd`, `procStart`, `kind`, `name`, `messagingSocketPath` under `/tmp/cc-socks`, …). `ps`: the process is plain `claude --name x0-a` (argv does not show the dir); `/proc/<pid>/environ` carries `CLAUDE_CONFIG_DIR=<A>`, so the kit's `claude-env <pid>` lookup can tell dirs apart.
- Kit code that assumes the default dir (to change in X1, found by grep, not edited): `keepalive.py` `PROJECTS_DIR` (`~/.claude/projects`), `SESSIONS_DIR` (`~/.claude/sessions`, used for the pid registry / procStart check), `docker/host_exec.py` `SESSIONS` (`~/.claude/sessions`) and its `claude agents --json [--all]` verb (needs `CLAUDE_CONFIG_DIR` per call, one listing per dir). Anything that lists sessions must iterate the owner's dir plus AFClaude's dir(s).
- Verdict: ok (works, but every reader must be told the dir; this is X1's "readers per session config dir").

## 6. Version
`claude --version` 2.1.334 at start, 2.1.353 later (auto-updated, see below).

## Extra: resume lookup (needs login for the rest)
`claude -p hi --resume <id>` in A from a different cwd (`proj2`, a dir the transcript was not made in) found the transcript (reached "Not logged in"), a made-up id gave "No conversation found"; `--resume <absolute .jsonl path>` also passed the lookup. So the lookup is not tied to the cwd; whether the resumed session then works with a stale `cwd` inside the transcript needs a signed-in session.

## Side effect outside the throwaway dirs (report)
- **Claude auto-updated the shared install**: starting the interactive sessions triggered the auto-updater: `~/.local/share/claude/versions/2.1.353` new (348 MB), `~/.local/bin/claude` now points to 2.1.353 (was 2.1.334). Pane showed "Update installed · Restart to update". The installer/updater is per-HOME and ignores CLAUDE_CONFIG_DIR. Owner's setting "Auto-updates: enabled, channel latest" would have done the same on any next start of a live session; I did not touch the symlink. Later launches used `DISABLE_AUTOUPDATER=1`.
- `~/.cache/claude-cli-nodejs/-tmp-claude-1000-afc-x0-spike-root-proj` (MCP log of the dummy server): removed again at the end.
- `~/.local/state/claude/locks/2.1.334#<pid>.lock` for the spike pids: Claude's own, left to Claude.

## For the owner's sign-in session (done, results in part 2)
1. `claude auth login` into a throwaway dir (e.g. A): where `.credentials.json` lands, account block in `.claude.json`; `claude auth status` with A vs the default dir.
2. `/usage` in A (the usage cache in A's `.claude.json`), `/status`, `claude doctor` Remote Control section.
3. `--remote-control --name` from A appears in the app; whether `claude agents --json` lists server threads per dir.
4. Copy A's credentials file into B while A is in use: does one get logged out, and when.
5. `--resume` by id and by absolute path after the project dir was renamed (does the stale `cwd` in the transcript matter), with a session made in A.
6. `cleanupPeriodDays` honoured from A's settings (aged transcripts; leave a signed-in session running, check again after a restart).
7. A signed-in session start in A with trust pre-set: does a first model call work without any prompt, and does the pre-set `hasCompletedOnboarding`/`theme` need anything else (account/org keys).
8. Sign A out at the end (`claude auth logout` with `CLAUDE_CONFIG_DIR=A`) and delete it.

## Verdict for `claude_config_mode=separate`
No blocker found in part 1. Needs to be carried into X1/X2: `hasCompletedOnboarding` + `theme` in the provisioned `.claude.json`; every session reader/launcher must be given the dir (agents listing, registry, projects dir); the shared updater/locks/MCP-log cache stay under `$HOME` (not part of the config dir or its export).


# Part 2 (signed in) — findings

Setup: the owner signed in to a throwaway folder A; B is a second throwaway folder (mode 700) that got a copy of A's `.credentials.json`. Launches as in part 1 (`env -i`, real `HOME`, `DISABLE_AUTOUPDATER=1`, a private tmux socket, a scratch project folder), model Haiku. Claude Code 2.1.356 at the start, 2.1.357 by B's first interactive session (the shared install was updated in between, not by these launches). Tokens were compared by hash inside a script that printed only same/different. The owner's own login was never read or copied.

## 4. The copied login — UNSAFE
One run, in this order (all within about a minute):

| step | A | B |
|---|---|---|
| B gets the copy, one `claude -p` turn in each | works | works |
| tokens compared | same access and refresh token | same |
| B's access-token expiry set to the past, one turn in B | (not used) | works; **new access token and new refresh token** |
| next turn in A, whose own access token was still marked valid for 474 min | **fails**: "OAuth session expired and could not be refreshed" | still works |
| A's Remote Control session, open the whole time | **"Login expired · Please run /login"** | |
| afterwards | Claude Code emptied both tokens in A's `.credentials.json`; `claude auth status` says signed out | signed in; a second forced refresh, with a session open in B, also works |

- A refresh rotates the refresh token **and ends the old access token at once**: the other folder does not keep working until its token runs out, and it cannot refresh.
- Without a refresh both copies work. An access token lasts 8 hours, so a copy looks fine for up to 8 hours and then one side is signed out: whichever refreshes second.
- **`claude auth status` does not notice.** It reads the local file: after B's refresh it still said A was signed in, until A's first real call failed. Only a model call proves a login.
- Several sessions in the *same* folder are fine: they share the file.
- Two separate sign-ins of the owner in two folders: `claude auth status` of the default folder said signed in after every step, and the session that ran this test, which uses that login, kept working.
- The refresh token's own end date (28 days after the sign-in) did not move with either refresh. Not tested over time: AFClaude's folder may need a new sign-in about every four weeks.

## The other items
1. **Login location — ok.** `<A>/.credentials.json` (mode 600), the account block (`oauthAccount`) in `<A>/.claude.json`. `claude auth status` answers per folder. MCP sign-in data goes into the same credentials file (`mcpOAuth`).
2. **`/usage`, `/status`, doctor — ok.** `/usage` shows the session and week limits and writes `cachedUsageUtilization` to `<A>/.claude.json`, the key `usage_sampler.py` reads. `claude doctor` lists Remote Control without a warning.
3. **Remote Control — ok on the host side.** `--remote-control --name` from A and B: "/rc active" and a session link. `claude agents --json` lists the session only for its own folder. That it shows up in the app was not looked at (no access to the app).
5. **Resume after a rename — ok.** By id and by absolute transcript path after the project folder was renamed; also interactively with the transcript moved to the new encoded folder while the old project folder still exists (the move's case). The session knows its history, needs no prompt, and Bash runs in the new folder. The old `cwd` in the transcript does not matter and needs no rewriting.
6. **`cleanupPeriodDays` — honoured in A, not seen in B.** A (77 days): the 100-day transcript was deleted about 75 seconds after the first signed-in interactive start (print-mode turns ran in between), the 40- and 66-day ones stayed (the built-in default of 30 days would have deleted them). B (55 days): nothing was deleted in 15 minutes, a restart included. So the setting is read, but when the cleanup runs is not known.
7. **Start with trust pre-set — ok.** `hasCompletedOnboarding`, `theme` and the trust flag are enough: no prompt, the first model call works. The account block is not needed beforehand; Claude Code fills it in from the login (seen in B).
8. **Sign-out — left open on purpose.** No `claude auth logout` was run. A is signed out by the test of item 4; **B holds the only working throwaway login** and stays for the practice runs. Both folders are deleted after them, B after a sign-out.

## Organisation settings
Claude Code says in A and B that the organisation may apply global configuration. What arrives: `remote-settings.json` with one key (`channelsEnabled`), identical to the owner's default folder, and `policy-limits.json` with the same restrictions as there (Remote Control not started by default; product feedback, connector file up- and downloads and MCP events off). No effect on the tests, and nothing specific to a new folder.

Two things a new folder gets by itself: the account's connectors and synced plugins (about 40 MCP servers, most of them asking for a sign-in), and `agentPushNotifEnabled: true` in its `settings.json` (seen in A and B, which both ran Remote Control sessions). `claudehome.check` compares that file by checksum, so it would report "differs from what AFClaude applied: edited by hand?".

## Rules for the move
- `credentials: none`: `create --move` with `--no-credentials`; the owner signs in once in the new Claude folder. The owner's sessions keep using the default folder, so a carried login would sign out either them or AFClaude.
- Never run two folders on copies of one login, not even briefly. A login may be *moved* (one holder at a time), never copied.
- `claude auth status` is no proof that a login works. Where it matters, make one cheap model call.
- `x0_login_copy` is `unsafe`. The rehearsal then skips its login step, but still runs validation part B, whose item 6 needs a signed-in folder: the driver needs a change before E6 (move the throwaway login in and, refreshed or not, back out again), or the owner signs in to the rehearsal's folder.
- An export that carries the login (D-174's default) is only good while the old install no longer runs, and only if that login was not refreshed after the export was made. A login in an older bundle is dead.
