"""The data directory (AFCLAUDE_DATA), which has no default (D-180, D-187; phase 5c B7).

Stdlib only and no AFClaude import, so a hook that must stay fast (hooks/delegation_reminder.py) and the setup
(setup_cli.py) can use the same rule as store.py: `data_dir()` is the one answer to "where is this install's data".
"""
from __future__ import annotations

import os
from collections.abc import Mapping

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(HERE, "docker", ".env")     # the setup's environment file (gitignored, machine-specific)


class DataDirError(ValueError):
    """AFCLAUDE_DATA, the data directory, is not set (or is not an absolute path). It has no default (D-180, D-187):
    the setup chooses it; nothing here guesses a place for the database."""


def _env_file_value(name: str, env_file: str) -> str:
    """The last `name=value` line of the setup's environment file (quotes stripped), "" when the file or the line
    is not there. The same reading compose does and tools/deploy.py's env_value does."""
    value = ""
    try:
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                key, sep, v = line.strip().partition("=")
                if sep and key.strip() == name:
                    value = v.strip().strip("'\"")
    except FileNotFoundError:
        pass
    return value


def data_dir(environ: Mapping[str, str] | None = None, env_file: str | None = None) -> str:
    """The data directory: $AFCLAUDE_DATA, else (a host process only, not in the image) the `AFCLAUDE_DATA` line of
    the setup's environment file docker/.env, which compose reads for the same variable; neither set is a
    DataDirError, never a guess (D-180: no default). In the image compose and the Dockerfile set it to the mount
    point, so no file is read there. An absolute path only: a relative one would mean another place per working
    directory."""
    env = os.environ if environ is None else environ
    v = (env.get("AFCLAUDE_DATA") or "").strip()
    where = "the environment"
    if not v and not env.get("AFCLAUDE_IN_CONTAINER"):
        v = _env_file_value("AFCLAUDE_DATA", env_file or ENV_FILE).strip()
        where = env_file or ENV_FILE
    if not v:
        raise DataDirError("AFCLAUDE_DATA is not set: it is the folder that holds the database, the keys and the logs, "
                           "and it has no default (D-180). Run `afclaude setup` to choose it, or set it in the "
                           "environment (a container: the compose variable AFCLAUDE_DATA) or as AFCLAUDE_DATA=/path "
                           f"in {env_file or ENV_FILE}")
    if not os.path.isabs(v):
        raise DataDirError(f"AFCLAUDE_DATA must be an absolute path, not {v!r} (from {where})")
    return os.path.normpath(v)


def import_dir(environ: Mapping[str, str] | None = None, env_file: str | None = None) -> str:
    """`data_dir()` for a module that needs a path when it is imported. A linked git worktree (its .git is a file) has
    no data folder by design: there the paths point at its own unused `data/`, so importing works and the hook or
    command that runs (a SessionStart hook in a worker's session) says "could not be built" itself, because everything
    that opens the database still raises DataDirError. Everywhere else (the live checkout, a copy, the image) an
    unset folder is the same error as `data_dir()`."""
    try:
        return data_dir(environ, env_file)
    except DataDirError:
        if os.path.isfile(os.path.join(HERE, ".git")):
            return os.path.join(HERE, "data")
        raise
