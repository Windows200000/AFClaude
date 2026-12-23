#!/usr/bin/env python3
"""`afclaude setup` (phase 5c B7, docs/phase5c_plan.md §5, the data-folder part; phase 5d X3, docs/phase5d_plan.md §3.3,
the rest; D-180, D-187, D-398). Two parts of one command, told apart by where it runs:

  on the host         the data folder and new install or restore (below), before any container exists; once the folder
                      holds a database it points to the second part
  in the container    everything after it (setup_steps.py: host checks, working root, config mode, Claude plan, provision
                      AFClaude's Claude folder, the owner's sign-in, trust and permissions, this host as a machine, the time
                      zone), through the host wrapper (`afclaude setup`): the bridge to the host kit is only there. The state
                      of each step is in meta.setup_state; an interrupted setup resumes where it stopped.

The data folder is the one place that holds the database, the master key and the logs. It has no default: this is
where the owner chooses it, before any container exists, together with the one decision that belongs to it, a new
install or a restore from a backup bundle (B1's `backup.restore`, which refuses a folder that already holds a
database). The choice is saved as `AFCLAUDE_DATA=<folder>` in the setup's environment file (docker/.env, which compose
reads for the same variable and which store.data_dir() reads for the host-side commands), after the restore has
worked, never before.

Runs on the host, from the checkout (`python3 afclaude.py setup`), because the folder it chooses is a host folder:
inside a container the data folder is already a mount, so it refuses there. An answer is never guessed: an empty
or relative path is refused. A folder that is already chosen is never changed here (a different folder is a move or a
restore with its own steps, design §11.3/§11.4).

  setup_cli.py [--env-file FILE]      interactive; FILE defaults to docker/.env of this checkout
  setup_cli.py --answers FILE --stop-before services [--json]
                                      in the container: the restore and the steps up to the services from an answers file, no
                                      prompt (setup_answers.py, phase 5d X3b; the cut-over driver's call)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import datadir  # noqa: E402

VAR = "AFCLAUDE_DATA"
DB_NAME = "afclaude.db"
MAX_TRIES = 3                      # an invalid answer is asked again this many times, then the setup stops


class SetupError(Exception):
    """The setup can't go on: the message names the fix."""


def _restore(bundle: str, into: str) -> dict[str, Any]:
    import backup          # heavy (store, actions, rollback): only the restore branch loads it
    return backup.restore(bundle, into)


def setup_answers_stop() -> tuple[str, ...]:
    return ("services",)             # setup_answers.STOP_BEFORE, without importing the heavy module for --help


def check_folder(path: str) -> str:
    """The folder as the setup will use it: absolute, a directory (or not there yet), holding no database. -> the
    normalised path. SetupError for anything else (nothing is created here)."""
    if not path:
        raise SetupError("an empty answer is refused: the data folder has no default, choose one (an absolute path)")
    if not os.path.isabs(path):
        raise SetupError(f"{path!r} is not an absolute path: a relative one would mean another place per directory")
    path = os.path.normpath(path)
    if os.path.lexists(path) and not os.path.isdir(path):
        raise SetupError(f"{path} exists and is not a directory")
    return path


def holds_database(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, DB_NAME))


def save_choice(env_file: str, folder: str) -> None:
    """Put `AFCLAUDE_DATA=<folder>` into the environment file: replace its line, else append one, keeping every
    other line as it is (0600; the file is created when it is not there). A line that already names another
    folder is an error, not replaced: the folder is chosen once."""
    lines: list[str] = []
    try:
        with open(env_file, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        pass
    out: list[str] = []
    seen = False
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == VAR:
            old = value.strip().strip("'\"")
            if old and os.path.normpath(old) != folder:
                raise SetupError(f"{env_file} already names the data folder {old}: it is chosen once; a different "
                                 "folder is a move or a restore, not a new answer here")
            if seen:
                continue
            seen = True
            line = f"{VAR}={folder}"
        out.append(line)
    if not seen:
        out.append(f"{VAR}={folder}")
    try:
        mode = os.stat(env_file).st_mode & 0o777          # an existing file keeps its mode
    except FileNotFoundError:
        mode = 0o600
    tmp = f"{env_file}.setup-{os.getpid()}"                # written whole, then put in place: a crash keeps the old file
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
        os.replace(tmp, env_file)
    except BaseException:
        if os.path.lexists(tmp):
            os.remove(tmp)
        raise


def _new_database(folder: str) -> None:
    """The empty database of a new install, with the current schema."""
    import store
    store.connect(os.path.join(folder, DB_NAME), create=True).close()


def run_install(ask: Callable[[str], str] = input, out: Callable[[str], None] = print, *, db: str | None = None,
                kit: Any = None, **overrides: Any) -> int:
    """The part after the data folder (setup_steps.py), in the container: opens the database the host part made (or
    restored), resumes the setup where it stopped. `kit`: the host kit (default: the bridge's); `overrides`: setup_steps.Env fields (tests)."""
    import claudehome
    import identity
    import setup_steps
    import store
    path = db or store.current_db()
    if not os.path.isfile(path):
        raise SetupError(f"no database at {path}: run `python3 afclaude.py setup` on the host first (it creates or restores "
                         "it), check that the data folder is mounted, then start the containers and run this again")
    conn = store.connect(path)
    try:
        senv = setup_steps.Env(conn=conn, kit=kit if kit is not None else claudehome.BridgeConfigKit(),
                               actor=identity.cli_actor(db), ask=ask, out=out, **overrides)
        try:
            return setup_steps.run(senv)
        except setup_steps.StepError as e:
            raise SetupError(str(e)) from e
    finally:
        conn.close()


def run(ask: Callable[[str], str] = input, out: Callable[[str], None] = print, *, env_file: str | None = None,
        environ: Mapping[str, str] | None = None, restore: Callable[[str, str], dict[str, Any]] | None = None) -> int:
    """The interactive setup. `ask` and `out` are the prompt and the output (tests pass scripted ones), `restore`
    is B1's restore. In the container: the steps after the data folder (run_install). -> the exit status; a refusal
    raises SetupError."""
    env = os.environ if environ is None else environ
    efile = env_file or datadir.ENV_FILE
    if env.get("AFCLAUDE_IN_CONTAINER"):
        return run_install(ask, out)
    if env.get("AFCLAUDE_DB"):
        raise SetupError("AFCLAUDE_DB is set: it would point the restore at another database; unset it for the setup")
    try:
        chosen: str | None = datadir.data_dir(env, efile)
    except datadir.DataDirError:
        chosen = None
    if chosen is not None:
        out(f"The data folder is already chosen: {chosen} (it is chosen once)")
        if holds_database(chosen):
            out("It holds a database: this part of the setup is done. Continue with `afclaude setup` through the host wrapper "
                "(it runs the rest in the container: host checks, working folder, Claude plan, sign-in, ...; it resumes "
                "where an earlier run stopped).")
            return 0
        folder = chosen
    else:
        folder = ""
        for attempt in range(MAX_TRIES):
            try:
                folder = check_folder(ask("Data folder (an absolute path; there is no default): ").strip())
                break
            except SetupError as e:
                out(f"refused: {e}")
        if not folder:
            raise SetupError("no valid data folder was given: nothing was changed")
    if holds_database(folder):
        raise SetupError(f"{folder} already holds a database: choose an empty folder (a restore never overwrites "
                         "one), or, to use the install that is there, set AFCLAUDE_DATA to it in "
                         f"{efile} yourself")
    mode = ""
    for attempt in range(MAX_TRIES):
        mode = ask("New install or restore from a backup bundle? [new/restore]: ").strip().lower()
        if mode in ("new", "restore"):
            break
        out(f"refused: answer new or restore, not {mode!r}")
    else:
        raise SetupError("no answer to new or restore: nothing was changed")
    if mode == "restore":
        bundle = ask("Path of the backup bundle: ").strip()
        if not bundle or not os.path.isfile(bundle):
            raise SetupError(f"{bundle!r} is not a file: nothing was restored")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        old = os.environ.get(VAR)
        os.environ[VAR] = folder           # what the restore's own helpers resolve while it runs
        try:
            res = (restore or _restore)(bundle, folder)
        except Exception as e:             # noqa: BLE001 - told, and the setup stops: nothing is saved (D-235)
            raise SetupError(f"the restore failed: {type(e).__name__}: {e}") from e
        finally:
            if old is None:
                os.environ.pop(VAR, None)
            else:
                os.environ[VAR] = old
        out(f"Restored {res.get('db', os.path.join(folder, DB_NAME))}"
            + (" (the install starts paused, D-173)" if res.get("paused") else ""))
    else:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        try:
            _new_database(folder)          # nothing else creates one: the containers refuse a folder without it
        except Exception as e:             # noqa: BLE001 - told, and the setup stops: nothing is saved (D-235)
            raise SetupError(f"the new database could not be created: {type(e).__name__}: {e}") from e
    save_choice(efile, folder)
    out(f"Saved {VAR}={folder} in {efile}.")
    out("Next: finish docker/.env, install the host kit and start the containers (README, New install), then run "
        "`afclaude setup` again through the host wrapper: the rest (host checks, working folder, Claude plan, sign-in, ...) "
        "runs in the container and resumes where it stopped.")
    return 0


def run_answers(path: str, as_json: bool, environ: Mapping[str, str] | None = None, **kw: Any) -> int:
    """The setup of an answers file (setup_answers.py): progress on stderr under --json (stdout is the one JSON document), else on
    stdout. -> 0 when every step is done and the install is paused, else 1 with the reason on stderr (the JSON says it too)."""
    import setup_answers

    def say(line: str) -> None:
        print(line, file=sys.stderr if as_json else sys.stdout, flush=True)
    res = setup_answers.run(path, say=say, environ=environ, **kw)
    if as_json:
        print(json.dumps(res.doc(), sort_keys=True))
    else:
        print("steps: " + ", ".join(f"{n} {s}" for n, s in res.steps.items()) + ("" if res.error else "; the install is paused"))
    if res.error:
        print(f"error: {res.error}", file=sys.stderr)
    return 0 if res.ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="afclaude setup: the data folder (phase 5c B7, on the host) and the rest "
                                 "(phase 5d X3, in the container).")
    ap.add_argument("--env-file", default=None, help="the environment file to save AFCLAUDE_DATA in (default: docker/.env)")
    ap.add_argument("--answers", default=None, metavar="FILE",
                    help="in the container: restore and set up from this versioned JSON file, never asking (phase 5d X3b: the restore "
                         "with the path map, host checks, working folder, config mode, plan, provisioning; the install stays paused)")
    ap.add_argument("--stop-before", default=None, choices=setup_answers_stop(),
                    help="with --answers: end before this part (services: nothing here starts one; the sign-in, the permissions and "
                         "the machine are the owner's, in the interactive setup that resumes after them)")
    ap.add_argument("--json", action="store_true", help="with --answers: one JSON document on stdout, progress on stderr")
    ap.add_argument("--accept-rehearsal", action="store_true",
                    help="with --answers: restore a rehearsal's move file (the cut-over driver's rehearsal only; refused without this)")
    a = ap.parse_args(argv)
    if a.answers is None and (a.stop_before or a.json or a.accept_rehearsal):
        ap.error("--stop-before, --json and --accept-rehearsal belong to --answers")
    if a.answers is not None:
        if a.env_file or a.stop_before != "services":
            ap.error("--answers needs --stop-before services (the only end it has) and takes no --env-file")
        return run_answers(a.answers, a.json, accept_rehearsal=a.accept_rehearsal)
    try:
        return run(env_file=a.env_file)
    except SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        if os.environ.get("AFCLAUDE_IN_CONTAINER"):
            print("error: the setup was interrupted: the steps it had finished stay saved; run `afclaude setup` again to continue from there",
                  file=sys.stderr)
        else:                              # the host part: nothing of it is saved before save_choice, its last step
            print("error: the setup was interrupted. This part saves the data folder only at its end: run `python3 afclaude.py setup` "
                  "again. If it then says the folder already holds a database, follow what that message says", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
