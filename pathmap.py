#!/usr/bin/env python3
"""pathmap.py: the old-path to new-path map of a restore into a new working root (phase 5d X5, docs/phase5d_plan.md §3.5, D-165).

Pure rules, no file or database access. A map has prefix pairs (a path at or below the old one moves to the same place below
the new one; the longest old path wins) and exact pairs (only that very path moves: the old workspace root of a shared-mode
bundle, whose other contents are not AFClaude's). `looks_like_path` is what the restore's records call "path-like": an
absolute path of at least two components (a slash command such as `/usage` is not one), with no whitespace."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Optional

if TYPE_CHECKING:           # the host's python3 is older than 3.10: the name is only for the type checker
    from typing import TypeGuard

PATH_LIKE = re.compile(r"^/[^\s/\x00][^\s\x00]*/[^\s\x00]+\Z|^/[^\s/\x00]+/[^\s/\x00]+\Z")
MAX_LEN = 4096


def looks_like_path(v: object) -> TypeGuard[str]:
    return isinstance(v, str) and len(v) <= MAX_LEN and PATH_LIKE.match(v) is not None


def _under(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


@dataclass(frozen=True)
class PathMap:
    prefix: tuple[tuple[str, str], ...] = ()
    exact: tuple[tuple[str, str], ...] = ()

    def map(self, path: str) -> Optional[str]:
        """The new path, or None when no pair covers `path`."""
        for old, new in self.exact:
            if path == old:
                return new
        for old, new in sorted(self.prefix, key=lambda p: -len(p[0])):
            if _under(path, old):
                return new.rstrip("/") + path[len(old.rstrip("/")):]
        return None

    def to_json(self) -> dict[str, Any]:
        return {"prefix": [list(p) for p in self.prefix], "exact": [list(p) for p in self.exact]}

    @staticmethod
    def from_json(d: Any) -> "PathMap":
        if not isinstance(d, Mapping) or set(d) != {"prefix", "exact"}:
            raise ValueError("a path map is {prefix: [[old, new]...], exact: [[old, new]...]}")
        pairs: dict[str, tuple[tuple[str, str], ...]] = {}
        for k in ("prefix", "exact"):
            rows = d[k]
            if not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == 2 and all(
                    isinstance(x, str) and x.startswith("/") and len(x) <= MAX_LEN for x in r) for r in rows):
                raise ValueError(f"path map {k} must be a list of [old, new] absolute paths")
            pairs[k] = tuple((r[0], r[1]) for r in rows)
        return PathMap(pairs["prefix"], pairs["exact"])

    def olds(self) -> list[str]:
        return [o for o, _n in (*self.exact, *self.prefix)]

    def walk(self, value: Any, where: str, unmapped: list[str]) -> Any:
        """`value` (JSON data) with every path-like string mapped; a path-like string no pair covers is listed in `unmapped`
        as `<where>: <it>` and kept (the restore record names it: nothing is silently kept); free text that holds an old path is
        listed the same way (not rewritten)."""
        if isinstance(value, str):
            if not looks_like_path(value):
                if any(o in value for o in self.olds()):          # free text, a path with a space: not rewritten, never silent
                    unmapped.append(f"{where}: embedded old path in text: {value[:120]}")
                return value
            new = self.map(value)
            if new is None:
                unmapped.append(f"{where}: {value}")
                return value
            return new
        if isinstance(value, list):
            return [self.walk(v, where, unmapped) for v in value]
        if isinstance(value, dict):
            return {k: self.walk(v, where, unmapped) for k, v in value.items()}
        return value


def new_root_refusal(old_root: str, new_root: str, same_host: bool = True) -> Optional[str]:
    """Why `new_root` can't take the restore of a bundle made at `old_root`, or None (D-187, D-400; phase 5d X5 (d)): the same folder,
    a folder inside the old workspace or one that holds it. The old and the new sessions, transcripts and clones would not be
    separable (the move leaves the old tree untouched, 5e). Only on the same host: on another server the old tree is not there and
    the same folder layout is fine (`same_host` False: nothing is refused)."""
    if not same_host:
        return None
    if _under(new_root, old_root):
        return (f"the new working folder {new_root} is the old one or inside it ({old_root}): the old tree stays as it is "
                "(a move never touches it), so the new folder must be somewhere else")
    if _under(old_root, new_root):
        return (f"the new working folder {new_root} holds the old one ({old_root}): choose a folder beside it, not above it")
    return None
