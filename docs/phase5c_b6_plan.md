# Phase 5c B6: the move fence (moving AFClaude to another server), build plan

Detailed plan for step B6 of `docs/phase5c_plan.md` (design §11.4, §11.3 step 3, §11.1 "the WAL archive goes into the bundle"). It replaces that step's one-line entry; the "§3.5" that entry points to was never written, this document is it. Built after B5 (branch `5c-b5`) merges; every B5 name below is as of the B5 fix round's working tree on 10.12. and must be re-checked against merged main before a brief goes out.

Binding inputs (read in full before building): **D-375** (on a move the user decides whether the 7-day undo history, the WAL archive, comes along; the owner takes it along: "Let user decide, I wna take it along"), D-161 (everything in the DB; a move gives a clean, complete continue), D-165 (export + reinstate guide; the move carries only what the export carries), D-174 (the export includes the Claude credentials by default, in red, can be unticked), D-175 / D-349 (the WAL archive, `db_wal_retention_days`, 7 days), D-180 / D-187 (data folder and working folder: no defaults, chosen at setup, with an optional restore), D-173 (a restored install starts paused), D-287 (no passphrase encryption of scheduled backups; write-once daily bundles), D-366 / D-350 (continuous-backup and backup failures: alert + red banner, no pause), D-163 (containers, minimal env vars), D-164 (Claude sessions stay on the host), D-234 / D-235 / D-282 / D-283 (fail fast: alert, pause until investigated; timeouts raise), D-171 (DB errors escalate).

## 1. Goal and done-when

**Goal.** One command on the old server makes the old install read-only for good and writes a move bundle in the same fenced step, so no write can land between the bundle and the fence and two installs never drive the same Claude account and repos. On the new server the bundle restores into the chosen, empty data folder, the install starts paused, and (if the user chose so) the last 7 days of undo history are still reachable by `rollback --at`.

**Done when:**
1. Suites green (`test_move`, `test_backup`, `test_rollback`, `test_wal_archive` with the real binary and zero skips, `test_actions`, `test_mcp_server`, `test_typing`, `check_public`).
2. The move rehearsal (§7.3) on a copy of the live data passes, both choices (take / leave the undo history): the old copy refuses every write and keeps reading; the new copy has the same rows (row counts and content digest), opens the master key, is paused with the move reason, and with "take" restores a moment from before the move exactly; `unfence` gives the old copy its writes back.
3. Docs: this plan's "Built" notes, `docs/phase5c_plan.md` B6 entry, README file table (`move.py`), design §11.4 (the choice), mypy list.

**What B6 is not** (each stays with its own step, B6 leaves the hook for it):
- the `claude/` part of the export (transcripts, credentials, settings, hooks, MCP registration, trust flags, `CLAUDE.md`): 5d X4. Until X4 a move bundle holds AFClaude's own data only (DB, undo history, master key), and `create --move` says so in its plan output and its result. A real move of a working install needs X4; B6's done-when is the rehearsal.
- the working-root path map: 5d X5. Until then the new server uses the same paths.
- setup with "restore from a bundle" and `AFCLAUDE_DATA` required: B7 / 5d X3. Until then the restore is the CLI below, run before the first start.
- the dashboard's move dialog (F10, step-up): 7b. It calls the same functions and shows the D-375 choice with "take it along" preselected.
- the save prompt to every task-manager before the move (design §11.4 step 1) as an automatic step: not built here (it would drive live sessions from a maintenance command). B6 checks for live AFClaude sessions and makes the user confirm they saved (§3, step 3); the automatic save belongs to the dashboard's move flow (7b) or 5e.

## 2. The undo-history choice (D-375)

**Where it is asked.** On the old server, at `create --move`, because that is where the archive lives and where its size and the free space are known:

```
python3 backup.py create --move --out DIR --undo-history take|leave [--dry-run] [--force] [--live-sessions-saved | --no-session-check]
```

- On a terminal without `--undo-history`: one question showing the archive's size, its window (oldest restorable moment .. now) and the extra free space it needs; Enter = **take** (the owner's own pick, D-375). Without a terminal and without the flag: refused with a message that names both values (no silent default: D-375 says the user decides).
- `--dry-run` prints the same facts and the whole plan of the move, changes nothing.
- The dashboard (7b) shows the same two options, "take it along" preselected.

**What "take" means.**
- The bundle carries the active archive (`wal-archive/`) and every kept lineage beside it whose newest moment is still inside the retention window (`wal-archive.before-<utc>` from a rollback, `wal-archive.restored-<utc>` / `wal-archive.moved-<utc>` from an earlier restore or move): together they are the last `db_wal_retention_days` of history, even across a rollback. Older kept lineages stay behind.
- Before the copy, with the fence up and the runner gone, the archive is caught up: Litestream is run once more by the move itself until it has copied every WAL frame, then stopped with SIGTERM (its last sync) (§3 step 6). The bundle's own DB snapshot is then checked against a restore of the archive's newest moment (same row counts and the same content digest, §4): the carried history ends exactly at the moved state, so the timeline has no hole.
- **Continuity on the new server.** Litestream cannot continue another database's archive (B5's measured finding: after a database swap it carries on from the old position and the archive restores a mix). So the new server's Litestream starts a **new** active archive from the restored DB, and the carried archive is laid down beside it as a kept lineage `wal-archive.moved-<bundle utc>` (private files, never written by Litestream) (the carried kept lineages keep their names). `rollback --at` already resolves a moment against all lineages (`rollback.pick_lineage`); B6 adds two rules (§5): a moment between the move and the restore (the fenced gap: no write happened) resolves to the moved lineage's newest moment, and a rollback to a moment before the move needs `--across-move` (it brings back the old server's state of that time, e.g. its paths once 5d's path map exists).
- The carried lineage ages out like any kept one: the `wal_check` job removes a kept lineage once its newest moment is older than `db_wal_retention_days` (§5). Disk on the new server: the carried archive (today ~0.7 GB) plus the new one growing, for one retention window.

**What "leave" (start fresh) means.**
- The bundle has no archive members (manifest `wal_archive: null`). The new server's undo history begins at the restore; a rollback to an earlier moment is refused naming the window (as today).
- Nothing is deleted on the old server: its archive stays in its data folder, untouched and fenced. Getting it back later means `unfence` on the old server (§3), not a copy by hand.

**Daily bundles** (`<data dir>/backups`, B3) are not carried in either case: they stay on the old server; the new server starts its own daily series at its first `backup_time`. (Task-manager call: the move bundle is the newest complete state and the undo history covers the days the user asked for; carrying 14 daily bundles would add ~0.7 GB of older copies.)

## 3. The move on the old server (`create --move`)

In this order; everything that can fail without harm runs before the fence (the B5 rollback's pattern):

0. **Refusals, nothing changed:** inside a service container (`rollback.inside_service`: run it from a one-off container of the image on the same data volume, e.g. `docker compose run --rm --entrypoint python3 <runner service> backup.py create --move ...`, which keeps the runner's mounts and the bridge; or on the host with the containers stopped); a session-window start within 30 min (`rollback.window_start_near`, `--force` skips this check only); no DB, no `install_id`; D-375 choice missing; free space for snapshot + archive copy + bundle (`backup._check_space`, archive size added); a move fence already standing (refused: "already moved"); any other fence (`store.fence_read`).
1. `--dry-run` stops here: prints the archive size and window, the bundle's expected size, the runner's state (`rollback.runner_alive`, `rollback.session_runs`), the live AFClaude sessions (step 3's list), the next window start, and "this bundle holds AFClaude's own data only until 5d" (§1).
2. **Pause automation** (`rollback._pause`, reason "moving to another server (D-161)") and **drain the runner** (`rollback.drain_runner`, bounded, D-234: a session run that does not end is an error and nothing else changes; the drain is lifted).
3. **Live sessions:** the live AFClaude tmux sessions (`store.driven_sessions` rows of `actions.DRIVEN_KINDS` that `driven.tmux_alive` reports alive, over the bridge in the container). Any live one refuses the move unless `--live-sessions-saved` (the user confirms each wrote its hand-off and pushed; the names go into the audit row). A bridge that can't answer refuses (D-235) unless `--no-session-check` (recorded in the audit row; the rehearsal uses it). The task-manager running the move is itself such a session: it saves first, then passes the flag.
4. **Fence** (`store.fence_acquire(db, reason, kind="move")`, B6 adds `kind`, §6.1). From here every other process's write fails with `FenceActive` (kind `fence`, move wording), the runner, web and MCP services exit (B5: `fence_startup_check`, `start_fence_watch`), reads go on.
5. **Writers gone:** `rollback.hold_locks` (runner and web locks, 120 s); then, as the holder, one `BEGIN IMMEDIATE` so an in-flight write has ended (as `rollback._maintenance` does), released at once.
6. **Archive caught up** (only with "take"): `wal_archive.catch_up(db, directory, timeout)` (new, §6.2): Litestream started as a child with the config `wal_archive.prepare` writes, polled until the lag rule of `wal_archive.check` is met (no WAL frames newer than the newest archive file), then SIGTERM and a bounded wait. A timeout or a non-zero exit is a `WalArchiveError` (D-234). Fence phase `archived`.
7. **Bundle** (`backup.create(out, db, with_archive=take, kind="move")`, §4): snapshot, master key, archive copy and its newest-moment check against the snapshot (move only), `.partial`, own verify, rename. Fence phase `bundled`.
8. **Record** (as the holder, on the old DB only, after the bundle): action `install.moved` (audited, owner-only: meta `moved_at`, `moved_bundle` (file name), `moved_bundle_sha256`, `moved_undo_history` (`take`/`leave`); the audit params name the live sessions confirmed or the skipped check). Fence phase `moved`. The process exits; the fence file stays with no holder, so nobody writes.
9. **Result / next steps printed:** the bundle path, size and sha256; copy it to the new server and check it there with `backup.py verify`; stop the old containers (`docker compose down`; the fence keeps them read-only if they start again); restore on the new server (§4.2).

**Failure handling (D-234 / D-235):**
- Before the fence (steps 0-3): an error, nothing changed except the pause and the lifted drain (the pause stays with the reason "a move failed before the fence: check and resume"); alert through `failstop.fail("move", "moving AFClaude to another server failed", ..., pause=False)` (the move paused already, as the rollback does).
- From the fence until the bundle is renamed (steps 4-7): the fence is released, `create` leaves no `.partial`, the install stays paused with the reason, alert. The live DB was never written by the move.
- After the bundle exists (step 8 fails, or the process is killed in phase `bundled`): the **fence stays** (a valid move bundle exists: unfencing would let two installs run), alert naming the bundle: either finish the move with it, or delete it and `unfence`. `maintenance status` shows the phase.
- A killed move in phase `fenced`/`archived` leaves a fence whose phase says no bundle was finished: `unfence` (below) ends it after the user checked `out` for a `.partial`.

**Fence semantics on the old server (the no-double-writer rule).** The move fence is B5's fence file `<db>.maintenance` with `kind: "move"`. It differs from a rollback's fence in exactly these points (§6.1):
- it never goes stale: no "maintenance too long" alert, and `failstop.fail` keeps only logging while it stands (B5's `failstop._fenced_elsewhere`, now true for a move fence of any age);
- the refusal text and the hand-back's next step say "this install moved to another server on <time>; it is read-only for good; work on the new server" (`store.fence_message`, `store.handback`), for the host CLIs, the SessionStart hook and the MCP tools alike;
- the containers don't restart in a loop: the entrypoint's first step for every service checks for a move fence and then idles with that message (`sleep infinity`, unhealthy) instead of exiting 76; a rollback's fence keeps B5's exit-76-and-restart behaviour;
- `backup.py maintenance end` refuses it ("use `backup.py unfence`").

**`unfence`** (the only way back): `python3 backup.py unfence --new-server-not-running`. Refused without that flag, with a message saying why (the D-174 risk: one Claude login used on two servers logs one out; two installs would drive the same repos). It ends the fence (`store.fence_release(db, None)`), then the audited action `install.unfenced` (clears the `moved_*` meta, records which bundle it was). Automation stays paused (the owner resumes after checking, D-283 does not apply: this is no failure); the containers are restarted by the owner. It is for an aborted move; an install that was restored elsewhere and ran there must not be unfenced (the guide says so; nothing remote can check it).

## 4. The move bundle and the restore on the new server

### 4.1 Bundle (format 2)
`backup.FORMAT_VERSION` 2; version-1 bundles (every daily bundle made so far) are still read.
- `manifest.kind`: `backup` | `move` (`_check_manifest` accepts both; restore takes both).
- **Master key** (members `keys/master.key`; manifest `master_key: {key_id, member, sha256, size}`). The live DB has `meta.master_key_check` since the K7 cut-over (03.12.): restored without its key, every service refuses to start (`masterkey.find_key`: a check but no key). So `create` reads the key with `masterkey.find_key(data_dir, check)` (file or `AFCLAUDE_MASTER_KEY`) whenever the DB has a check, for **every** bundle, daily ones included (5c plan §0: "when it exists it travels inside the bundle in whatever form it is normally stored at rest"; D-287: the bundle stays unencrypted, the key file sits on the same disk anyway). No check in the DB: `master_key: null`, as today.
- **WAL archive with lineages:** `wal_archive` = {files, bytes, oldest_restorable, newest, `kept`: [{name, files, bytes, oldest, newest}]} (v1: no `kept`); members `wal-archive/...` (the active one) and `wal-archive.<before|restored|moved>-<utc>/...` (kept ones inside the window); every file with sha256, size and mtime (B5: Litestream dates a file by its mtime). Name pattern checked as B5's `ARCHIVE_NAME_RE`, extended by the kept prefixes.
- Move only: the archive's newest moment restored (`wal_archive.restore_to`) must equal the snapshot: `row_counts` and a content digest per table (`backup.content_digest`, new: sha256 over each table's rows in primary-key/rowid order, `_litestream_*` excluded). A mismatch fails the move (the archive did not catch up).
- Unchanged: one plain `tar.gz`, 0600, `.partial` then rename, its own verify; the bundle name gets the kind: `afclaude-move-<install_id[:8]>-<utc>.tar.gz` for a move.

### 4.2 Restore on the new server
Before the first start of the services (D-180 / D-187: the data folder is the one the new server's compose mounts as `AFCLAUDE_DATA`, chosen by the user, empty):
```
python3 backup.py verify BUNDLE
python3 backup.py restore BUNDLE --into <data dir>
```
(in a one-off container of the image with the data folder mounted, or the host venv; the worker writes the exact compose line into the guide text after checking the services compose file.) B1's restore plus, for format 2 / kind `move`:
- **Refused** when a service runs on that data folder (`rollback.hold_locks(..., wait=0)` taken for the restore's span: a service started meanwhile finds its lock taken) or when `master.key` already exists there (the target must be empty, as the DB already must be).
- **Master key** written to `<into>/master.key` (0600, `O_EXCL`), its `key_id` checked against the manifest and against the DB's `master_key_check` (`masterkey.check_value`) before the DB is linked into place. A new server that sets `AFCLAUDE_MASTER_KEY` must set the same key (`find_key` refuses a disagreement; fail fast).
- **Undo history:** the active archive goes to `wal-archive.moved-<bundle utc>` (kind move; `restored-` for kind backup as B5 does), kept lineages under their own names, never overwriting.
- **Always paused** for a move, whatever `restore_starts_paused` says (D-173; the same reading the B5 fix round took for a rollback): reason "moved from another server (bundle of <time>): check the host setup, then resume (D-173)".
- **Runner state settled** as B5's rollback does (factor `rollback._restored`'s runner part into `rollback.settle_runner(conn, why, actor)` and call it from both): runs still marked running are ended `interrupted`, `clean_exit` set, heartbeat = the restore time, so the first boot does not take the window starts during the move as missed (D-257: alert + pause). The drain the move set is lifted by the next boot (`runner.drain` doc).
- Litestream on the new server starts its own new archive at the runner's first start (nothing to do: no `wal-archive/` there yet).

**No double writer on the new server:** the bundle can only exist with the old server fenced (it is made after the fence by construction); the restore never overwrites a DB or a key and refuses while a service runs; the install starts paused. Restoring the same bundle on two servers can't be detected (no shared authority): the result and the guide say "restore it once".

## 5. Undo history across the move (the new server)
- `rollback.pick_lineage`: (a) a moment after a `moved-` lineage's newest and before the next lineage's oldest moment, or with none before this server's restore (`meta.restored_at` when the move was the last restore; never "now", D-388), resolves to that lineage's newest moment (the fenced gap: the state did not change); an active archive that exists but can't be read makes it an error; (b) the result says `crosses_move` when the chosen lineage is a `moved-` one (a gap moment included) or ended no later than a moved lineage's name time; the refusal without `--across-move` has its own wording for a gap moment (D-388).
- `rollback.rollback(..., across_move=False)`: a crossing rollback is refused without `--across-move`; `--dry-run` shows `crosses_move` and the move time.
- Kept lineages age out: `wal_archive.prune_kept(directory, now, retention_days)` removes a kept lineage (`wal-archive.<suffix>`) whose newest moment is older than now minus `db_wal_retention_days`, called by `wal_archive.check_job` after the checks; a removal that fails is a failed check (D-366 counting, no pause). `backup.py wal-status` lists the kept lineages with size and window. (B5 left kept lineages unpruned; its other follow-up, pruning the `<db>.before-<utc>` DB copies, stays separate.)

## 6. Changes per module

### 6.1 `store.py` (live: worktree, every writer restarted at deploy)
- `fence_acquire(db, reason, kind="rollback")` writes `kind`; `fence_read` returns it (absent = `rollback`, for a fence B5 code wrote).
- `fence_stale(f)` False for `kind == "move"`; `fence_alert_if_stale` therefore never fires for it.
- `fence_message(f)` and `handback` / `FENCE_NEXT_STEP`: the move wording (§3) for a move fence; `report_db_error` unchanged (kind `fence`, no replay, no alert).
- `EXIT_MOVED = 77`: `fence_startup_check` callers (runner, web, mcp service, `store.py migrate`) return it for a move fence; new `python3 store.py fence-status` (exit 0 none, 76 rollback fence, 77 move fence; prints the fence) for the entrypoint.
- `docker/entrypoint.sh`: first step for every service: `fence-status` → 77 = log the moved message and `exec sleep infinity`; the healthcheck reports unhealthy with that reason. 76 keeps B5's branch.

### 6.2 `wal_archive.py`
- `catch_up(db, directory, timeout=CATCH_UP_S)`: §3 step 6; `CATCH_UP_S` 120 s; the lag rule factored out of `check` into `lag(db, archive, now)` and used by both.
- `prune_kept(...)`, `status()` listing kept lineages: §5 (brief 3).

### 6.3 `backup.py`
- `create(out_dir, db=None, with_archive=False, kind="backup")`: master key, kept lineages, format 2, the move check, the bundle name per kind; `content_digest(conn)`.
- `_check_manifest`, `_read`: format 1 and 2, kind `move`, the key member, kept-lineage members.
- `restore`: §4.2.
- CLI: `create --move --undo-history take|leave [--dry-run] [--force] [--live-sessions-saved|--no-session-check]` and `unfence --new-server-not-running`, dispatched to `move.py` (as `rollback`/`maintenance` go to `rollback.py`).

### 6.4 `move.py` (new, mypy --strict; module doc = §3's sequence)
`MoveError(backup.BackupError)`; `ask_undo_history(...)` (the terminal question); `live_sessions(conn, alive=driven.tmux_alive)`; `plan(...)` (the dry run); `move(out, db=None, undo_history, force, sessions_saved, no_session_check, actor)`; `_failed(...)`; `unfence(db=None, confirmed=False, actor)`; `main(argv)`. Reuses: `rollback.inside_service`, `window_start_near`, `runner_alive`, `session_runs`, `drain_runner`, `_pause`, `hold_locks`, `data_dir`; `store.fence_acquire` / `fence_phase` / `fence_release` / `fence_read`; `backup.create`, `_check_space`; `wal_archive.catch_up`; `failstop.fail`.

### 6.5 `actions.py`
- `install.moved` and `install.unfenced` (owner-only, like `install.restored`; audited; meta keys only, no schema change).
- `install_restored`: kind `move` always pauses, with the move reason.

### 6.6 `rollback.py`
- `settle_runner(conn, why, actor)` factored out of `_restored` (behaviour unchanged for the rollback).
- `maintenance_end` refuses a move fence.
- `pick_lineage` / `rollback(..., across_move)` / CLI `--across-move`: §5.

## 7. Tests

### 7.1 Unit (temp DBs, `test_move.py`; additions to `test_backup.py`, `test_rollback.py`, `test_wal_archive.py`)
- **Fence:** after `create --move` every write path refuses with kind `fence` and the move wording (store.transaction, a raw INSERT, `store.migrate`, an MCP tool's hand-back, the SessionStart hook's write, `tasks.py add`), reads go on; the fence never turns stale (a fence dated a day back: no alert, `failstop.fail` only logs); `maintenance end` refuses it; `unfence` without the flag refuses, with it restores writes and records `install.unfenced`; runner / web / mcp service exit 77 at start and while running (B5's `LongLived` enumeration extended); `store.py fence-status` exit codes; the entrypoint idles on 77 and exits 76 on a rollback fence (B5's entrypoint test pattern).
- **No write lost:** a writer in another process inserts numbered rows in a loop through `actions`; every row the writer saw committed is in the bundle (and in the archive's newest restore with "take"); every write after the fence failed with kind `fence`; nothing committed after the snapshot except `install.moved` (on the old DB only, not in the bundle).
- **Choice (D-375):** no flag and no terminal: refused naming both values; terminal + Enter: take; `leave`: no archive members, `wal_archive: null`; `take`: active + kept lineages inside the window carried, an older kept lineage left behind.
- **Catch-up (real binary):** frames written while Litestream was down are in the bundle's archive after `catch_up`; a Litestream that can't start or doesn't catch up within the bound: `WalArchiveError`, fence released, still paused, no `.partial`; an archive whose newest moment differs from the snapshot fails the move.
- **Failures:** each step's failure leaves the state §3 names (before the fence: pause + lifted drain; fence-to-bundle: fence released, no `.partial`; after the bundle: fence stays, alert names the bundle); a killed move's phases as `maintenance status` shows them; refusals of step 0 (service container, near a window start unless `--force`, no `install_id`, no space, already moved, another fence); live sessions refuse without `--live-sessions-saved`; a bridge error refuses without `--no-session-check`.
- **Bundle / restore:** format 1 bundles still verify and restore; format 2 round trip (rows, digest, epoch + 1, `restored_from` kind move, always paused even with `restore_starts_paused` off, master key file 0600 with the right key id, `masterkey.ensure` passes on the restored DB); refused: a tampered key member, a key that doesn't match the DB's check, an existing `master.key` in the target, a held runner/web lock, an extra or missing lineage member, a lineage name outside the pattern; a DB with no `master_key_check` gives `master_key: null`; the daily bundle carries the key too (B3's `run_scheduled` test extended); runner state settled (no "missed window start" at the first boot after a restore whose bundle is days old).
- **Across the move (real binary):** after a "take" restore, a moment before the move restores exactly the old DB's state of that moment (compared with a restore from the old archive); a moment in the fenced gap resolves to the moved lineage's newest; a crossing rollback without `--across-move` is refused, `--dry-run` shows `crosses_move`; a "leave" restore refuses a moment before the restore naming the window; `prune_kept` removes a lineage past the window and keeps one inside it, a failing removal is a failed check.
- Unit tests never signal real processes (patch the signal helper; the Litestream child in the real-binary tests is the test's own child); run the suites under `unshare -Urpf --mount-proc`.

### 7.2 Type gate and neighbours
`test_typing` (add `move.py` to `mypy.ini`), `test_mcp_server`, `test_actions`, `test_runner`, `test_services` (the entrypoint), `test_testenv`.

### 7.3 The rehearsal (design §11.4 on temp volumes, a copy of the live data)
An opt-in test class `test_move.Rehearsal` (skipped unless `AFCLAUDE_REHEARSE_BUNDLE` names a bundle; never runs in the normal suite), driven in-process with `notify.push` patched to a recorder (a real push from a copy must never happen) and the real Litestream binary (`AFCLAUDE_LITESTREAM`):
1. The source: `python3 backup.py create --with-wal-archive --out <scratch>` against the live DB (read-only snapshot, B1/B5: the live DB is opened `mode=ro`; nothing is written in the live data folder). Restored into scratch folder **A** (the "old server").
2. In A: Litestream as a child on A's DB for a few minutes with scripted writes (`actions`), so A has an active archive with a window.
3. `move` in A with `take` and `--no-session-check` (A's `driven_sessions` name real tmux sessions of this host; the bridge is never asked); then the same from a second copy with `leave`.
4. A: writes refused with the move wording, reads fine, `fence-status` 77; `unfence --new-server-not-running` restores writes.
5. Restore into empty scratch folder **B** (the "new server"): verify, row counts and digest equal to A at the fence, master key opens, paused with the move reason, `wal-archive.moved-*` present; a rollback in B to a moment from step 2 equals A's own restore of that moment; the "leave" copy refuses it.
6. Measured and written into this plan's "Built" note: bundle size with and without the archive, `create --move` and `restore` durations, catch-up time.
Never against the live data folder; never with the live image tag; no container of the live compose project is touched.

## 8. Work split (three briefs, sequential, each ~60-80 turns)

**Brief 1, bundle format 2 and the restore of a move bundle** (no `store.py` change; branch `5c-b6-bundle`).
- Files / symbols: `backup.py` (`FORMAT_VERSION`, `create(kind=...)`, `content_digest`, master key member, kept lineages, `_check_manifest`, `_read`, `restore`, the bundle name per kind, `ARCHIVE_NAME_RE` extended), `actions.py` (`install_restored`: kind move always pauses), `rollback.py` (`settle_runner` factored out of `_restored`; restore's use of `hold_locks(wait=0)`), `masterkey.py` (read only: `find_key`, `key_id`, `check_value`; no change expected), `test_backup.py`, `test_rollback.py` additions.
- Done when: §7.1 "Bundle / restore" green, format-1 bundles of the live backups dir still verify (read-only `verify` of one real daily bundle), suites + mypy.
- Deploy: image rebuild (the runner's daily `backup` job imports `backup.py`; its bundles become format 2 with the key), no migration; the next daily bundle checked with `backup.py list` / `verify`.

**Brief 2, the move fence and `create --move` / `unfence` on the old server** (live code: worktree; branch `5c-b6-fence`).
- Files / symbols: `store.py` (`fence_acquire(kind)`, `fence_read`, `fence_stale`, `fence_message`, `handback`/`FENCE_NEXT_STEP`, `EXIT_MOVED`, `fence-status` CLI, the callers' exit code), `runner.py` / `web.py` / `mcp_service.py` (exit 77 for a move fence), `docker/entrypoint.sh` (+ healthcheck reason), `wal_archive.py` (`catch_up`, `lag` factored from `check`), `move.py` (new), `backup.py` (CLI dispatch), `actions.py` (`install.moved`, `install.unfenced`), `rollback.py` (`maintenance_end` refuses a move fence), `failstop.py` (no change expected: verify `_fenced_elsewhere` with a never-stale move fence), `mypy.ini`, `test_move.py`, `test_rollback.py` (`LongLived`, entrypoint), `test_wal_archive.py` (catch-up, real binary).
- Done when: §7.1 "Fence", "No write lost", "Choice", "Catch-up", "Failures" green; suites + mypy; `test_wal_archive` zero skips.
- Deploy: image rebuild and a restart of every long-lived writer (runner, web, MCP service; the host MCP server and old Claude sessions using it need the owner, as for B5) because `store.py` changes; no migration.

- **Built (brief 2, branch `5c-b6-fence`).** `move.py` (new, mypy --strict), `store.py` (`fence_acquire(kind)`, `fence_kind`, `fence_stale` false for a move, move wording in `fence_message` / `MOVE_NEXT_STEP` / `handback`, `EXIT_MOVED` 77, `FenceActive.moved` / `exit_code`, `fence_exit`, `fence_handoff`, `moved_note`, `store.py fence-status`), `runner.py` / `web.py` / `mcp_service.py` (exit 77, health says why), `docker/entrypoint.sh` (idles on 77), `wal_archive.py` (`catch_up`, `behind`, `_archive_holds`), `rollback.maintenance_end` refuses a move fence, `actions` (`install.moved`, `install.unfenced`; the session facts go into the audit `after`), `backup.py` (CLI dispatch; one clean `error:` line when `cryptography` is missing). **Changed from the plan:** (1) `catch_up` does not stop at the lag rule (2 s slack: a change within 2 s of the last archive file counts as caught up, measured: the carried archive then missed the last rows); it waits until a restore of the archive's newest moment equals the database (`backup._differing_tables`), the lag rule only as a pre-filter; no separate `lag()` function, the rule is `behind()`. (2) Litestream ends by re-raising SIGTERM after its last sync (exit -15): that is its normal end, any other code is an error. (3) `--undo-history leave` does not need a readable archive (it is only listed); `take` needs one. (4) The audit row of `install.moved` is the action's `after` (the audit table has no params column). (5) The SessionStart hooks only read, so they are checked for "no traceback" against a moved database; the one writer-without-store sweep is `test_move.Writers` (every `sqlite3.connect(` outside store/backup/rollback/wal_archive is `mode=ro` or `query_only`).

**Brief 3, undo history across the move, the rehearsal, docs** (branch `5c-b6-history`).
- Files / symbols: `rollback.py` (`pick_lineage` gap rule and `crosses_move`, `rollback(across_move)`, CLI `--across-move`), `wal_archive.py` (`prune_kept`, `check_job` calls it, `status` lists kept lineages), `test_rollback.py` / `test_wal_archive.py` additions, `test_move.Rehearsal` (§7.3) and running it once per choice, docs (`docs/phase5c_plan.md` B6 entry, this plan's "Built" notes with the measurements, README file table, design §11.4 / §11.1 for the choice and the moved lineage).
- Done when: §7.1 "Across the move" green; the rehearsal passes for both choices and its measurements are written down; suites + mypy.
- Deploy: image rebuild (`wal_check` imports `wal_archive.py`); no migration.

- **Built (brief 3, branch `5c-b6-history`).** `rollback.py` (`Pick`, `pick(directory, at)` with the gap rule and `crosses_move` / the move's time, `pick_lineage` kept as its 3-tuple wrapper, `prepare(..., across_move)`: a crossing moment is refused before any restore, `rollback(across_move)`, CLI `--across-move`; the facts carry `crosses_move`, `moved_at` and, for a gap moment, `requested_at`), `wal_archive.py` (`kept_dirs`, `kept_lineages`, `prune_kept(directory, now, retention_days)`, `status` lists `kept`, `check_job` prunes after the checks and names what it removed in its line), `move.py` (the dry run opens the database with `rollback._open(read_only=True)` everywhere: `_preflight`, `archive_facts`, `plan`; a test leaves a restored copy in journal mode DELETE byte for byte), tests (`test_rollback.PickAcrossMove`, `test_wal_archive.PruneKept` / `PruneInTheCheck`, `test_move.DryRun` / `AcrossMove` with the real binary, `test_move.Rehearsal`). **Changed from the plan:** (1) a moment in the fenced gap runs up to the next lineage's oldest moment or, with none, this server's restore (`meta.restored_at`, only when the move was its last restore); never to now (fix round, D-388: the first build ended it at now and replaced a later moment silently); the moment restored is then the moved lineage's newest (`at` in the facts, the asked one in `requested_at`). (2) `crosses_move` is true for a moved lineage and for any kept lineage whose newest moment is not later than a moved one's (the carried old-server lineages); the new server's own archive and its own later `before-` lineages never cross. (3) The refusal comes from `prepare`, before the restore, and the dry run is never refused (it shows the facts). (4) A kept lineage that can't be read is a failed check, never removed; a directory named `wal-archive.<other>` is not ours and is left alone. (5) `test_move.LitestreamBase` is the old `WithLitestream`'s helpers; `WithLitestream` keeps its tests. **Fix round (D-388, `review:5c-b6-history`):** M1 as in (1); a gap moment counts as crossing and has its own refusal wording; an existing but unreadable active archive makes a gap moment an error. L1 `Pick.moved` is the latest move (to this server); L2 crossing comes from the moved lineage's name time, so the old server's lineages cross even when it can't be read; L3 `prune_kept` raises on a retention outside the setting's range and removes nothing; L5 a rollback no longer keeps an active archive directory that holds no file at all (empty or only empty subdirectories; anything with a file is kept as `before-`: round-2 R1; it is removed, and `kept_archive` is named only when something was kept); L7 "read-only lineage" became "private files, never written by Litestream"; L8 `pick_lineage` is gone, exact-cutoff and take-dry-run byte-for-byte tests added. **Follow-ups, not built:** R2 (if the new server was rolled back before Litestream made a snapshot, no `before-` lineage bounds the gap, so the gap runs to the next archive and the refusal's "nothing was written then" is too strong; fix: take the move's restore moment from the audit row of `install.restored` with kind `move`), R3 (`check_job`'s `int(get_setting(...))` runs before `prune_kept`'s range check: a non-number stored value is not a `WalArchiveError`), R4 (with the active archive unreadable, a moment in an earlier bounded gap is refused too: over-strict, safe), L4 (`prune_kept` runs `litestream ltx` on every kept lineage each minute: skip reading a lineage whose name time is far past the cutoff) and L6 (a prune can remove a lineage a rollback's prepare or a bundle is reading at the cutoff: fail-fast, no data loss).
- **Built (follow-ups of brief 3, branch `b6-followups`).** R2: `rollback._move_restores` reads the audit log's `install.restored` rows of kind `move` (`_live_facts` returns them as `move_restores`), and `pick(directory, at, restores)` ends a moved lineage's gap at the first of them at or after the lineage's move time; `meta.restored_at` is no longer read (a later rollback overwrote it, which turned the gap back into "no archive covers"), and an unreadable row is a `RollbackError`. R3 + L4: `wal_archive.prune_due(conn)` (called by `check_job`) lists the kept lineages at most once per `PRUNE_EVERY` (1 h, stamped in runner_state `wal_pruned_at` after a pass that succeeded; a failed pass is not stamped, so it fails again at the next check and the D-366 streak holds) and turns a retention that is not a number into a `WalArchiveError`. Catch-up child: `wal_archive.spawn_child` starts Litestream with `PR_SET_PDEATHSIG` = SIGKILL (`_die_with_parent`, parent checked by pid), so a move killed on the host cannot leave Litestream running on the fenced database; tested with a real parent that is SIGKILLed. Window guard: `rollback.schedule_of(db)` reads `window_days`, `session_hours` and `window_tz` from the `--db` (read-only, `actions.effective_setting`) and `rollback()`, `move._preflight` and `move.move` use it when no `cfg` is given (before, a one-off container whose /app/data was not the --db's folder used the code defaults). R4 and L6 stay as they were; `kept_archive` was already None unless something was kept (checked, nothing to change).
  **Open (found, not built):** a move process killed on the host (not in a `--rm` container) leaves its Litestream child running (review L6); one `catch_up` poll can overshoot the bound by a restore (`RESTORE_TIMEOUT`).

- **The rehearsal (§7.3), measured 17.12. on a copy of the live data** (aarch64 host, image `13877ea`'s Litestream 0.5.18, scratch on the same volume; the input bundle made by `backup.py create --with-wal-archive` in a one-off container with the live data folder `:ro`). Input bundle: 1.30 GB (DB snapshot + the live archive, 2.06 GB in 3,093 files, window 10 days), made in 4 min 47 s including the container start. Run in-process by `test_move.Rehearsal` (12 scripted writes every 10 s, Litestream as the old server's child, a frame left unarchived, `no_session_check`), once per choice; both passed: the old copy refuses a write with kind `fence` and the move words, reads go on, `fence-status` exits 77, `unfence` gives the writes back; the new copy has the bundle's row counts, opens the master key, is paused with the move reason, and differs from the old copy in `audit_log`, `meta`, `runner_jobs`, `runner_state`, `settings` only (what `install.moved` and `install.restored` write); no push (`notify.push` was a recorder).

  | | take | leave |
  |---|---|---|
  | `create --move` (whole) | 245 s | 45.9 s |
  | `catch_up` (Litestream start to the proof) | 27.3 s | none |
  | move bundle | 1.33 GB | 60 MB |
  | `verify` of the bundle | 33.8 s | 4.1 s |
  | `restore` on the new server | 44.8 s (2.23 GB of archive laid down as `wal-archive.moved-<utc>`) | 15.6 s |
  | `rollback --at` a moment before the move, `--across-move` | 96.2 s; the same tables as the old server's own restore of that moment (`tasks`, `task_events`, `projects`) | refused: "no WAL archive covers ...", the window named |
  | restore of the source bundle into the old copy | 55.8 s | 60.2 s |

  `CATCH_UP_S` stays 120 s: 27 s on the live-size archive (the old copy's active archive was the live one, renamed from its restored lineage; Litestream carried on from it and the proof, a restore of its newest moment equal to the database, held). The bundle with the archive is about 20 times the one without; a move needs free space of about twice the archive plus the bundle on the old server (`_check_space`) and the archive once more on the new one.

Briefs 1 and 2 both touch `backup.py` and `actions.py`: never in parallel (the repo rule for `store.py` applies to them too here). Brief 3 needs both.

## 9. Risks
- **A forgotten writer on the old server.** Any process that writes without `store` (a script with raw `sqlite3.connect`) is not fenced. B5's `LongLived` enumeration covers the known ones; brief 2 extends it to every `sqlite3.connect(` with write intent in the repo (the backup/restore code itself excepted).
- **The fence file deleted by hand** ends the fence silently. Mitigation: `maintenance end` refuses a move fence, `unfence` is audited; the old DB keeps `meta.moved_at`, and `install.moved` is in its audit log. A second fence inside the DB (refused writes by trigger) was considered and not taken: it would need a write to lift it, through the fence it stands for.
- **Litestream's own writes.** Litestream writes its `_litestream_*` bookkeeping into the DB outside `store`; that's why the catch-up runs before the snapshot and the digest leaves those tables out. The snapshot is taken after Litestream exited.
- **Live sessions on the old host.** The fence stops AFClaude's writers, not a tmux session in the middle of a turn (Claude sessions run on the host, D-164); a session left running can still push to a repo or rotate the Claude login (D-174's warning). The session check and `--live-sessions-saved` make it the user's explicit confirmation; the automatic save prompt is 7b's.
- **Rollback across the move** brings back the old server's state of that time (once 5d's path map exists, its paths). Hence `--across-move`; the dry run says it.
- **Disk.** "Take" needs the archive twice on the old server during `create` (copy + tarball) and, on the new one, the carried lineage beside the new archive for one window. Both are checked before anything changes (`_check_space` on the old server; the restore checks free space for the extracted members).
- **Same bundle restored twice** (two new servers) can't be detected; the guide and the result say "once".
- **B5 names may still change** in its fix round (e.g. `_restored`, `_fenced_elsewhere`, the entrypoint's 76 branch): each brief starts by re-reading merged B5.

## 10. Questions and flags for the owner

**Answered (D-381: "Yes, ask for a password"; built with 5d X4):** Once the move file also holds your Claude login (D-174: included unless you untick it), should that file be protected with a password you type when you make it and again on the new server? Your daily backup files have no password (D-287, because they never leave the server), but a move file is meant to be copied to another machine, and whoever has it could use your Claude account. 5d's plan still assumes the password step that D-287 dropped, so 5d needs this answer.

**Task-manager calls in this plan (flag, no owner decision changed):**
- D-375 on the command line: asked on a terminal with "take" as Enter; without a terminal the flag is required (no silent default, because the user decides).
- A restored move bundle always starts paused, whatever `restore_starts_paused` says (D-173's words; same reading as B5's rollback).
- Every bundle (daily ones too) carries the master key once the DB has a key check (5c plan §0); without it a restore can't start at all today.
- The move fence never turns stale, so on a moved-away install a failure is only logged, never alerted (B5's fence exception extended for good; D-235 / D-282 otherwise unchanged).
- Daily bundles stay on the old server; kept undo-history lineages older than the retention are removed by `wal_check` (D-175 / D-349's window).
