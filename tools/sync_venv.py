#!/usr/bin/env python3
"""Make the repo's .venv equal to what it is built from (phase 6a S3).

The venv holds exactly the pins of docker/requirements.txt (what the image runs), requirements-dashboard.txt
(not in the image yet) and requirements-dev.txt (the type gate), so the suites run on the versions of production.
This installs those pins, removes every other package (pip itself stays) and fails unless the result is equal
(D-235). test_environment.py runs the same comparison. A missing venv is created with python3.12.

    .venv/bin/python tools/sync_venv.py           # or: python3 tools/sync_venv.py
    .venv/bin/python tools/sync_venv.py --check   # change nothing; print the differences, exit 1 if any
    ... --venv DIR                                # another venv than <repo>/.venv
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HASHED = ("docker/requirements.txt", "requirements-dashboard.txt")   # installed with --require-hashes
UNHASHED = ("requirements-dev.txt",)   # installed with --no-deps: their dependencies are pinned in these files
PYTHON = "python3.12"                  # what the image runs
KEPT = frozenset({"pip"})              # comes with the venv, pinned nowhere


class VenvError(RuntimeError):
    """The venv can't be made equal to the pins."""


def _name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_pins(paths: list[str]) -> dict[str, str]:
    """{normalized name: version} over the files. A line that is no `name==version`, comment or hash is an
    error (it would be a requirement the comparison doesn't see), and so are two versions of one package."""
    pins: dict[str, str] = {}
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                text = line.split("#", 1)[0].strip().rstrip("\\").strip()
                if not text or text.startswith("--hash="):
                    continue
                match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.+!]+)", text)
                if match is None:
                    raise VenvError(f"{path}: not a `name==version` pin: {text!r}")
                name, version = _name(match[1]), match[2]
                if pins.setdefault(name, version) != version:
                    raise VenvError(f"{path}: {name}=={version}, another file pins {pins[name]}")
    return pins


def repo_pins() -> dict[str, str]:
    return read_pins([os.path.join(ROOT, f) for f in HASHED + UNHASHED])


def _run(args: list[str], *, capture: bool = False) -> str:
    done = subprocess.run(args, text=True, stdout=subprocess.PIPE if capture else None)
    if done.returncode != 0:
        raise VenvError(f"exit {done.returncode}: {' '.join(args)}")
    return done.stdout or ""


def installed(python: str) -> dict[str, str]:
    """{normalized name: version} of the packages `python` has."""
    listed = json.loads(_run([python, "-m", "pip", "list", "--format=json", "--disable-pip-version-check"],
                             capture=True))
    return {_name(p["name"]): str(p["version"]) for p in listed}


def differences(pins: dict[str, str], have: dict[str, str]) -> list[str]:
    out = []
    for name in sorted(set(pins) | set(have)):
        if name not in have:
            out.append(f"{name}: missing, pinned {pins[name]}")
        elif name not in pins:
            if name not in KEPT:
                out.append(f"{name}: {have[name]} installed, pinned nowhere")
        elif have[name] != pins[name]:
            out.append(f"{name}: {have[name]} installed, pinned {pins[name]}")
    return out


def sync(venv: str) -> None:
    python = os.path.join(venv, "bin", "python")
    if not os.path.exists(python):
        base = shutil.which(PYTHON)
        if base is None:
            raise VenvError(f"no {PYTHON} on PATH to create {venv}")
        _run([base, "-m", "venv", venv])
    _run([python, "-c", "import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else "
                        "f'{sys.prefix} is not a Python 3.12 venv')"])
    pins = repo_pins()
    pip = [python, "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    hashed = [a for f in HASHED for a in ("-r", os.path.join(ROOT, f))]
    unhashed = [a for f in UNHASHED for a in ("-r", os.path.join(ROOT, f))]
    _run(pip + ["--require-hashes"] + hashed)
    _run(pip + ["--no-deps"] + unhashed)
    extra = sorted(set(installed(python)) - set(pins) - KEPT)
    if extra:
        _run([python, "-m", "pip", "uninstall", "-q", "-y", "--disable-pip-version-check", *extra])
    _run([python, "-m", "pip", "check", "--disable-pip-version-check"])
    left = differences(pins, installed(python))
    if left:
        raise VenvError("still different after the install:\n" + "\n".join(left))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--venv", default=os.path.join(ROOT, ".venv"), help="default: <repo>/.venv")
    parser.add_argument("--check", action="store_true", help="only print the differences")
    args = parser.parse_args(argv)
    try:
        if args.check:
            found = differences(repo_pins(), installed(os.path.join(args.venv, "bin", "python")))
            print("\n".join(found) or "equal")
            return 1 if found else 0
        sync(args.venv)
    except (VenvError, OSError) as exc:
        print(f"tools/sync_venv.py: {exc}", file=sys.stderr)
        return 1
    print(f"{args.venv} equals {', '.join(HASHED + UNHASHED)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
