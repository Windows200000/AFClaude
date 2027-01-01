#!/usr/bin/env python3
"""Failing health checks reach AFClaude's task-manager inside its turn (D-717, task #175). mypy --strict.

The PostToolUse hook (this file run as a script, after every tool call) and hooks/delegation_reminder.py (with the
next prompt) ask notice() for what changed since the task-manager was last told. The checks are those of the health
page: host_checks, and the backup problems (backup_problems: a row appears by the failing job's own rule, e.g. the
WAL check only after several failures in a row, D-366). A failure is told once, and once more when it is solved; a
warning once when it is new, one line, never when it ends. What was told is a row of health_told, claimed through the
`health.tell` action, so two hooks at the same moment tell it once; the claim comes last, after the text is built.

The same hook hands over the line of the pace watch (pace_line; D-698) to the run's session.

Cheap: one read-only query (stdlib only) when nothing is to tell; the repo's modules load only when something is.
Only the task-manager of AFClaude's own project gets it: no subagent, no other session. A database that is busy,
down or unopenable says nothing and fails nothing (D-331): the next call tries again; any other error is shown
where the notice would appear.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.abspath(__file__))
# (name, status, since, detail, fix, mark told before): every check whose state differs from what was told. A check's
# status is its episode's (a skip is no result); a mark is "<fail|warn>:<since>"; a fail mark of a check that is ok or
# gone means solved.
PENDING_SQL = """
WITH c(name, status, since, detail, fix) AS (
    SELECT name, coalesce(episode_status, status), since, detail, fix FROM host_checks
    UNION ALL SELECT 'backup:' || source, 'fail', since, subject, '' FROM backup_problems)
SELECT c.name, c.status, c.since, c.detail, c.fix, t.mark FROM c LEFT JOIN health_told t ON t.name = c.name
 WHERE (c.status IN ('fail', 'warn') AND t.mark IS NOT c.status || ':' || c.since)
    OR (c.status = 'ok' AND t.mark LIKE 'fail:%')
UNION ALL SELECT name, 'ok', '', '', '', mark FROM health_told
 WHERE mark LIKE 'fail:%' AND name NOT IN (SELECT name FROM c)
"""
READ_BUSY = 0.1     # seconds the read-only look waits for a lock
BUSY = 0.5          # seconds each wait of the claim (the prompt hook's timeout is 5 s)
TEXT_MAX = 200      # characters of a check's result and of its fix line
HEADER = "AFClaude health page (information only, carry on with your work):"
BERLIN = ZoneInfo("Europe/Berlin")


def db_path() -> str | None:
    """The database file ($AFCLAUDE_DB, else the data folder's), None when there is none to read."""
    db = os.environ.get("AFCLAUDE_DB")
    if not db:
        sys.path.insert(0, REPO)
        import datadir
        try:
            db = os.path.join(datadir.data_dir(), "afclaude.db")
        except datadir.DataDirError:
            return None
    return db if os.path.isfile(db) else None


def _short(text: str) -> str:
    text = " ".join(text.split()).rstrip(".")
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 3] + "..."


def _since(iso: str) -> str:
    at = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(BERLIN)
    return f"{at:%H:%M}" if at.date() == datetime.now(BERLIN).date() else f"{at:%d.%m. %H:%M}"


def _change(row: tuple[Any, ...]) -> tuple[str, str | None, str | None, str]:
    """A pending row -> (name, mark told before, mark to store (None: forget), its line)."""
    name, status, since, detail, fix, old = row
    label = f"backup ({name[7:]})" if name.startswith("backup:") else name
    failed = old is not None and old.startswith("fail:")
    if status == "ok":
        return name, old, None, f"Health check solved (it was failing): {label}."
    mark = f"{status}:{since}"
    result = f" {_short(detail)}." if detail else ""
    if status == "warn":
        lead = "no longer failing, now a warning" if failed else "warning"
        return name, old, mark, f"Health check {lead} since {_since(since)}: {label}.{result}"
    hint = f" Fix: {_short(fix)}." if fix else ""
    return name, old, mark, f"Health check failing since {_since(since)}: {label}.{result}{hint}"


def notice(session: str | None, db: str | None = None) -> str:
    """The health changes the task-manager `session` was not told yet, marked told; '' for none, for any other
    session and for a database that is busy or down."""
    db = db or db_path()
    if not session or db is None:
        return ""
    try:
        ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=READ_BUSY)
        try:
            if not ro.execute(PENDING_SQL).fetchone():
                return ""
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):       # not migrated yet: the connect below adds it
                raise
        finally:
            ro.close()
        sys.path.insert(0, REPO)
        import actions
        import permissions
        import store
        try:
            with store.quick_waits(BUSY):
                conn = store.connect(db)
                try:
                    pid = store.manager_project(conn, session)
                    if pid is None or pid != permissions.afclaude_project_id(conn):
                        return ""
                    changes = [_change(tuple(r)) for r in conn.execute(PENDING_SQL)]
                    if not changes:
                        return ""
                    told = set(actions.perform(conn, "health.tell", {"changes": [list(c[:3]) for c in changes]},
                                               actor="runner:hook", via="runner")["told"])
                finally:
                    conn.close()
        except store.DBError:
            return ""
    except (sqlite3.Error, OSError):
        return ""
    lines = [c[3] for c in changes if c[0] in told]
    return "\n".join([HEADER] + lines) if lines else ""


def pace_line(session: str | None) -> str:
    """D-698: the line of the pace watch waiting for `session` (pace_watch.take), once; a database that is busy or down
    leaves it for the next call."""
    sys.path.insert(0, REPO)
    import pace_watch
    try:
        return pace_watch.take(session, db_path(), BUSY)
    except (sqlite3.Error, OSError):
        return ""
    except Exception as e:      # noqa: BLE001 - told from any other error only once store is loaded (as in notice())
        import store
        if isinstance(e, store.DBError):
            return ""
        raise


def main() -> int:
    """The PostToolUse hook: the payload on stdin, additionalContext on stdout when there is something to tell."""
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict) or payload.get("agent_id"):      # a subagent's call: not the task-manager's
            return 0
    except Exception as e:      # noqa: BLE001 - shown where the notice would appear (D-235, D-331), the call goes on
        payload, parts = {}, [f"AFClaude: the hook after a tool call failed: {type(e).__name__}: {e}"]
        print(parts[0], file=sys.stderr)
    else:
        parts = []
    for what, part in (("health notice", notice), ("pace line", pace_line)):
        try:
            parts.append(part(payload.get("session_id")))
        except Exception as e:      # noqa: BLE001 - as above
            parts.append(f"AFClaude: the {what} failed: {type(e).__name__}: {e}")
            print(parts[-1], file=sys.stderr)
    text = "\n".join(filter(None, parts))
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
