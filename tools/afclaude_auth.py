#!/usr/bin/env python3
"""Server-side upkeep of the dashboard's sign-in (docs/phase6b_plan.md §3.2).

    afclaude auth mds-refresh    fetch and check the FIDO metadata list that tells a security key from a synced
                                 passkey (the runner does it daily; FIDO allows one fetch an hour)
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import actions  # noqa: E402
import identity  # noqa: E402
import store  # noqa: E402


def mds_refresh(db_path: str | None) -> int:
    from dashboard import mds_cache        # late: it needs the dashboard's packages (fido2, httpx2)
    conn = store.connect(os.path.abspath(db_path or store.current_db()))
    try:
        who = identity.resolve(conn, os.environ)
        result = mds_cache.refresh(conn, actor=who.actor, via="cli", autonomous=who.autonomous,
                                   session=who.session)
    finally:
        conn.close()
    print(f"FIDO metadata list: serial {result.serial}, {result.outcome}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", dest="db_path", default=None, help="database path (default: the data folder's)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("mds-refresh", help="fetch and check the FIDO metadata list")
    args = parser.parse_args(argv)
    try:
        return mds_refresh(args.db_path)
    except Exception as exc:        # noqa: BLE001 - every failure is the command's error, with a non-zero exit
        print(f"afclaude auth: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
