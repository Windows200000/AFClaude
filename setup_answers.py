#!/usr/bin/env python3
"""`afclaude setup --answers FILE --stop-before services --json` (phase 5d X3b, docs/phase5e_plan.md "Brief X3b"; D-235, D-234,
D-173, D-380, D-397, D-180, D-187, D-398, D-174, D-401, D-379): the setup of a restore with every answer in a file, no prompt
ever. The cut-over driver (tools/cutover_5e.py) runs it in a one-off container of the new install and has no restore phase of
its own: setup ALONE does

  restore        B7's restore of the move file (password from the file, never typed) into the data folder, X5's claude-restore with
                 the path map into the new working root (restore_claude.ClaudeRestore), and the settle of the runner state
                 (rollback.settle_runner, D-380); the install starts paused (D-173, D-379). One call, atomic: the database is put
                 in place last, so a failed restore leaves the data folder as it was.
  host_checks, working_root, config_mode, claude_plan, provision
                 the steps of setup_steps.py (the interactive setup's own, not copies), answered from the file by a scripted `ask`
                 that refuses every question it does not know; each is recorded in meta.setup_state (install.setup_step), so a
                 re-run continues at the first one not done. `provision` is X2's `claude-config apply`.

It stops there: the sign-in, the permissions' acceptance, the machine registration and `finish` (the gate that lets sessions
start) are the owner's, in the interactive `afclaude setup` that resumes after them. Nothing here starts a service.

FILE (JSON, versioned): {"version": 1, "data_dir", "working_root", "claude_config_mode": "separate", "restore": {"bundle",
"password_file", "undo_history": "take|leave"}, "credentials": "carry|none", "claude_plan"?, "time_zone"?} (paths as the container
sees them). An unknown key or a wrong type is refused. A missing optional key means as carried in the bundle: `claude_plan` must
then be a real plan in the restored database (the code default `unset` is the absence of an answer: refused), `time_zone` is the
restored value or the install's default (Berlin, D-031/D-173). A given one that differs is written by the audit action
install.setup_setting.

Everything setup writes after the restore is an `install.*` audit action (the driver's "used" check relies on it): the steps
(install.setup_step, install.claude_config) and these settings. The one exception is a pause, when the restored install is
not paused (restore_starts_paused off): `automation.set`, which the driver does not count as use.

stdout with --json: {"steps": [{"name", "status": "done|pending|failed"}], "restore_record": the install.restored result (install_id,
install_epoch, restored_from, paused, reason, setup_kept; new_root, new_config_dir, recorded_at after a restore with a Claude part)
or null, "paused": true|false|null, "error": text or null}; progress goes to
stderr. Exit 0 only when every step is done and the install is paused. The password is read from its file by backup.bundle_password
and goes nowhere else: not the output, not the audit log, not the state.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Optional

import actions
import backup
import claudehome
import datadir
import export
import identity
import plans
import restore_claude
import setup_steps
import setupstate
import store
import workroot

VERSION = 1
STEPS = ("restore", "host_checks", "working_root", "config_mode", "claude_plan", "provision", "pause")
STOP_BEFORE = ("services",)
REQUIRED = ("version", "data_dir", "working_root", "claude_config_mode", "restore", "credentials")
OPTIONAL = ("claude_plan", "time_zone")
RESTORE_KEYS = ("bundle", "password_file", "undo_history")
UNDO_HISTORY = ("take", "leave")
CREDENTIALS = ("carry", "none")


class AnswersError(RuntimeError):
    """The answers file or the install it meets can't go on (D-235): the message names the fix."""


@dataclass(frozen=True)
class Answers:
    data_dir: str
    working_root: str
    bundle: str
    password_file: str
    undo_history: str
    credentials: str
    claude_plan: Optional[str]
    time_zone: Optional[str]


def _abs_path(doc: Mapping[str, Any], key: str, what: str) -> str:
    v = doc.get(key)
    if not isinstance(v, str) or not v.strip():
        raise AnswersError(f"{what} must be a non-empty string (an absolute path)")
    if not os.path.isabs(v):
        raise AnswersError(f"{what} {v!r} is not an absolute path")
    return os.path.normpath(v)


def parse(raw: str) -> Answers:
    """The answers of the file's text; AnswersError for anything the contract does not name (D-235: nothing is guessed)."""
    try:
        doc = json.loads(raw)
    except ValueError as e:
        raise AnswersError(f"the answers file is not JSON: {e}") from None
    if not isinstance(doc, dict):
        raise AnswersError("the answers file must be a JSON object")
    unknown = sorted(set(doc) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise AnswersError(f"the answers file has keys this setup does not know: {', '.join(unknown)}")
    missing = [k for k in REQUIRED if k not in doc]
    if missing:
        raise AnswersError(f"the answers file lacks: {', '.join(missing)}")
    if isinstance(doc["version"], bool) or doc["version"] != VERSION:
        raise AnswersError(f"the answers file is version {doc['version']!r}, this setup reads version {VERSION}")
    if doc["claude_config_mode"] != workroot.MODE_SEPARATE:
        raise AnswersError(f"claude_config_mode must be {workroot.MODE_SEPARATE!r} (the restore puts AFClaude's sessions into their "
                           f"own Claude folder), not {doc['claude_config_mode']!r}")
    rest = doc["restore"]
    if not isinstance(rest, dict) or set(rest) != set(RESTORE_KEYS):
        raise AnswersError(f"restore must be an object with exactly {', '.join(RESTORE_KEYS)}")
    if rest["undo_history"] not in UNDO_HISTORY:
        raise AnswersError(f"restore.undo_history must be {' or '.join(UNDO_HISTORY)}, not {rest['undo_history']!r}")
    if doc["credentials"] not in CREDENTIALS:
        raise AnswersError(f"credentials must be {' or '.join(CREDENTIALS)}, not {doc['credentials']!r}")
    plan = doc.get("claude_plan")
    if "claude_plan" in doc:
        if not isinstance(plan, str):
            raise AnswersError("claude_plan must be a string")
        try:
            plans.defaults(plan)                                       # ValueError for an empty, `unset` or unknown name
        except ValueError as e:
            raise AnswersError(f"claude_plan: {e}") from None
    tz = doc.get("time_zone")
    if "time_zone" in doc:
        if not isinstance(tz, str):
            raise AnswersError("time_zone must be a string")
        try:
            actions.SETTINGS["window_tz"].check(tz, None)
        except ValueError as e:
            raise AnswersError(f"time_zone: {e}") from None
    return Answers(data_dir=_abs_path(doc, "data_dir", "data_dir"), working_root=_abs_path(doc, "working_root", "working_root"),
                   bundle=_abs_path(rest, "bundle", "restore.bundle"),
                   password_file=_abs_path(rest, "password_file", "restore.password_file"),
                   undo_history=str(rest["undo_history"]), credentials=str(doc["credentials"]), claude_plan=plan, time_zone=tz)


def load(path: str) -> Answers:
    try:
        with open(path, encoding="utf-8") as fh:
            return parse(fh.read())
    except OSError as e:
        raise AnswersError(f"the answers file {path} can't be read: {e.strerror or e}") from e


class AnswersRestore(restore_claude.ClaudeRestore):
    """X5's restore of the Claude part, plus what the answers say about the bundle: the manifest must agree with `credentials` (the
    login is restored only when the bundle carries it, D-174, D-401) and `restore.undo_history` (a bundle that took the undo history
    holds the WAL archive, one that left it does not, D-379), checked before anything is extracted."""

    def __init__(self, answers: Answers, kit: Optional[restore_claude.RestoreKit] = None) -> None:
        super().__init__(answers.working_root, kit=kit)
        self.answers = answers

    def preflight(self, manifest: Mapping[str, Any]) -> None:
        a = self.answers
        c = manifest.get("claude")
        if isinstance(c, dict):
            carries = bool(c.get("credentials"))
            if (a.credentials == "carry") != carries:
                raise restore_claude.RestoreError(
                    f"the answers say credentials {a.credentials!r} but the bundle {'carries' if carries else 'does not carry'} the Claude "
                    "login (D-174): make the answers and the bundle agree (nothing was restored)")
        took = manifest.get("wal_archive") is not None
        if (a.undo_history == "take") != took:
            raise restore_claude.RestoreError(
                f"the answers say undo_history {a.undo_history!r} but the bundle {'holds' if took else 'holds no'} WAL archive: make "
                "the answers and the bundle agree (nothing was restored)")
        super().preflight(manifest)


def scripted_ask(table: Mapping[str, str]) -> Callable[[str], str]:
    """The `ask` of the steps in answers mode: each question named in `table` is answered once from the file; any other question, or the
    same one again (the first answer was refused), is an error. Never a prompt (D-235)."""
    left = dict(table)

    def ask(prompt: str) -> str:
        if prompt in left:
            return left.pop(prompt)
        raise setup_steps.StepError(f"the setup would ask {prompt.strip()!r}: with an answers file it never asks. Fix what the "
                                    "question is about (or the answers file) and run it again; it resumes here")
    return ask


def restore_record(conn: sqlite3.Connection) -> dict[str, Any]:
    """The `install.restored` result of this database as it stands (install_id, install_epoch, restored_from, paused, reason, setup_kept),
    read from the meta rows and settings that action wrote: the same on a re-run as in the run that restored. After a restore with a
    Claude part also what `validate --restore-record` compares with meta.restore_record (new_root, new_config_dir, recorded_at): the
    cut-over driver hands this answer to it. AnswersError when the database is not a restore's."""
    raw = store.get_meta(conn, "restored_from")
    iid = store.get_meta(conn, "install_id")
    if raw is None or iid is None:
        raise AnswersError("this database is not a restore: it has no restored_from record")
    mapped = actions.restore_record(conn) or {}
    return {"install_id": iid, "install_epoch": actions.install_epoch(conn), "restored_from": json.loads(raw),
            "paused": bool(actions.get_setting(conn, "automation_paused")),
            "reason": actions.get_setting(conn, "automation_paused_reason") or None, "setup_kept": False,
            **{k: mapped[k] for k in ("new_root", "new_config_dir", "recorded_at") if k in mapped}}


def _same_restore(conn: sqlite3.Connection, bundle: str) -> None:
    """A database that is already there must be the restore of THIS bundle (a re-run continues it); anything else is refused."""
    raw = store.get_meta(conn, "restored_from")
    if raw is None:
        raise AnswersError("the data folder holds a database that is not a restore: setup with an answers file only restores into an empty "
                           "folder or continues its own restore")
    want = json.loads(raw).get("bundle_sha256")
    have = backup._sha256(bundle)
    if want != have:
        raise AnswersError(f"the data folder holds the restore of another bundle (sha256 {str(want)[:12]}), not of {bundle} ({have[:12]}): "
                           "nothing was changed")


@dataclass
class Result:
    steps: dict[str, str]
    restore_record: Optional[dict[str, Any]] = None
    paused: Optional[bool] = None
    error: Optional[str] = None

    def doc(self) -> dict[str, Any]:
        return {"steps": [{"name": n, "status": s} for n, s in self.steps.items()], "restore_record": self.restore_record,
                "paused": self.paused, "error": self.error}

    @property
    def ok(self) -> bool:
        return self.error is None and self.paused is True and all(s == "done" for s in self.steps.values())


def _config_mode(e: setup_steps.Env) -> dict[str, Any]:
    """The config_mode step in answers mode: the restore already made the mode `separate` (X5's install.path_map), but as the setting's
    default, with no row of its own; the step's `setting.set` would write that row under an action the driver counts as use. The row
    goes in under install.setup_setting first, so the step finds it as it wants it and writes nothing."""
    if store.get_setting_row(e.conn, "claude_config_mode") is None:
        e.perform("install.setup_setting", {"key": "claude_config_mode", "value": workroot.MODE_SEPARATE})
    return setup_steps.step_config_mode(e)


def _plan_and_zone(a: Answers) -> Callable[[setup_steps.Env], dict[str, Any]]:
    """The claude_plan step in answers mode: the plan and the time zone are the file's or the restored database's (a plan the database
    does not carry is an error, never a placeholder); a differing given value is written under install.setup_setting."""
    def step(e: setup_steps.Env) -> dict[str, Any]:
        carried = actions.get_setting(e.conn, "claude_plan")
        plan = a.claude_plan or str(carried)
        if plan == actions.CLAUDE_PLAN_UNSET:
            raise setup_steps.StepError("the restored database carries no Claude plan (it is `unset`) and the answers file gives none: add "
                                        f"claude_plan ({', '.join(plans.CHOICES)}) to the answers and run the setup again; it resumes here")
        if plan != carried:
            e.perform("install.setup_setting", {"key": "claude_plan", "value": plan})
        zone_carried = actions.get_setting(e.conn, "window_tz")        # the restored value, else the install's default (D-031, D-173)
        zone = a.time_zone or str(zone_carried)
        if zone != zone_carried:
            e.perform("install.setup_setting", {"key": "window_tz", "value": zone})
        detail = setup_steps.step_claude_plan(e)                          # asks once: the plan, which is now the setting
        return {**detail, "time_zone": zone}
    return step


def run(path: str, *, say: Callable[[str], None], environ: Optional[Mapping[str, str]] = None, kit: Optional[claudehome.ConfigKit] = None,
        restore_kit: Optional[restore_claude.RestoreKit] = None,
        checks: Optional[setup_steps.Checks] = None,
        accept_rehearsal: bool = False) -> Result:
    """The setup of the answers file `path`, as far as it goes before services: every step not done yet, in order. Never raises for
    a step's failure: the Result names the failed step and the reason (the caller exits non-zero). `kit` / `restore_kit` / `checks`:
    the host kit, X5's restore kit and the host checks (default the bridge's and the real ones; tests pass stubs)."""
    env = os.environ if environ is None else environ
    res = Result({n: "pending" for n in STEPS})
    current = "restore"
    conn: Optional[sqlite3.Connection] = None
    try:
        a = load(path)
        if not env.get("AFCLAUDE_IN_CONTAINER"):
            raise AnswersError("an answers file is run in the container (the host kit's bridge is there): through the driver, or the host "
                               "wrapper's `afclaude setup --answers`")
        if env.get("AFCLAUDE_DB"):
            raise AnswersError("AFCLAUDE_DB is set: it would point the restore at another database; unset it for the setup")
        mount = datadir.data_dir(env)
        if a.data_dir != mount:
            raise AnswersError(f"the answers name the data folder {a.data_dir} but this container's is {mount}: they must be the same "
                               "folder (it is chosen once, D-180)")
        if not os.path.isfile(a.bundle):
            raise AnswersError(f"the bundle {a.bundle} is not a file")
        actor = identity.cli_actor()
        db = os.path.join(a.data_dir, backup.DB_NAME)
        if os.path.lexists(db):
            conn = store.connect(db)
            _same_restore(conn, a.bundle)
            say("The data folder holds the restore of this bundle: continuing there.")
        else:
            if not os.path.isfile(a.password_file):          # only a restore that runs needs it: a re-run after the driver deleted it continues
                raise AnswersError(f"the password file {a.password_file} is not a file")
            pw = backup.bundle_password(a.bundle, a.password_file)
            say(f"Restoring {os.path.basename(a.bundle)} into {a.data_dir} (the Claude part into {a.working_root}) ...")
            old = os.environ.get("AFCLAUDE_DATA")
            os.environ["AFCLAUDE_DATA"] = a.data_dir        # what the restore's own helpers resolve while it runs
            try:
                backup.restore(a.bundle, a.data_dir, actor=actor, password=pw, claude=AnswersRestore(a, restore_kit),
                               accept_rehearsal=accept_rehearsal)
            finally:
                if old is None:
                    os.environ.pop("AFCLAUDE_DATA", None)
                else:
                    os.environ["AFCLAUDE_DATA"] = old
            conn = store.connect(db)
        res.steps["restore"] = "done"
        res.restore_record = restore_record(conn)
        extra: dict[str, Any] = {} if checks is None else {"checks": checks}
        senv = setup_steps.Env(conn=conn, kit=kit if kit is not None else claudehome.BridgeConfigKit(), actor=actor,
                               ask=scripted_ask({}), out=say, **extra)
        senv.ask = scripted_ask({setup_steps.PROMPT_WORKING_ROOT: a.working_root, setup_steps.PROMPT_CONFIG_MODE: workroot.MODE_SEPARATE,
                                 setup_steps.PROMPT_CLAUDE_PLAN: a.claude_plan or str(actions.get_setting(conn, "claude_plan"))})
        setup_steps.begin(senv)
        recorded = actions.setup_state(conn)["steps"]
        funcs = dict(setup_steps.STEP_FUNCS)
        funcs["config_mode"] = _config_mode
        funcs["claude_plan"] = _plan_and_zone(a)
        for name in STEPS[1:-1]:
            current = name
            if name in recorded:
                res.steps[name] = "done"
                continue
            say(f"== {name}")
            _run_step(senv, name, funcs[name])
            res.steps[name] = "done"
        current = "pause"
        if not actions.get_setting(conn, "automation_paused"):
            senv.perform("automation.set", {"paused": True, "reason": "set up from an answers file: check the host, then resume (D-173)"})
        res.steps["pause"] = "done"
        res.restore_record = restore_record(conn)
        res.paused = bool(actions.get_setting(conn, "automation_paused"))
    except (AnswersError, setup_steps.StepError, backup.BackupError, claudehome.ClaudeHomeError, export.ExportError,
            store.DBError, sqlite3.Error, OSError, ValueError, LookupError) as e:
        res.steps[current] = "failed"
        res.error = f"{type(e).__name__}: {e}"
        if conn is not None:
            try:
                res.paused = bool(actions.get_setting(conn, "automation_paused"))
            except sqlite3.Error:
                res.paused = None
    finally:
        if conn is not None:
            conn.close()
    return res


def _run_step(env: setup_steps.Env, name: str, fn: Callable[[setup_steps.Env], dict[str, Any]]) -> None:
    """setup_steps.run_step with the step's callable replaced (the plan step): in order only, recorded when it worked."""
    nxt = setupstate.next_step(actions.setup_state(env.conn))
    if nxt != name:
        raise setup_steps.StepError(f"setup step {name} can't run before {nxt}: the steps go in order")
    env.perform("install.setup_step", {"step": name, "detail": fn(env)})
