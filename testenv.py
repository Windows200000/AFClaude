"""Hermetic environment for the offline tests (import it BEFORE any AFClaude module).

Points the DB ($AFCLAUDE_DB), the local config ($AFCLAUDE_CONFIG) and the data directory
($AFCLAUDE_DATA, which has no default in the code, D-180) at a fresh temp directory, so a test run in
the main checkout never reads the live settings or triggers the one-time settings import
on the live data/ (afclaude_config). The temp DB starts empty (every setting = its code
default); set_setting() / clear_settings() change it. $AFCLAUDE_CONFIG is an empty identity file
(SID: a synthetic task-manager session id the tests use, not a real session anywhere).
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DIR = tempfile.mkdtemp(prefix="afclaude-test-")
atexit.register(shutil.rmtree, DIR, True)


# ---------------------------------------------------------------- the live store is never touched (D-345, D-154)
# A test that wrote the owner's real alerts doc / notices put junk in front of the owner (D-345). The temp DB and
# data dirs below keep a test away from the live ones only while every path resolves through them; this audit hook
# refuses the rest, in the process (a subprocess inherits the env, not the hook; see _refuse_popen).

class LiveStoreTouched(BaseException):
    """A test reached the live data dir or DB. A BaseException on purpose: the runners' `except Exception`
    (a note, an alert, a state save "never raises") would swallow an Exception and the leak would pass unseen;
    unittest still records this one as the test's error."""


def _live_dirs():
    """The directories that hold live data: this checkout's data/ (in a worktree also the main checkout's),
    and wherever the invoking environment pointed the DB / data dirs / keep-alive state before the temp ones
    replace them (a container's mounted volume). Both the spelled and the resolved form."""
    dirs = [os.path.join(HERE, "data")]
    git = os.path.join(HERE, ".git")
    if os.path.isfile(git):   # a worktree: ".git" is a file "gitdir: <main>/.git/worktrees/<name>"
        with open(git) as fh:
            line = fh.readline().strip()
        if line.startswith("gitdir:"):
            dirs.append(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(line[7:].strip()))), "data"))
    for var in ("AFCLAUDE_DB", "AFCLAUDE_DATA", "KEEPALIVE_STATE_DIR"):
        v = os.environ.get(var)
        if v:
            dirs.append(os.path.dirname(v) if var == "AFCLAUDE_DB" else v)
    return sorted({os.path.abspath(d) for d in dirs} | {os.path.realpath(d) for d in dirs})


LIVE_DIRS = _live_dirs()
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def live_path(path):
    """True when `path` (str/bytes/PathLike, a sqlite URI too) names something inside a live data dir."""
    if isinstance(path, int) or path is None:
        return False
    try:
        p = os.fsdecode(path)
    except TypeError:
        return False
    if p.startswith("file:"):   # sqlite URI: file:/path?mode=ro
        p = p[5:].split("?", 1)[0]
        if p.startswith("//"):
            p = p[2:]
    p = os.path.abspath(p)
    return any(p == d or p.startswith(d + os.sep) for d in LIVE_DIRS) and not p.startswith(DIR + os.sep)


def _refuse_popen(args):
    """A child process (it inherits the env, not this hook) whose environment aims the DB or the data dir at a
    live one. One that names no DB at all is not refused: a test may start a script that never reads it (the host
    kit's wrapper); the before/after counts of a full run show such a leak instead."""
    cmd, env = args[1], args[3]
    if env is None:
        return
    for var in ("AFCLAUDE_DB", "AFCLAUDE_DATA", "KEEPALIVE_STATE_DIR"):
        if live_path(dict(env).get(var)):
            raise LiveStoreTouched(f"a test started {list(cmd)[:3]} with ${var} aimed at the live data")


def _audit(event, args):
    path = None
    if event == "sqlite3.connect":
        path = args[0]
    elif event == "open":
        mode, flags = args[1], args[2]
        if (any(c in mode for c in "wax+") if isinstance(mode, str) else (flags or 0) & _WRITE_FLAGS):
            path = args[0]
    elif event in ("os.rename", "shutil.copyfile", "shutil.move"):
        path = args[1] if live_path(args[1]) else args[0]
    elif event in ("os.remove", "os.rmdir"):
        path = args[0] if args[1] in (None, -1) else None   # shutil.rmtree's fd-relative names are not paths of the cwd
    elif event in ("os.truncate", "shutil.rmtree"):
        path = args[0]
    elif event == "os.mkdir":
        # notify.notify makes sure data/ exists: the directory itself, not what it holds
        path = None if args[2] not in (None, -1) or os.path.abspath(os.fsdecode(args[0])) in LIVE_DIRS else args[0]
    elif event == "subprocess.Popen":
        _refuse_popen(args)
    if path is not None and live_path(path):
        raise LiveStoreTouched(f"a test used the live data ({event} {os.fsdecode(path)}): isolate it in testenv.DIR")


sys.addaudithook(_audit)
os.environ.update(AFCLAUDE_DB=os.path.join(DIR, "afclaude.db"), AFCLAUDE_CONFIG=os.path.join(DIR, "afclaude.json"),
                  AFCLAUDE_DATA=DIR,
                  KEEPALIVE_LOCK_DIR=DIR)   # the keep-alive's session locks (compaction vs start, D-238)
os.environ["AFCLAUDE_DECISIONS_FILE"] = os.path.join(DIR, "DECISIONS.md")   # no file: the repo's own is never read
# the host kit's config (docker/host_exec.py reads it on every call; a missing one refuses everything): a root
# of its own under the temp dir, this checkout as the repo, the real binary path (nothing here runs it)
HOST_ROOT = os.path.realpath(os.path.join(DIR, "host-root"))
os.makedirs(HOST_ROOT)
HOST_DATA = os.path.realpath(os.path.join(DIR, "host-data"))   # the container-writable dir the kit keeps its paths out of
os.makedirs(HOST_DATA)
HOST_JSON = os.path.join(DIR, "host.json")
with open(os.open(HOST_JSON, os.O_WRONLY | os.O_CREAT, 0o600), "w") as _fh:
    json.dump({"format": 2, "roots": [HOST_ROOT], "repo": HERE, "claude": os.path.expanduser("~/.local/bin/claude"),
               "data": HOST_DATA}, _fh)
os.environ["AFCLAUDE_HOST_JSON"] = HOST_JSON
os.environ["AFCLAUDE_HEADLESS_CWD"] = os.path.join(DIR, "headless-cwd")   # host.headless_cwd(): never the real ~/.local/state
os.environ.setdefault("AFCLAUDE_BRIDGE_USER", "bridgeuser")   # the bridge account has no default (phase 5e G3)
os.environ["AFCLAUDE_HOST_REPO"] = HERE   # in the image host.repo_dir() reads it: the tests' checkout is "the host repo"
import host  # noqa: E402  (after the env above)
os.environ.pop("CLAUDE_GUARD_DISABLE", None)   # an unattended session running the tests is not "autonomous" in them
for _v in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "AFCLAUDE_AGENT_ID", "AFCLAUDE_MACHINE_TOKEN"):
    os.environ.pop(_v, None)   # a session running the tests is not "the caller" in them: identity.py reads these
os.environ["AFCLAUDE_MACHINE_FILE"] = os.path.join(DIR, "no-machine.json")   # no token file: the host's own is never read
os.environ.pop("AFCLAUDE_SCHEDULER", None)   # a container's mode never leaks in (health, the quickview read it)
os.environ.pop("KEEPALIVE_STATE_DIR", None)   # the container's live data/keepalive never: the keep-alive's state
                                              # names default to the temp DB's dir (keepalive.STATE_DIR)

SID = "00000000-0000-4000-8000-000000000001"   # synthetic task-manager session (not a real session anywhere)
with open(os.environ["AFCLAUDE_CONFIG"], "w") as _fh:
    json.dump({}, _fh)

import store  # noqa: E402
import actions  # noqa: E402

DB = os.environ["AFCLAUDE_DB"]
store.DB_PATH = DB
store.NOTIFY = lambda subject, body="": "test: not sent"   # a DB-error alert never pushes / writes the alerts doc
import notify  # noqa: E402
notify.push = lambda text, tmux=None: "test: push not sent"   # an alert (failstop.fail, keepalive.alert) never runs claude
import hostcheck  # noqa: E402
hostcheck.pre_start = lambda conn: None   # a window start in a test never runs the host checks over a bridge (test_hostcheck calls run_pre_start)


def _launch_plan(conn, kind, cwd, *, row_config_dir=None, bridge_readers=True, for_validation=False):
    """The launch plan every test gets (actions.launch_plan replaced): any cwd is fine, the default Claude dir, no
    working root needed. The rules themselves are tested in test_workroot, which puts the real function back
    (real_launch_plan)."""
    import workroot
    return workroot.LaunchPlan("/", row_config_dir or workroot.DEFAULT_DIR, cwd or "/")


real_launch_plan = actions.launch_plan
actions.launch_plan = _launch_plan
# likewise the runner's setup check: a test DB counts as set up. The gate is tested in test_runner, which puts the
# real function back (real_setup_pending)
real_setup_pending = actions.setup_pending
actions.setup_pending = lambda conn: None
_conn = store.connect(DB, create=True)   # explicit, like a real install's setup: an empty DB, no
                                         # "no database" log line from the settings reads
# the task-manager registry (phase 3b S3, projects.manager_session) holds the synthetic identity SID, as
# a live install's AFClaude project holds its session: code that read the setting reads the registry
store.add_project(_conn, "testenv-task-manager")
store.update_project(_conn, "testenv-task-manager", manager_session=SID)
_conn.close()


def no_decision_gate(test):
    """For a suite about something else: decision.add saves without the judging and keyword checks (D-588), which
    test_decisions_conflicts covers."""
    patch = mock.patch.object(actions, "_judge_gate", return_value=[])
    patch.start()
    test.addCleanup(patch.stop)


def fresh_db(test):
    """A new, empty DB for one test: store.DB_PATH and $AFCLAUDE_DB point at it until the test's
    cleanup puts the shared one back. For a test that needs a table to itself (e.g. no other
    module's projects): a DELETE on the shared DB can trip a foreign key another module's rows
    hold, and a setUp that fails mid-transaction leaves its connection's write lock behind.
    -> the path."""
    d = tempfile.mkdtemp(prefix="afclaude-test-db-")
    test.addCleanup(shutil.rmtree, d, True)
    path = os.path.join(d, "afclaude.db")
    old = store.DB_PATH, os.environ["AFCLAUDE_DB"]

    def restore():
        store.DB_PATH, os.environ["AFCLAUDE_DB"] = old
    test.addCleanup(restore)
    store.DB_PATH = os.environ["AFCLAUDE_DB"] = path
    store.connect(path, create=True).close()
    return path


def steady_db(test):
    """fresh_db for a test that drives many passes against it: the same DB, much faster. The live code opens a new
    connection for nearly every read and never checkpoints (Litestream and the runner do), so in a test that is alone
    with its DB every open rebuilds the WAL index from a WAL that only grows, and builds the schema again that is
    there already. Here: the schema moves into the DB file, one idle connection stays open until the test ends (as the
    live system's other processes do), commits don't wait for the disk (nothing here survives a crash anyway) and
    store.init is skipped for this DB once it was created. Not for a test of the schema or its migrations, nor one
    that replaces, removes or measures the DB file or its WAL. -> the path."""
    keep, init = store.keep_wal_on_close, store.init

    def patched(name, value):
        m = mock.patch.object(store, name, value)
        m.start()
        test.addCleanup(m.stop)

    def no_sync(conn):
        keep(conn)
        conn.execute("PRAGMA synchronous=OFF")
    patched("keep_wal_on_close", no_sync)
    path = fresh_db(test)

    def init_others(conn, *args, **kwargs):
        if getattr(conn, "_fence_db", None) != os.path.abspath(path):
            init(conn, *args, **kwargs)
    patched("init", init_others)
    conn = store.connect()
    test.addCleanup(conn.close)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    return path


def set_setting(key, value, db=None):
    """Save a setting through actions.py (value None = reset to the code default)."""
    conn = store.connect(db or store.DB_PATH)
    try:
        if value is None:
            actions.perform(conn, "setting.reset", {"key": key}, actor="cli", via="cli")
        else:
            actions.perform(conn, "setting.set", {"key": key, "value": value}, actor="cli", via="cli")
    finally:
        conn.close()


def seen_sizes(**pairs):
    """Exactly these context sizes as remembered (compact_timing.context_sizes; the clearing point's cap)."""
    conn = store.connect()
    try:
        with store.transaction(conn):
            conn.execute("DELETE FROM runner_state WHERE component='context_sizes'")
        actions.context_sizes_note(conn, pairs, actor="runner:sampler", via="runner")
    finally:
        conn.close()


def tmux_row(session_id, tmux=None, kind="task-manager", db=None, project_id=None):
    """A live driven_sessions row naming the session's tmux session (3b S2: keepalive.tmux_name
    reads it; a launcher stores it, a task-manager's comes from its project, 3b S1), written
    around actions.py as a backfill would. tmux: default afc-<id8> (a valid name; launchers use names.tmux_name); project_id: a
    task-manager row's project (needed for a later driven.set on it). -> the name."""
    name = tmux or "afc-" + session_id[:8]
    conn = store.connect(db or store.DB_PATH)
    try:
        with store.transaction(conn):
            store.upsert_driven_session(conn, session_id, kind=kind, tmux=name, ended_at=None,
                                        **({"project_id": project_id} if project_id is not None else {}))
    finally:
        conn.close()
    return name


def put_raw(key, value, db=None):
    """Write a settings row AROUND actions.py (no validation): what a broken or newer writer
    could leave behind; the runners must ignore an invalid one."""
    conn = store.connect(db or store.DB_PATH)
    try:
        with store.transaction(conn):
            store.put_setting(conn, key, value, "test")
    finally:
        conn.close()


def setcfg(**kw):
    """The settings for a test: every one at its code default, then kw (through actions.py)."""
    clear_settings()
    for k, v in kw.items():
        set_setting(k, v)


def clear_settings(db=None):
    """Every setting back to its code default (deletes the rows; tests only)."""
    conn = store.connect(db or store.DB_PATH)
    try:
        with store.transaction(conn):
            conn.execute("DELETE FROM settings")
    finally:
        conn.close()


def unpause(db=None):
    """Clear automation_paused (and its reason) and every project's pause as the owner would
    (`tasks.py automation resume --all`): a test that made a runner fail-stop (failstop.fail,
    D-234/D-235/D-244) leaves no pause behind."""
    conn = store.connect(db or store.DB_PATH)
    try:
        actions.perform(conn, "automation.set", {"paused": False}, actor="cli", via="cli")
        for p in store.project_pauses(conn):
            actions.perform(conn, "automation.set_project", {"project": p["project_id"], "paused": False},
                            actor="cli", via="cli")
    finally:
        conn.close()


def managed_project(name, session, db=None, path=None):
    """A project `name` whose task-manager is `session` (created once; projects.manager_session),
    in the directory `path` when given (the compaction's texts and notes use it, 3c S1).
    -> a cleanup that makes it unmanaged again (so a later test's session has no project)."""
    conn = store.connect(db or store.DB_PATH)
    try:
        if store.get_project(conn, name) is None:
            store.add_project(conn, name)
        store.update_project(conn, name, manager_session=session, **({"path": path} if path else {}))
    finally:
        conn.close()

    def undo():
        c = store.connect(db or store.DB_PATH)
        try:
            store.update_project(c, name, manager_session="")
        finally:
            c.close()
    return undo


def notes_project(directory, db=None):
    """A project whose directory is `directory` (created once): the runners' notes for it
    (keepalive.progress_note, notify.py; the DB, design §7.7) land in its progress doc."""
    conn = store.connect(db or store.DB_PATH)
    try:
        if store.get_project(conn, directory) is None:
            store.add_project(conn, "notes-" + os.path.basename(os.path.normpath(directory)), None, directory)
    finally:
        conn.close()


def notes(directory, name="progress", db=None):
    """The text of the doc `name` (default progress) of the project of `directory` ("" if none)."""
    conn = store.connect(db or store.DB_PATH)
    try:
        p = store.get_project(conn, directory)
        d = store.get_doc(conn, p["id"], name) if p is not None else None
        return store.doc_render(conn, d["id"]) if d is not None else ""
    finally:
        conn.close()


# ---------------------------------------------------------------- the watcher passes through the runner (phase 3a S6)

def clear_watch(db=None):
    """No acts and no log-once memory of the runner's keep-alive passes (runner state 'keepalive.watch')."""
    conn = store.connect(db or store.DB_PATH)
    try:
        with store.transaction(conn):
            conn.execute("DELETE FROM runner_state WHERE component='keepalive.watch'")
    finally:
        conn.close()


def act_of(ka, job, session=SID):
    """The stored act of the runner's job `job` for the task-manager `session` ({key, at, run, session})
    or None (phase 3b S3: acts.<job>:<sid8>)."""
    return (ka.load_watch().get("acts") or {}).get(ka.act_name(job, session))


def runner_pass(ka, job, key=None, now=None, session=SID):
    """What the runner's child `runner_jobs.py <job> [--key K]` does (keepalive.runner_pass), in a
    fresh process: the module's process-local memory reset first (a child starts without it; the
    log-once memory comes from the DB), its clock at `now`, the task-manager session `session`."""
    from datetime import datetime, timezone

    def fresh():
        for n in ("_WATCH_LINE", "_FILLUP_LINE", "_COMPACT_LINE", "_DB_PAUSE"):
            setattr(ka, n, None)
        ka._PAUSE_LOGGED, ka._FILLUP_BUSY, ka._LINES = {}, {}, {}
        ka._COMPACT_TRIED.clear()
    fresh()
    t = now or datetime.now(timezone.utc)
    old = ka._now
    ka._now = lambda: t
    try:
        # the registry is `session` alone (phase 3b S3: the runner's passes take their sessions from it;
        # a test of the registry itself uses its own DB, test_registry.py)
        with mock.patch.object(ka, "registry_sessions", lambda: [{"session": session, "name": "test"}]):
            return ka.runner_pass(job, key)
    finally:
        ka._now = old
        fresh()                    # the child ends: nothing of it stays in this process


def runner_act(ka, job, now=None, session=SID):
    """The runner starting the stored act of `job` (its run key) at `now` -> its result, or None
    (no act stored)."""
    a = act_of(ka, job, session)
    if a is None:
        return None
    return runner_pass(ka, job, a["run"], now, session)

MOVE_PW = b"a-test-move-password"      # every move file is password-protected (D-381, 5e E2): the tests' one
