#!/usr/bin/env python3
"""The throwaway Claude login a dress rehearsal of the phase 5e cut-over borrows (tools/cutover_5e.py; docs/phase5d_x0_spike.md part 2).

Two folders can't share one login: the first refresh in one of them signs the other out at once, and the refresh token is used up by it. So
the login is MOVED (one rename), never copied: exactly one folder holds it at any time, and what comes back is the state it has then, with
whatever Claude Code refreshed in the meantime. Several rehearsals in a row can use the same login this way.

A journal file says which side has it: it names the rehearsal BEFORE the rename away and the throwaway folder only AFTER the rename back, so
an interrupted run (Ctrl-C, a killed terminal, a reboot) always leaves "look in both places", which `give_back` settles from what is there.
It holds paths and a time, never anything of the login.

Only a login made for this may be used: `Throwaway.problems` refuses every folder that is or lies in/around a Claude folder in use, links of
any kind, a file others can read, and a login another folder holds too (the tokens are compared in memory only; nothing of them is printed,
logged or stored)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, FrozenSet, List, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import cutover_5b  # noqa: E402  (replace_file: the one atomic file write)
import export  # noqa: E402  (the names of the two files)

ACCOUNT_KEY = "oauthAccount"     # of .claude.json: who is signed in (export.ACCOUNT_KEYS without the API keys and the machine's own id)
THROWAWAY, REHEARSAL = "throwaway", "rehearsal"      # the two holders the journal can name
QUIET_WAIT = 120.0               # how long give_back waits for a Claude process that still uses the rehearsal's folder
QUIET_POLL = 2.0
ENDS_SOON = 12 * 3600.0          # a login that ends within this is not lent: the two rehearsals in a row need it


class LoginError(RuntimeError):
    """The login could not be taken or given back (the text says where it is)."""


class LoginLost(LoginError):
    """Neither folder holds a working login any more: the throwaway folder needs a new sign-in."""


@dataclass(frozen=True)
class Login:
    """What a folder's login file says, without its tokens. `live`: it has both tokens (Claude Code empties them when a login is refused)."""
    there: bool
    live: bool = False
    expires: float = 0.0                          # ms; moves up with every refresh: the newer of two states
    ends: float = 0.0                             # ms; the end of the refresh token (0 = not stated)
    marks: FrozenSet[str] = frozenset()           # digests of the tokens, to compare two files; never shown


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def login_file(folder: str) -> str:
    return os.path.join(folder, export.CREDENTIALS_FILE)


def read_login(folder: str) -> Login:
    """The login of a Claude folder. A file that can't be read or isn't the login's shape raises: it is never taken for "no login"."""
    path = login_file(folder)
    if not os.path.lexists(path):
        return Login(False)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        doc = json.loads(text) if text.strip() else {}
        oauth = doc.get("claudeAiOauth") or {}
        tokens = [oauth.get("accessToken") or "", oauth.get("refreshToken") or ""]
        expires, ends = float(oauth.get("expiresAt") or 0), float(oauth.get("refreshTokenExpiresAt") or 0)
        marks = frozenset(hashlib.sha256(t.encode()).hexdigest() for t in tokens if t)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise LoginError(f"the login file {path} could not be read ({type(e).__name__}); it was left as it is") from None
    return Login(True, all(tokens), expires, ends, marks)


def users_of(folder: str) -> List[int]:
    """The processes of this user that run with CLAUDE_CONFIG_DIR = `folder` (read from /proc; nothing is signalled)."""
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as fh:
                env = fh.read().split(b"\0")
        except OSError:                           # gone meanwhile, or another user's: it can't use a 0600 file of ours
            continue
        for item in env:
            if item.startswith(b"CLAUDE_CONFIG_DIR=") and os.path.normpath(os.fsdecode(item.partition(b"=")[2])) == folder:
                out.append(int(name))
    return out


def sync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def device(path: str) -> int:
    """The file system `path` is on, or will be once it is made."""
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return os.stat(path).st_dev


class Throwaway:
    """One throwaway folder `src`, lent to the rehearsal's Claude folder `dst`, with the journal at `journal`."""

    def __init__(self, journal: str, say: Callable[[str], object], *, users: Callable[[str], List[int]] = users_of,
                 sleep: Callable[[float], object] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.journal, self.say, self.users, self.sleep, self.clock, self.now = journal, say, users, sleep, clock, now

    # --- the journal ---

    def lent(self) -> Optional[dict[str, str]]:
        """{"src", "dst", "at"} while the journal says the rehearsal has the login (or may have it), else None."""
        if not os.path.lexists(self.journal):
            return None
        try:
            with open(self.journal, encoding="utf-8") as fh:
                doc = json.load(fh)
            if doc["holder"] == THROWAWAY:
                return None
            if doc["holder"] != REHEARSAL:
                raise ValueError(doc["holder"])
            return {k: str(doc[k]) for k in ("src", "dst", "at")}
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise LoginError(f"{self.journal} (which folder has the throwaway login) can't be read ({type(e).__name__}): look for "
                             f"{export.CREDENTIALS_FILE} in both folders by hand before anything is emptied") from e

    def note(self, holder: str, src: str, dst: str) -> None:
        cutover_5b.replace_file(self.journal, json.dumps({"holder": holder, "src": src, "dst": dst, "at": self.now().strftime("%Y-%m-%dT%H:%M:%SZ")},
                                                         indent=2) + "\n")
        sync_dir(os.path.dirname(self.journal))

    # --- what may be used ---

    def problems(self, src: str, dst: str, in_use: Sequence[str], apart: Sequence[str]) -> List[str]:
        """Why the login in `src` may not be lent to `dst` ([] = it may). `in_use`: the Claude folders of the owner and of AFClaude (never a
        source, nor holding the same login); `apart`: folders the throwaway one must have nothing to do with (the new and old data, ...)."""
        fix = f"sign in there: CLAUDE_CONFIG_DIR={src} claude auth login"
        if not os.path.isabs(src) or os.path.normpath(src) != src or os.path.realpath(src) != src:
            return [f"{src!r} is not a plain absolute path without links"]
        if not os.path.isdir(src):
            return [f"{src} is not a folder"]
        for other in (*in_use, *apart, dst):
            for p in {os.path.normpath(other), os.path.realpath(other)}:
                if inside(src, p) or inside(p, src):
                    return [f"{src} is, holds or lies in {other}, which is in use: only a folder made for the rehearsal may be used"]
        if self.bad_mode(os.stat(src)):
            return [f"{src} is not yours alone (owner and mode 700)"]
        path = login_file(src)
        if not os.path.lexists(path):
            return [f"{src} is not signed in: {fix}"]
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or self.bad_mode(st):
            return [f"{path} is a link, has a second name or is not yours alone (mode 600): it may be another folder's login"]
        login = read_login(src)
        if not login.live:
            return [f"{src} is signed out: {fix}"]
        if login.ends and login.ends <= (self.now().timestamp() + ENDS_SOON) * 1000:
            return [f"the login in {src} has ended or ends within {ENDS_SOON / 3600:.0f} hours: {fix}"]
        out = []
        for other in in_use:
            if login.marks & read_login(other).marks:
                out.append(f"{src} holds the same login as {other}: using it would sign that one out")
        if device(src) != device(dst):
            out.append(f"{src} is on another file system than {dst}: the login can only be moved in one step on the same one")
        if self.users(src):
            out.append(f"a Claude process still uses {src}: end it first")
        return out

    @staticmethod
    def bad_mode(st: os.stat_result) -> bool:
        return st.st_uid != os.getuid() or bool(st.st_mode & 0o077)

    # --- moving it ---

    def lend(self, src: str, dst: str) -> None:
        """Move the login of `src` into `dst` (checked by `problems` before) and name its account there."""
        if self.lent() is not None:
            raise LoginError("the throwaway login is still with an earlier rehearsal")
        if not os.path.isdir(dst):
            raise LoginError(f"the rehearsal's Claude folder {dst} does not exist after the setup: no place for the throwaway login")
        if read_login(dst).live:
            raise LoginError(f"{dst} already holds a login: a rehearsal starts without one, nothing was moved")
        busy = self.users(src)               # `problems` looked before the setup, many minutes ago
        if busy:
            raise LoginError(f"a Claude process uses {src} now (pid {', '.join(map(str, busy))}): end it first, nothing was moved")
        account = read_object(os.path.join(src, export.CLAUDE_JSON)).get(ACCOUNT_KEY)
        target = os.path.join(dst, export.CLAUDE_JSON)
        have = read_object(target)
        self.note(REHEARSAL, src, dst)
        self.rename(src, dst)
        if account is not None:
            cutover_5b.replace_file(target, json.dumps({**have, ACCOUNT_KEY: account}, indent=2, sort_keys=True) + "\n")
        self.say(f"  the throwaway login is moved from {src} into {dst}; it goes back when this rehearsal ends, however it ends")

    def rename(self, src: str, dst: str) -> None:
        os.rename(login_file(src), login_file(dst))
        sync_dir(dst)
        sync_dir(src)

    def give_back(self) -> bool:
        """Whatever happened: the login's current state is in the throwaway folder afterwards and nowhere else, and the journal says so.
        -> whether there was anything to give back. Safe to repeat. Raises LoginLost (the journal is closed: neither side has a working login)
        or LoginError (the journal stays open: nothing may be emptied yet)."""
        rec = self.lent()
        if rec is None:
            return False
        src, dst = rec["src"], rec["dst"]
        if not os.path.isdir(src):
            raise LoginError(f"the throwaway folder {src} is gone; its login is in {dst} (nothing there was emptied)")
        busy = self.wait_quiet(dst)
        here, there = read_login(src), read_login(dst)
        # a rename leaves one file; two (somebody signed in again meanwhile) are settled for the newer state, and a dead one never wins
        take = there.there and (not here.there or (there.live, there.expires if there.live else 0) > (here.live, here.expires if here.live else 0))
        if take:
            self.rename(dst, src)                 # replaces an older one in the same step
        elif there.there:
            os.unlink(login_file(dst))
            sync_dir(dst)
        self.note(THROWAWAY, src, dst)
        if not (there if take else here).live:
            raise LoginLost(f"the throwaway login no longer works (Claude refused it, or it is gone): the next rehearsal needs a new sign-in: "
                            f"CLAUDE_CONFIG_DIR={src} claude auth login")
        self.say(f"  the throwaway login is back in {src}")
        if busy:
            raise LoginError(f"the throwaway login is back in {src}, but a Claude process still ran with {dst} (pid {', '.join(map(str, busy))}): if "
                             "it refreshes the login now, the one moved back is signed out. End it, then check the throwaway folder")
        return True

    def wait_quiet(self, folder: str) -> List[int]:
        """The processes that still use the folder after the wait ([] = none): one that refreshed the login after the move would end it."""
        end = self.clock() + QUIET_WAIT
        while True:
            busy = self.users(folder)
            if not busy or self.clock() >= end:
                return busy
            self.sleep(QUIET_POLL)


def read_object(path: str) -> dict[str, Any]:
    """A JSON object file, {} when it is not there."""
    if not os.path.lexists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise LoginError(f"{path} could not be read ({type(e).__name__})") from None
    if not isinstance(doc, dict):
        raise LoginError(f"{path} is not a JSON object")
    return doc
