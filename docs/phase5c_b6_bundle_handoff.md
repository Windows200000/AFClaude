# B6 brief 1 (bundle format 2, restore of a move bundle): state and hand-off

Branch `5c-b6-bundle`. Built: `backup.py` (format 2, `create(kind=)`, master key member, kept lineages, `content_digest`, move
archive check, `_check_manifest` / `_read` / `restore` per plan 4.1-4.2), `rollback.settle_runner`, `actions.install_restored`
(kind move always paused). Tests in `test_backup.py` (MasterKey, Format2, KeptLineages) pass; mypy passes.

Left (not built):
- Real-binary tests in `test_rollback.WithArchive` (run with AFCLAUDE_LITESTREAM): a move bundle with the archive restores and
  `at` works; an archive that did not catch up fails `create(kind="move", with_archive=True)` with no `.partial`; kept lineages
  inside the window are carried, one older than the retention (patch `store._utcnow` +30 days) is left behind; restored lineage
  names (`wal-archive.moved-<utc>` plus kept ones under their own names); an existing target lineage and a stray
  `wal-archive.junk` dir are refused; a tampered kept member is refused.
- Full suite + the read-only `verify` of one real daily bundle (format 1) from the live backups dir.
- Docs: README file table if needed (no new module in brief 1).
Notes: `restore` takes the runner/web locks (hold_locks wait=0) for every kind and removes the lock files it made at the end
(an existing test lists the data folder). Settling the runner state is for kind move only (a daily restore is unchanged).
Kept lineages are carried for any `with_archive` bundle, not only moves.
