#!/usr/bin/env python3
"""`afclaude key rotate` (phase 6a S11, docs/phase6a_plan.md §3.7): a new master key for every sealed value.

The services must be stopped: refused while any process holds the key (masterkey.lock_users) or the runner or web
lock. The order makes a cut at any point safe (kill, full disk, database error):
  1. the new key is written to <data>/master.key.new, whole or not at all;
  2. one transaction re-seals every sealed value and records the new key's check (action masterkey.rotate);
  3. master.key.new is renamed over master.key.
A cut before 2 has committed leaves the old key with the old values: the next run drops the leftover and starts
over. A cut between 2 and 3 leaves the new values with the new key in master.key.new, on which the services refuse
to start: the next run renames it. A database that matches neither key is refused and nothing is touched.

Backups made before a rotation carry their own (old) key and restore with it (D-379, D-161); for the same reason a
rotation does not revoke them: after a leaked key the second factors have to be set again too.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import sqlite3
import sys
from typing import Any

import actions
import identity
import masterkey
import rollback
import store

ENV_HELP = ("the master key comes from ${env}, which AFClaude cannot rewrite, so it does not rotate it. To rotate: "
            "1. stop the services; 2. write the value of ${env} into {key} (mode 600, owned by the user that runs the "
            "services) and remove ${env} from their environment; 3. run `afclaude key rotate` again; 4. keep the key "
            "in that file, or put the file's new content into ${env} and delete the file; then start the services")


class RotateError(Exception):
    """The rotation was refused or could not finish; the message says what state is left."""


def _sync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_new(data_dir: str, key: bytes) -> None:
    """Put the new key into NEW_KEY_FILE (0600, synced): the file is either whole or not there."""
    path = os.path.join(data_dir, masterkey.NEW_KEY_FILE)
    tmp = path + ".tmp"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)                              # a cut-off write's leftover
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write((masterkey._b64(key) + "\n").encode("ascii"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _sync_dir(data_dir)
    except BaseException:
        with contextlib.suppress(OSError):          # the error itself is raised; a leftover is dropped next run
            os.unlink(tmp)
        raise


def _install(data_dir: str) -> None:
    """The new key becomes the key."""
    os.replace(os.path.join(data_dir, masterkey.NEW_KEY_FILE), os.path.join(data_dir, masterkey.KEY_FILE))
    _sync_dir(data_dir)


def _drop_uncommitted(db: str, data_dir: str, old_check: str) -> None:
    """After a failed re-seal: remove the new key if the database is certainly still on the old one. When that
    cannot be read, the file stays (it may be the only copy of the key the database needs) and the next run
    decides; the caller raises the failure either way."""
    with contextlib.suppress(Exception):
        conn = store.connect(db)
        try:
            unchanged = store.get_meta(conn, masterkey.CHECK_META) == old_check
        finally:
            conn.close()
        if unchanged:
            os.unlink(os.path.join(data_dir, masterkey.NEW_KEY_FILE))


def _reseal(conn: sqlite3.Connection, old: bytes, new: bytes) -> list[list[Any]]:
    """[[credential id, sealed now, sealed under `new`]] for every sealed row; one that the current key cannot
    open stops the rotation before anything is written."""
    values: list[list[Any]] = []
    for row in store.sealed_credentials(conn):
        purpose, context = masterkey.SEALED_KINDS[row["kind"]], str(row["user_id"])
        try:
            plain = masterkey.open_with(old, purpose, row["secret"], context)
        except masterkey.MasterKeyError as e:
            raise RotateError(f"credential row {row['id']} (user {row['user_id']}, {row['kind']}) can't be opened "
                              f"with the current key: {e}; nothing was changed") from e
        values.append([row["id"], row["secret"], masterkey.seal_with(new, purpose, plain, context)])
    return values


def _rotate(conn: sqlite3.Connection, db: str, data_dir: str, actor: str) -> dict[str, Any]:
    have = store.get_meta(conn, masterkey.CHECK_META)
    if have is None:
        raise RotateError("this database has no master key yet (the services make it at their first start): "
                          "nothing is sealed, nothing to rotate")
    actions.require_allowed(conn, "masterkey.rotate", {}, actor)    # before any file changes
    pending = masterkey.pending_key(data_dir)
    if pending is not None and masterkey.check_value(pending) == have:
        _install(data_dir)                          # the earlier run committed and was cut off before the rename
        return {"finished": True, "key_id": masterkey.key_id(pending), "resealed": None}
    key_path = os.path.join(data_dir, masterkey.KEY_FILE)
    old = masterkey.file_key(data_dir)
    if old is None:
        raise RotateError(f"there is no {key_path}: if the key comes from ${masterkey.ENV} where the services run, "
                          "see the instructions this command gives with that variable set; nothing was changed")
    if masterkey.check_value(old) != have:
        also = f", nor does {masterkey.NEW_KEY_FILE} of an interrupted rotation" if pending is not None else ""
        raise RotateError(f"{key_path} (id {masterkey.key_id(old)}) does not match the database's master_key_check"
                          f"{also}: put back the key that belongs to this database (or restore a backup, which "
                          "carries its key); nothing was changed")
    if os.stat(key_path).st_uid != os.geteuid():
        raise RotateError(f"{key_path} belongs to another user: run this as the user that runs the services, or they "
                          "could not read the new key; nothing was changed")
    if pending is not None:                         # an earlier run that never committed: its key sealed nothing
        os.unlink(os.path.join(data_dir, masterkey.NEW_KEY_FILE))
    new = os.urandom(masterkey.KEY_BYTES)
    values = _reseal(conn, old, new)
    _write_new(data_dir, new)
    conn.execute("PRAGMA synchronous=FULL")         # the commit must be on disk before the old key is replaced
    try:
        actions.perform(conn, "masterkey.rotate", {"old_check": have, "check": masterkey.check_value(new),
                                                   "key_id": masterkey.key_id(new), "values": values},
                        actor=actor, via="cli")
    except BaseException:
        _drop_uncommitted(db, data_dir, have)
        raise
    _install(data_dir)
    return {"finished": False, "key_id": masterkey.key_id(new), "resealed": len(values)}


def rotate(db: str, actor: str) -> dict[str, Any]:
    """Rotate the master key of the install whose database is `db`, or finish a cut-off rotation.
    -> {finished (only a cut-off one was finished), key_id (the key in use now), resealed (None when finished)}."""
    data_dir = os.path.dirname(os.path.abspath(db))
    if os.environ.get(masterkey.ENV, "").strip():
        raise RotateError(ENV_HELP.format(env=masterkey.ENV, key=os.path.join(data_dir, masterkey.KEY_FILE)))
    if not os.path.isfile(db):
        raise RotateError(f"there is no database {db}: is the data folder mounted?")
    fence = store.fence_read(db)
    if fence is not None:
        raise RotateError("a maintenance is running: " + store.fence_message(fence))
    fds = [masterkey.lock_users(data_dir, exclusive=True)]
    try:
        try:
            fds += rollback.hold_locks(data_dir, wait=0)
        except rollback.RollbackError as e:
            raise RotateError("a service is running (its lock in the data folder is held): stop the services "
                              "first") from e
        conn = store.connect(db)
        try:
            return _rotate(conn, db, data_dir, actor)
        finally:
            conn.close()
    finally:
        for fd in fds:
            os.close(fd)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="afclaude key", description="the install's master key")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("rotate", help="a new master key for every sealed value; the services must be stopped")
    p.add_argument("--db", help="the database (default: this install's)")
    args = ap.parse_args(argv)
    db = args.db or store.current_db()
    try:
        out = rotate(db, identity.cli_actor(db))
    except (RotateError, masterkey.MasterKeyError, store.DBError, ValueError) as e:     # ValueError: a refused write
        print(f"afclaude key rotate: {e}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as e:
        print(f"afclaude key rotate: {type(e).__name__}: {e}. Nothing is lost: run it again, it finishes or starts "
              "over; the services refuse to start while a rotation is half done", file=sys.stderr)
        return 1
    if out["finished"]:
        print(f"the interrupted rotation is finished: the database and {masterkey.KEY_FILE} are on key id "
              f"{out['key_id']}. Start the services again.")
    else:
        print(f"master key rotated: {out['resealed']} sealed value(s) re-sealed, new key id {out['key_id']}. Start "
              "the services again. Sign-ins that were half way start over, and the sign-in rate limits start afresh.\n"
              "Backups made before carry the old key and restore with it; this does not revoke them. If the old key "
              "leaked, also set the second factors again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
