"""AFClaude settings accessor + local machine identity (D-146, docs/dashboard_design/07_data_model.md §7.4).

Settings: everything the dashboard can change (window, budget, pacing, dispatcher timings)
lives in the DB `settings` table, typed in actions.SETTINGS with its code default (D-169).
Every runner reads it through ONE accessor, setting(name): the saved value, else the code
default (DB > code default; no file and no env overrides a setting). A long-running runner
re-reads per loop (schedule.py reads the window settings on every call). If the DB can't be read, setting() logs it once
and returns the code default (the full DB error path is phase 2a step 3, §7.8 / D-171).

Machine identity stays in the local file data/afclaude.json (gitignored; or $AFCLAUDE_CONFIG;
template afclaude.example.json): trust_root, the dashboard block. The task-managers' sessions are
not machine identity: they are the registry in the DB (projects.manager_session, phase 3b; the
local file's manager_session setting is retired since 3b S6, and nothing reads it).

One-time import (phase 2a): tunables still found in data/afclaude.json, data/dispatcher.json
or (the pacing keys) the user model are imported into the DB on first use through
actions.py (action setting.import, audit actor runner:import, D-154) and then removed from
the file (the user model: from its DB record, D-161; telemetry.py); identity keys stay. Idempotent: a file without tunables is not touched, a key the
DB already has keeps the DB value. `python3 afclaude_config.py [import]` shows the effective
settings (or runs the import now).
"""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# the other files whose tunables are imported once (same paths as dispatcher.py / pacing.py)


def config_file() -> str:
    """The machine identity file: $AFCLAUDE_CONFIG, else afclaude.json in the data directory (AFCLAUDE_DATA, no default; phase 5e
    G1: the data folder is not next to the code). Looked up when used, so importing needs no data directory; a module
    attribute assigned by a test wins."""
    pinned = globals().get("CONFIG_FILE")
    if pinned:
        return str(pinned)
    env = os.environ.get("AFCLAUDE_CONFIG")
    if env:
        return env
    import store
    return os.path.join(store.data_dir(), "afclaude.json")


def dispatcher_config_file() -> str:
    """data/dispatcher.json in the data directory (AFCLAUDE_DATA, no default: store.data_dir raises when unset;
    looked up when used, so importing this module needs no data directory). A module attribute assigned by a test wins."""
    pinned = globals().get("DISPATCHER_CONFIG_FILE")
    if pinned:
        return str(pinned)
    import store
    return os.path.join(store.data_dir(), "dispatcher.json")


def user_model_file() -> str:
    """data/user_model.json in the data directory (see dispatcher_config_file)."""
    pinned = globals().get("USER_MODEL_FILE")
    if pinned:
        return str(pinned)
    import store
    return os.path.join(store.data_dir(), "user_model.json")


def __getattr__(name: str) -> str:
    """`afclaude_config.USER_MODEL_FILE` and `DISPATCHER_CONFIG_FILE` are resolved when read, not at import."""
    if name == "CONFIG_FILE":
        return config_file()
    if name == "USER_MODEL_FILE":
        return user_model_file()
    if name == "DISPATCHER_CONFIG_FILE":
        return dispatcher_config_file()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


SESSION_LENGTH = timedelta(hours=5)          # one Claude session-limit window (code constant; schedule.py reads session_hours)
BERLIN = ZoneInfo("Europe/Berlin")           # log time stamps (the windows are in window_tz: schedule.py)
USAGE_MODELS = ("pacing", "linear")
RESERVE_THRESHOLD_RANGE = (50.0, 99.0)


# ---- logging: runners point LOG at their own log; each distinct problem is logged once per
# process (until a read works again), so a 30-s loop does not flood the log.

LOG: Optional[Callable[[str], Any]] = None
_LOGGED: set = set()


def _log(msg: str) -> None:
    if msg in _LOGGED:
        return
    _LOGGED.add(msg)
    try:
        if LOG is not None:
            LOG(msg)
        else:
            sys.stderr.write(f"[{datetime.now(BERLIN):%Y-%m-%d %H:%M:%S %Z}] {msg}\n")
    except Exception:   # noqa: BLE001 - logging must never take a runner down
        pass


# ---- the settings accessor

def _db_path() -> str:
    import store
    return store.DB_PATH


def _read_conn() -> sqlite3.Connection | None:
    """A read-only connection to the existing DB (never creates it, never runs the schema
    init). None if there is no DB file."""
    path = _db_path()
    if not os.path.isfile(path):
        return None
    conn = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=rw", uri=True, timeout=10)
    if hasattr(conn, "setconfig"):        # not the last close that deletes the WAL under Litestream (store.keep_wal_on_close)
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def settings(*names: str) -> dict[str, Any]:
    """{name: effective value} for the given settings (all of actions.SETTINGS if none),
    read in one connection: the saved value, else the code default. Never raises for a DB
    problem: it logs it and uses the code defaults. An unknown name is a ValueError."""
    import actions
    keys = list(names) or list(actions.SETTINGS)
    specs = {k: actions._setting_spec(k) for k in keys}
    _import_once()
    out = {k: s.default() for k, s in specs.items()}
    try:
        conn = _read_conn()
    except sqlite3.Error as e:
        _log(f"settings: database {_db_path()} unreadable ({type(e).__name__}: {e}); using the code defaults")
        return out
    if conn is None:
        _log(f"settings: no database at {_db_path()}; using the code defaults")
        return out
    try:
        for k in keys:
            value, source = actions.effective_setting(conn, k)
            if source.startswith("invalid"):
                _log(f"settings: the saved {k} is {source}; using the code default {value!r}")
            out[k] = value
    except (sqlite3.Error, ValueError) as e:   # ValueError: a row with broken JSON
        _log(f"settings: database {_db_path()} unreadable ({type(e).__name__}: {e}); using the code defaults")
        return {k: s.default() for k, s in specs.items()}
    finally:
        conn.close()
    _LOGGED.clear()                     # healthy again: a new problem is logged again
    return out


def setting(name: str) -> Any:
    """THE accessor for one setting: the DB value, else the code default (see settings())."""
    return settings(name)[name]


def _install_pause(conn: sqlite3.Connection) -> dict[str, Any]:
    """The install-wide pause (settings automation_paused / _reason) from an open connection."""
    import actions
    import store
    paused, src = actions.effective_setting(conn, "automation_paused")
    reason, _ = actions.effective_setting(conn, "automation_paused_reason")
    row = store.get_setting_row(conn, "automation_paused")
    if src.startswith("invalid"):
        return {"paused": True, "reason": f"the saved automation_paused is {src}", "since": None, "by": None}
    return {"paused": bool(paused), "reason": reason or None,
            "since": row["updated_at"] if row else None, "by": row["updated_by"] if row else None}


def _project_pauses(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The projects paused now (store.project_pauses) as {project, name, reason, since, by}. A
    database whose project_pauses table does not exist yet (the additive table is created by the
    next store.connect()) has none."""
    import store
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_pauses'").fetchone():
        return []
    return [{"project": r["project_id"], "name": r["name"], "reason": r["reason"], "since": r["updated_at"],
             "by": r["updated_by"]} for r in store.project_pauses(conn)]


def automation_pauses() -> dict[str, Any]:
    """Every pause (D-234/D-235, D-244), read strictly (a DB that can't be read counts as PAUSED
    install-wide): {"install": {paused, reason, since, by}, "projects": [{project (id), name,
    reason, since, by}, ...] (the projects paused now, by rank)}."""
    install: dict[str, Any] = {"paused": True, "reason": None, "since": None, "by": None}
    try:
        conn = _read_conn()
        if conn is None:
            return {"install": dict(install, reason=f"no database at {_db_path()}"), "projects": []}
        try:
            return {"install": _install_pause(conn), "projects": _project_pauses(conn)}
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - unreadable = paused (the safe side)
        return {"install": dict(install, reason=f"the pause setting could not be read ({type(e).__name__}: {e})"[:300]),
                "projects": []}


def automation_pause(project: object = None, session: str | None = None) -> dict[str, Any]:
    """The pause switch for one runner check (D-234/D-235, D-244), read strictly: unlike
    settings(), a DB that can't be read counts as PAUSED (never the code default "not paused").
    Paused = the install-wide pause (automation_paused) OR the pause of the check's project:
    `project` (id or name) or the project `session` is the task-manager of (store.session_project;
    a session that manages no project has only the install-wide one). Neither given: only the
    install-wide one. -> {paused, reason, since, by, scope ("install" | "project" | None),
    project (the project's name, or None)}: while both are set, the install-wide one's since / by
    and both reasons; an unknown `project` counts as paused."""
    import store
    out: dict[str, Any] = {"paused": True, "reason": None, "since": None, "by": None, "scope": "install",
                           "project": None}
    try:
        conn = _read_conn()
        if conn is None:
            return dict(out, reason=f"no database at {_db_path()}")
        try:
            install = _install_pause(conn)
            pr = None
            if project is not None:
                pr = store.get_project(conn, project)
                if pr is None:
                    return dict(out, reason=f"no project {project!r} to read the pause of")
            elif session:
                pr = store.session_project(conn, session)
            mine = next((p for p in _project_pauses(conn) if pr is not None and p["project"] == pr["id"]), None)
        finally:
            conn.close()
    except Exception as e:   # noqa: BLE001 - unreadable = paused (the safe side)
        return dict(out, reason=f"the pause setting could not be read ({type(e).__name__}: {e})"[:300])
    name = pr["name"] if pr is not None else None
    if install["paused"]:
        reason = install["reason"]
        if mine is not None:
            reason = f"{reason or 'no reason given'} | project {name}: {mine['reason'] or 'no reason given'}"
        return dict(install, reason=reason, scope="install", project=name)
    if mine is not None:
        return {"paused": True, "reason": mine["reason"], "since": mine["since"], "by": mine["by"],
                "scope": "project", "project": name}
    return dict(install, scope=None, project=name)


# ---- typed views the runners use

def last_mile_setting() -> str | float:
    """The last stretch before the weekly reset: "auto" (default: min(ceil(session windows of
    quota left), 2) x SESSION_LENGTH, see pacing.py) or a number of hours >= 0 (0 = off)."""
    v = setting("last_mile_hours")
    return "auto" if v == "auto" else float(v)


def last_stretch_target() -> float:
    """The weekly % the last stretch fills the week to (D-368: last_stretch_target_pct, 90..100,
    default 99); the night's session_stop_pct doesn't apply there."""
    return float(setting("last_stretch_target_pct"))


def week_goal() -> Any:
    """The stored goal "the week full by a set date" (D-681: week_goal.Goal), None without one. Unlike a setting it has
    no default to fall back to: a row or a database that can't be read raises (D-235: the owner's reserve would be
    filled)."""
    import actions
    import week_goal as wg
    conn = _read_conn()
    if conn is None:
        return None
    try:
        return wg.parse(actions.week_goal_row(conn))
    finally:
        conn.close()


def abnormal_periods() -> list[tuple[datetime, datetime, str]]:
    """The periods that are no measure of a normal week (D-693, stage_eta.abnormal_periods), [] without a database.
    A saved value that fails its check raises (D-235)."""
    import stage_eta
    conn = _read_conn()
    if conn is None:
        return []
    try:
        return stage_eta.abnormal_periods(conn)
    finally:
        conn.close()


def week_aim(reset: datetime, now: datetime, ratio: Any) -> Any:
    """What the week that resets at `reset` is paced toward (week_goal.Aim): the stored goal, else the reset and the
    week target. ratio: weekly % per session %, or a function that reads it (only called for a reserve in sessions)."""
    import week_goal as wg
    return wg.resolve(week_goal(), reset, now, ratio, last_stretch_target())


def usage_model() -> str:
    """Which weekly budget model keepalive.budget_eval() uses: "pacing" (pacing.py, default)
    or "linear" (the original rule, also pacing's error fallback)."""
    return str(setting("usage_model"))


def reserve_threshold_setting() -> tuple[str | float, str]:
    """The night gate's threshold (pacing.py): -> ("auto", "dynamic") (default: one session
    window left, 100 - the measured full-session weekly cost) or (pct in 50..99, "override")."""
    v = setting("reserve_threshold")
    return ("auto", "dynamic") if v == "auto" else (float(v), "override")


def reserve_threshold_value() -> str | float:
    """The setting as one value: "auto" or a %."""
    return reserve_threshold_setting()[0]


def pacing_params() -> dict[str, Any]:
    """pacing.py's yield / guard parameters: {idle_min, min_gap, session_cap, last_mile_yield}."""
    s = settings("pacing_idle_min", "pacing_min_gap", "pacing_session_cap", "pacing_last_mile_yield")
    return {"idle_min": s["pacing_idle_min"], "min_gap": s["pacing_min_gap"],
            "session_cap": s["pacing_session_cap"], "last_mile_yield": s["pacing_last_mile_yield"]}


# ---- machine identity (dashboard design §7.3), the local file. Committed template with
# placeholders: afclaude.example.json. No path is baked in (phase 5e G3, D-187): trust_root is the local file's, else the
# working_root setting.
EXAMPLE_FILE = os.path.join(HERE, "afclaude.example.json")


class ConfigError(ValueError):
    """A required machine-identity value is missing from the local config file (D-235: no
    silent fallback to a baked-in default)."""


def _read_json(path: str) -> dict:
    try:
        with open(path) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def load() -> dict[str, Any]:
    """The local file (machine identity), {} if missing or unreadable."""
    return _read_json(config_file())


def identity(key: str, default: Any = None) -> Any:
    """One value of the local file; `default` if it doesn't have it or it is null."""
    v = load().get(key)
    return default if v is None else v


def _text(key: str, legacy: str) -> str:
    v = identity(key)
    return v.strip() if isinstance(v, str) and v.strip() else legacy


def trust_root() -> str:
    """Only directories below this get the trust-dialog mark / dispatcher task starts: the local file's trust_root, else the
    working_root setting (D-187; the legacy install's root is recorded there by install.legacy_root). Neither is a
    ConfigError (D-235): there is no baked-in place to fall back to."""
    v = identity("trust_root")
    if isinstance(v, str) and v.strip():
        return v.strip()
    root = setting("working_root")
    if isinstance(root, str) and root:
        return root
    raise ConfigError("no working root is chosen yet (the working_root setting) and the local file sets no trust_root: "
                      "name the root explicitly (D-187: no default)")


# ---- the one-time import of file tunables (phase 2a)

AFCLAUDE_TUNABLES = ("window_start", "window_hours", "last_mile_hours", "reserve_threshold", "week_target",
                     "usage_model")
DISPATCHER_TUNABLES = {"idle_cleanup_hours": "cleanup_idle_hours",
                       "finished_grace_minutes": "cleanup_finished_grace_minutes",
                       "verify_minutes": "stall_verify_minutes", "take_over_idle": "stall_take_over_idle"}
# read by nothing any more (D-205/D-206: no task starts, no caps on approved stalls)
DISPATCHER_OBSOLETE = ("session_usage_stop", "max_concurrent", "max_starts_per_window", "launch_failure_limit",
                       "skip_tasks")
PACING_TUNABLES = {"idle_min": "pacing_idle_min", "min_gap": "pacing_min_gap",
                   "session_cap": "pacing_session_cap", "last_mile_yield": "pacing_last_mile_yield"}


def _map_afclaude(d: dict, session_hours: float) -> tuple[dict, dict, list]:
    """data/afclaude.json -> (values {setting: value}, notes {file key: text}, consumed file keys)."""
    values: dict = {}
    notes: dict = {}
    consumed = [k for k in AFCLAUDE_TUNABLES if k in d]
    if d.get("window_start") is not None or d.get("window_hours") is not None:
        start, hours = d.get("window_start") or "23:00", d.get("window_hours")
        hours = 10 if hours is None else hours
        try:
            import actions
            start = actions._hhmm(start)
            if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
                raise ValueError(f"window_hours must be a positive number, got {hours!r}")
            n = max(1, int(round(hours / session_hours)))
            if abs(n * session_hours - hours) > 1e-9:
                notes["window_hours"] = (f"{hours:g} h is not whole {session_hours:g}-h session windows "
                                         f"(D-148): imported as {n} x {session_hours:g} h")
            values["window_days"] = {day: {"start": start, "n": n, "group": "weekly"} for day in actions.DAYS}
        except ValueError as e:
            notes["window_start"] = f"window not imported, invalid: {e} (file had {d.get('window_start')!r} " \
                                    f"x {d.get('window_hours')!r} h)"
    for k in ("last_mile_hours", "usage_model"):
        if d.get(k) is not None:
            values[k] = d[k]
    if d.get("reserve_threshold") is not None:
        values["reserve_threshold"] = d["reserve_threshold"]
        if d.get("week_target") is not None:
            notes["week_target"] = f"legacy, dropped: reserve_threshold is set (file had {d['week_target']!r})"
    elif d.get("week_target") is not None:
        values["reserve_threshold"] = d["week_target"]
        notes["week_target"] = f"legacy week_target {d['week_target']!r} imported as reserve_threshold"
    return values, notes, consumed


def _map_dispatcher(d: dict, session_hours: float) -> tuple[dict, dict, list]:
    values = {DISPATCHER_TUNABLES[k]: d[k] for k in DISPATCHER_TUNABLES if d.get(k) is not None}
    notes = {k: f"obsolete (D-205/D-206), dropped (file had {d[k]!r})" for k in DISPATCHER_OBSOLETE if k in d}
    return values, notes, [k for k in list(DISPATCHER_TUNABLES) + list(DISPATCHER_OBSOLETE) if k in d]


def _pacing_objects(d: dict) -> list:
    """The places pacing params live in a user_model.json: the top level and a "pacing" object."""
    return [d] + ([d["pacing"]] if isinstance(d.get("pacing"), dict) else [])


def _map_user_model(d: dict, session_hours: float) -> tuple[dict, dict, list]:
    """As pacing.py read them: from the "pacing" object if there is one, else the top level."""
    objs = _pacing_objects(d)
    src = objs[-1]
    values = {PACING_TUNABLES[k]: src[k] for k in PACING_TUNABLES if src.get(k) is not None}
    notes = {k: f"ignored before (the pacing object has the parameters), dropped (file had {d[k]!r})"
             for k in PACING_TUNABLES if len(objs) > 1 and k in d}
    return values, notes, sorted({k for obj in objs for k in PACING_TUNABLES if k in obj})


def import_sources() -> list:
    """(path, label, mapper, strip) per file; strip(d, consumed) removes the imported keys."""
    def strip_top(d: dict, keys: list) -> None:
        for k in keys:
            d.pop(k, None)

    def strip_pacing(d: dict, keys: list) -> None:
        for obj in _pacing_objects(d):
            for k in keys:
                obj.pop(k, None)
    return [(config_file(), "data/afclaude.json", _map_afclaude, strip_top),
            (dispatcher_config_file(), "data/dispatcher.json", _map_dispatcher, strip_top),
            (user_model_file(), "data/user_model.json", _map_user_model, strip_pacing)]


def _user_model_live(path: str) -> bool:
    import telemetry
    return telemetry.is_live("usage.user_model", path)


def _read_source(path: str) -> Optional[dict]:
    """A source's document, None if there is none: the user model from the DB (D-161; its legacy
    file only while it was never imported), the local files as files."""
    if path == user_model_file() and _user_model_live(path):
        import telemetry
        return telemetry.read_user_model(path)
    if not os.path.isfile(path):
        return None
    with open(path) as fh:
        d = json.load(fh)
    if not isinstance(d, dict):
        raise ValueError("not a JSON object")
    return d


def _write_source(path: str, d: dict) -> None:
    """The stripped document back: the user model into the DB (user_model.set, audited), a file
    as the file."""
    if path == user_model_file() and _user_model_live(path):
        import identity
        import telemetry
        telemetry.set_user_model(d, actor=identity.runner_actor("import"), via="runner")
    else:
        _write_json(path, d)


def _write_json(path: str, d: dict) -> None:
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(d, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def import_file_settings() -> list:
    """Import the tunables still in the local files into the DB settings (one setting.import
    per file, actor runner:import), then remove them from the file. -> one result dict per file
    that had any (see actions.setting_import). A file without tunables is not touched; errors
    are logged and leave the file as it is (the next run tries again)."""
    results = []
    for path, label, mapper, strip in import_sources():
        try:
            doc = _read_source(path)
        except (OSError, ValueError):
            doc = None
        if doc is None or not mapper(doc, SESSION_LENGTH.total_seconds() / 3600)[2]:
            continue
        try:
            results.append(_import_one(path, label, mapper, strip))
        except Exception as e:   # noqa: BLE001 - a failed import must not take a runner down
            _log(f"settings import from {label} failed ({type(e).__name__}: {e}); the file is unchanged")
    return results


def _import_one(path: str, label: str, mapper: Callable, strip: Callable) -> dict:
    import actions
    import store
    with open(path + ".import.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)            # two runners starting at once import once
        d = _read_source(path)
        if d is None:
            raise ValueError("gone")
        conn = store.connect()
        try:
            values, notes, consumed = mapper(d, actions.get_setting(conn, "session_hours"))
            if not consumed:
                return {"source": label, "imported": {}, "kept": {}, "default": [], "notes": {}}
            import identity
            res = actions.perform(conn, "setting.import", {"source": label, "values": values, "notes": notes},
                                  actor=identity.runner_actor("import", conn), via="runner")
        finally:
            conn.close()
        strip(d, consumed)
        _write_source(path, d)
    try:
        os.unlink(path + ".import.lock")
    except OSError:
        pass
    _log(f"settings: imported from {label} into the DB: {json.dumps(res['imported'], sort_keys=True)}"
         + (f"; kept the DB values of {sorted(res['kept'])}" if res["kept"] else "")
         + (f"; same as the default: {res['default']}" if res["default"] else "")
         + (f"; notes {json.dumps(res['notes'], sort_keys=True)}" if res["notes"] else "")
         + f"; removed {consumed} from the file")
    return res


_IMPORT_CHECKED = False


def _import_once() -> None:
    """The import on first use: checked once per process."""
    global _IMPORT_CHECKED
    if _IMPORT_CHECKED:
        return
    _IMPORT_CHECKED = True
    import_file_settings()


if __name__ == "__main__":
    if sys.argv[1:] == ["import"]:
        _IMPORT_CHECKED = True
        print(json.dumps(import_file_settings(), indent=1, default=str))
    elif sys.argv[1:]:
        sys.exit("usage: afclaude_config.py [import]")
    else:
        for k, v in settings().items():
            print(f"{k} = {json.dumps(v)}")
        import schedule
        print(f"schedule = {schedule.describe()}")
