#!/usr/bin/env python3
"""Delete the build folders AFClaude made inside its own working copies (D-450), a plain `rm -rf` being refused by
the permission rules. Without --apply it only lists what it would delete, with sizes.

    python3 tools/clean_builds.py [--apply] [--keep NAME ...] [--checkout PATH] [WORKTREE ...]

WORKTREE is a working copy's folder name or path; without one, all of them. --keep NAME leaves out a working copy
(folder name) or one kind of build folder (node_modules, dist, dist-preview, .node) everywhere. --checkout PATH takes
the working copies of another checkout of this repository (the same origin URL) instead of this one's.

A working copy: a linked worktree of the checkout (`git worktree list`) whose folder name starts with AFClaude-wt-;
never a main checkout. In it, only the web build's folders (TARGETS: dashboard/web and tools/node.py put them there;
anything else with such a name, e.g. inside a .venv, was not made by AFClaude's build) that are git-ignored and hold
no tracked file, reached through no symlink and lying wholly on the worktree's file system (no mount point inside).
A worktree a process runs in (same user: cwd or executable inside it, or a python/node/npm run of a file in it) is
refused. A deletion that fails stops the whole run (D-235).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from typing import List, Optional, Set, Tuple

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREFIX = "AFClaude-wt-"
NAMES = ("node_modules", "dist", "dist-preview", ".node")
BUILD_PARENT = os.path.join("dashboard", "web")
TARGETS = tuple(os.path.join(BUILD_PARENT, n) for n in NAMES)
PROC = "/proc"
RUNNERS = ("python", "node", "npm", "npx")


class CleanError(Exception):
    """Nothing more may be deleted."""


def git(repo: str, *args: str, ok: Tuple[int, ...] = (0,)) -> "subprocess.CompletedProcess[str]":
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}     # a hook's GIT_DIR would redirect -C
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env, timeout=60)
    if r.returncode not in ok:
        raise CleanError(f"git {' '.join(args)} in {repo} failed (rc {r.returncode}): {r.stderr.strip()[:300]}")
    return r


def origin_url(repo: str) -> str:
    return git(repo, "config", "--get", "remote.origin.url", ok=(0, 1)).stdout.strip()


def own_worktrees(checkout: str) -> List[str]:
    """The linked worktrees AFClaude made; `git worktree list` names the main checkout first."""
    listed = [line[len("worktree "):] for line in git(checkout, "worktree", "list", "--porcelain").stdout.splitlines()
              if line.startswith("worktree ")]
    return [p for p in listed[1:] if os.path.basename(p).startswith(PREFIX)]


def common_dir(repo: str) -> str:
    out = git(repo, "rev-parse", "--git-common-dir").stdout.strip()
    return os.path.realpath(os.path.join(repo, out))


def not_the_worktree(checkout: str, wt: str) -> Optional[str]:
    """-> why the folder at a listed path cannot be taken as that worktree."""
    if not os.path.isdir(wt):
        return "the folder is gone"
    if os.path.realpath(wt) != wt:
        return "its path goes through a symlink"
    if not os.path.isfile(os.path.join(wt, ".git")):
        return "not a linked worktree"
    if common_dir(wt) != common_dir(checkout):
        return "belongs to another repository"
    return None


def running(wt: str, proc: str) -> List[str]:
    """The same user's processes that use this worktree. A process that hides its cwd (not dumpable, e.g. an sshd
    session) is judged by its command line alone: a build or test run is never such a process."""
    def inside(path: str) -> bool:
        return path == wt or path.startswith(wt + os.sep)

    def link(path: str) -> str:
        try:
            return os.readlink(path)
        except PermissionError:
            return ""

    found = []
    for pid in os.listdir(proc):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        base = os.path.join(proc, pid)
        try:
            if os.stat(base).st_uid != os.getuid():
                continue
            cwd, exe = link(os.path.join(base, "cwd")), link(os.path.join(base, "exe"))
            with open(os.path.join(base, "cmdline"), "rb") as f:
                argv = f.read().decode("utf-8", "replace").split("\0")
        except (FileNotFoundError, ProcessLookupError):      # it ended meanwhile
            continue
        runs = any(os.path.basename(p).startswith(RUNNERS) for p in (argv[0], exe))
        names_it = runs and any(re.search(re.escape(wt) + r"(?=$|[/\s:'\"])", a) or
                                (cwd and a and inside(os.path.normpath(os.path.join(cwd, a)))) for a in argv[1:])
        if (cwd and inside(cwd)) or (exe and inside(exe)) or names_it:
            found.append(f"pid {pid} ({os.path.basename(argv[0]) or '?'})")
    return found


def mount_points(proc: str) -> List[str]:
    with open(os.path.join(proc, "self", "mountinfo")) as f:
        return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), line.split()[4]) for line in f]


def device(path: str) -> int:
    return os.lstat(path).st_dev


def _raise(e: OSError) -> None:
    raise e


def kept_reason(wt: str, rel: str, proc: str) -> Optional[str]:
    """-> why this existing build folder stays, None when it may be deleted."""
    root_dev, path = device(wt), wt
    for part in rel.split(os.sep):
        path = os.path.join(path, part)
        if os.path.islink(path):
            return f"symlink: {os.path.relpath(path, wt)}"
        if not os.path.isdir(path):
            return f"not a directory: {os.path.relpath(path, wt)}"
        if device(path) != root_dev:
            return "another file system"
    if git(wt, "ls-files", "--", rel).stdout:
        return "holds tracked files"
    if git(wt, "check-ignore", "-q", "--", rel, ok=(0, 1)).returncode != 0:
        return "not git-ignored"
    if any(m == path or m.startswith(path + os.sep) for m in mount_points(proc)):
        return "another file system (a mount point inside)"
    for top, dirs, _ in os.walk(path, onerror=_raise):
        if any(device(os.path.join(top, d)) != root_dev for d in dirs):
            return "another file system inside"
    return None


def size_of(path: str, seen: Set[Tuple[int, int]]) -> int:
    """Disk bytes under path, symlinks not followed, a hard-linked file counted once per run."""
    total = os.lstat(path).st_blocks * 512
    for top, dirs, files in os.walk(path, onerror=_raise):
        for name in dirs + files:
            st = os.lstat(os.path.join(top, name))
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_blocks * 512
    return total


def delete(wt: str, rel: str) -> None:
    """rmtree the folder from a file descriptor of its parent, opened one component at a time without following
    symlinks: a component swapped for a symlink after the checks makes this raise instead of leading elsewhere."""
    if not shutil.rmtree.avoids_symlink_attacks:
        raise CleanError("this Python's rmtree does not resist symlink attacks")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    *parents, name = rel.split(os.sep)
    fd = os.open(wt, flags)
    try:
        for part in parents:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        back = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fchdir(fd)                      # rmtree has no dir_fd before Python 3.11
            shutil.rmtree(name)
        finally:
            os.fchdir(back)
            os.close(back)
    finally:
        os.close(fd)


def mb(size: int) -> str:
    return f"{size / 1e6:.1f} MB"


def clean(args: argparse.Namespace, here: str, proc: str) -> int:
    checkout = here
    if args.checkout:
        checkout = os.path.realpath(args.checkout)
        mine = origin_url(here)
        if not mine or origin_url(checkout) != mine:
            raise CleanError(f"{args.checkout} has another origin URL than this repository (or one has none)")
    found = own_worktrees(checkout)

    def lookup(name: str) -> str:
        for wt in found:
            if name == os.path.basename(wt) or os.path.realpath(name) == wt:
                return wt
        raise CleanError(f"{name} is not one of AFClaude's working copies of this checkout")

    keep_kinds = {k for k in args.keep if k in NAMES}
    keep_wts = {lookup(k) for k in args.keep if k not in NAMES}
    named = [lookup(n) for n in args.worktrees]
    total, refused = 0, False
    seen: Set[Tuple[int, int]] = set()
    for wt in named or found:
        label = os.path.basename(wt)
        if wt in keep_wts:
            continue
        why = not_the_worktree(checkout, wt)
        busy = [] if why else running(wt, proc)
        if why or busy:
            print(f"{label}: refused: {why or 'in use by ' + ', '.join(busy)}")
            refused = True
            continue
        for rel in TARGETS:
            path = os.path.join(wt, rel)
            if os.path.basename(rel) in keep_kinds or not os.path.lexists(path):
                continue
            why = kept_reason(wt, rel, proc)
            if why:
                print(f"{label}/{rel}: kept: {why}")
                continue
            size = size_of(path, seen)
            if args.apply:
                busy = running(wt, proc)
                if busy:
                    print(f"{label}: refused: in use by {', '.join(busy)}")
                    refused = True
                    break
                try:
                    delete(wt, rel)
                except OSError as e:
                    raise CleanError(f"deleting {label}/{rel} failed: {e}")
            total += size
            print(f"{label}/{rel}: {'deleted' if args.apply else 'would delete'} {mb(size)}")
    print(f"total {'deleted' if args.apply else 'to delete'}: {mb(total)}")
    return 1 if refused and named else 0


def main(argv: Optional[List[str]] = None, here: Optional[str] = None, proc: str = PROC) -> int:
    ap = argparse.ArgumentParser(description="Delete AFClaude's own build folders in its working copies (D-450).")
    ap.add_argument("--apply", action="store_true", help="delete (without it: only list)")
    ap.add_argument("--keep", nargs="+", default=[], metavar="NAME", help="a working copy or a folder kind to leave")
    ap.add_argument("--checkout", metavar="PATH", help="another checkout of this repository")
    ap.add_argument("worktrees", nargs="*", metavar="WORKTREE")
    try:
        return clean(ap.parse_args(argv), here or HERE, proc)
    except (CleanError, OSError, subprocess.TimeoutExpired) as e:
        print(f"clean_builds: stopped: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
