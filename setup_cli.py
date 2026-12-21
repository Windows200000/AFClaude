#!/usr/bin/env python3
"""`afclaude setup`, the data-folder part (phase 5c B7, docs/phase5c_plan.md §5; D-180, D-187). 5d's X3 adds the
steps after it (host checks, working root, Claude plan, ...) to the same command.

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
"""
from __future__ import annotations

import argparse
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


def run(ask: Callable[[str], str] = input, out: Callable[[str], None] = print, *, env_file: str | None = None,
        environ: Mapping[str, str] | None = None, restore: Callable[[str, str], dict[str, Any]] | None = None) -> int:
    """The interactive setup. `ask` and `out` are the prompt and the output (tests pass scripted ones), `restore`
    is B1's restore. -> the exit status; a refusal raises SetupError."""
    env = os.environ if environ is None else environ
    efile = env_file or datadir.ENV_FILE
    if env.get("AFCLAUDE_IN_CONTAINER"):
        raise SetupError("the data folder is a host folder: run `python3 afclaude.py setup` on the host, from the "
                         "checkout, before the containers exist (in a container it is already a mount)")
    if env.get("AFCLAUDE_DB"):
        raise SetupError("AFCLAUDE_DB is set: it would point the restore at another database; unset it for the setup")
    try:
        chosen: str | None = datadir.data_dir(env, efile)
    except datadir.DataDirError:
        chosen = None
    if chosen is not None:
        out(f"The data folder is already chosen: {chosen} (it is chosen once)")
        if holds_database(chosen):
            out("It holds a database: this part of the setup is done.")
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
    save_choice(efile, folder)
    out(f"Saved {VAR}={folder} in {efile}.")
    out("Next: start the containers (tools/deploy.py, or docker compose -f docker/compose.services.yml up -d --build). "
        "The steps after this one (host checks, working folder, Claude plan, sign-in) are not built yet (phase 5d X3).")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="afclaude setup: the data folder (phase 5c B7).")
    ap.add_argument("--env-file", default=None, help="the environment file to save AFCLAUDE_DATA in (default: docker/.env)")
    a = ap.parse_args(argv)
    try:
        return run(env_file=a.env_file)
    except SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("error: the setup was interrupted: nothing was saved", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
