# B6 brief 1 (bundle format 2, restore of a move bundle): state and hand-off

Branch `5c-b6-bundle`. Built: `backup.py` (format 2, `create(kind=)`, master key member, kept lineages, `content_digest`, move
archive check, `_check_manifest` / `_read` / `restore` per plan 4.1-4.2), `rollback.settle_runner`, `actions.install_restored`
(kind move always paused). Tests in `test_backup.py` (MasterKey, Format2, KeptLineages) pass; mypy passes.

Done since: real-binary tests in `test_rollback.WithArchive` (move bundle restore and `at`, not-caught-up refusal with nothing
left, kept lineages inside/outside retention, lineage names, existing target lineage, stray `wal-archive.junk`, tampered kept
member); full suite 3650 tests OK (31 skipped); read-only `verify` of a live daily bundle (format 1) OK.
Open: `settle_runner` for daily restores (left as it is).
Notes: `restore` takes the runner/web locks (hold_locks wait=0) for every kind and removes the lock files it made at the end
(an existing test lists the data folder). Settling the runner state is for kind move only (a daily restore is unchanged).
Kept lineages are carried for any `with_archive` bundle, not only moves.
