#!/usr/bin/env python3
"""The list of fixes from reviews that later changes must not undo (D-679): docs/review_fixes.toml.

Loads and checks the list, finds which protected places a change touches (change_manifest.py shows them to the
task-manager before a merge) and looks fixes up by file (`change_manifest.py --fixes FILE...`).

A place is `{file, symbol}` (a symbol as change_manifest names it: function, Class.method, constant) or `{file, line}`
(a distinctive text of one line, where there is no symbol). A test is `file::Class.test_name`.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable

PATH = "docs/review_fixes.toml"
HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = ("id", "review", "date", "wrong", "protects", "places", "tests", "commit", "decisions")


class ReviewFixError(RuntimeError):
    pass


@dataclass(frozen=True)
class Place:
    file: str
    symbol: str = ""
    line: str = ""

    def __str__(self) -> str:
        return f"{self.file}::{self.symbol}" if self.symbol else f"{self.file}: {self.line!r}"


@dataclass(frozen=True)
class Fix:
    id: str
    review: str
    date: str
    wrong: str
    protects: str
    places: tuple[Place, ...]
    tests: tuple[str, ...]
    commit: str
    decisions: tuple[str, ...]


def _toml(text: str) -> dict[str, Any]:
    """tomllib is in Python 3.11+; the host's `python3` is older, so it asks the repo's venv."""
    try:
        import tomllib
    except ModuleNotFoundError:
        py = os.path.join(HERE, ".venv", "bin", "python")
        code = "import json,sys,tomllib; json.dump(tomllib.loads(sys.stdin.read()), sys.stdout)"
        try:
            r = subprocess.run([py, "-I", "-c", code], input=text, capture_output=True, text=True, timeout=60)
        except OSError as e:
            raise ReviewFixError(f"{PATH}: reading TOML needs Python 3.11+ ({py}: {e})") from e
        if r.returncode:
            raise ReviewFixError(f"{PATH}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else 'unreadable'}")
        out: dict[str, Any] = json.loads(r.stdout)
        return out
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ReviewFixError(f"{PATH}: {e}") from e


def parse(text: str) -> list[Fix]:
    """The fixes of the list's text; a missing or wrong field and a repeated id raise."""
    fixes: list[Fix] = []
    seen: set[str] = set()
    for i, d in enumerate(_toml(text).get("fix", []), 1):
        name = d.get("id", f"entry {i}")
        if set(d) != set(FIELDS):
            raise ReviewFixError(f"{name}: fields {sorted(set(FIELDS) ^ set(d))} missing or unknown")
        if not re.fullmatch(r"RF-\d{3}", d["id"]) or d["id"] in seen:
            raise ReviewFixError(f"{name}: id must be RF-nnn and unique")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d["date"]):
            raise ReviewFixError(f"{name}: date must be YYYY-MM-DD")
        if not all(isinstance(d[k], str) and d[k].strip() for k in ("review", "wrong", "protects", "commit")):
            raise ReviewFixError(f"{name}: review, wrong, protects and commit must be text")
        if not all(re.fullmatch(r"D-\d+", x) for x in d["decisions"]):
            raise ReviewFixError(f"{name}: decisions must be D-nnn ids")
        if not all(re.fullmatch(r"[^:]+::[\w.]+", x) for x in d["tests"]):
            raise ReviewFixError(f"{name}: tests must be file::Class.test_name")
        places = []
        for p in d["places"]:
            if set(p) not in ({"file", "symbol"}, {"file", "line"}) or not all(p.values()):
                raise ReviewFixError(f"{name}: a place is file plus symbol or line")
            places.append(Place(**p))
        if not places:
            raise ReviewFixError(f"{name}: no places")
        seen.add(d["id"])
        fixes.append(Fix(d["id"], d["review"], d["date"], d["wrong"], d["protects"], tuple(places),
                         tuple(d["tests"]), d["commit"], tuple(d["decisions"])))
    return fixes


Reader = Callable[[str], "str | None"]        # path -> the file's text, None when it does not exist


def missing(fix: Fix, read: Reader, symbols: Callable[[str], "set[str]"]) -> list[str]:
    """Places and tests of `fix` that do not exist in the tree `read` gives."""
    out = []
    for p in fix.places:
        text = read(p.file)
        if text is None or (p.symbol and p.symbol not in symbols(text)) or (p.line and p.line not in text):
            out.append(f"place {p}")
    for t in fix.tests:
        path, _, qual = t.partition("::")
        text = read(path)
        if text is None or qual not in symbols(text):
            out.append(f"test {t}")
    return out


def line_touched(needle: str, old: str | None, new: str | None) -> bool:
    """True when a change removes or rewrites a line holding `needle`, or adds lines right next to one."""
    a, b = (old or "").splitlines(), (new or "").splitlines()
    mine = {i for i, ln in enumerate(a) if needle in ln}
    if not mine:
        return False
    if len(mine) != sum(needle in ln for ln in b):
        return True
    for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "insert" and (i1 in mine or i1 - 1 in mine):
            return True
        if tag != "equal" and any(i1 <= i < i2 for i in mine):
            return True
    return False


def symbol_touched(symbol: str, changed: "set[str]") -> bool:
    """A change to the symbol itself, or to anything inside it (a class's method)."""
    return any(c == symbol or c.startswith(symbol + ".") for c in changed)


def for_files(fixes: list[Fix], files: list[str]) -> list[Fix]:
    """The fixes with a place or a test in one of `files` (repo-relative paths)."""
    want = {os.path.normpath(f) for f in files}
    return [x for x in fixes if want & ({p.file for p in x.places} | {t.partition("::")[0] for t in x.tests})]


def describe(fix: Fix) -> str:
    """One fix, compact, for a brief."""
    lines = [f"{fix.id} [{fix.review}, {fix.date}] {fix.protects}"]
    lines += [f"    place: {p}" for p in fix.places]
    lines += [f"    test: {t}" for t in fix.tests] or ["    test: none"]
    if fix.decisions:
        lines.append(f"    decisions: {', '.join(fix.decisions)}")
    return "\n".join(lines)
