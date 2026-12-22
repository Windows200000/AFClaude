#!/usr/bin/env python3
"""Phase 5e G3 (docs/phase5e_plan.md §3.8; D-093/D-318 public repo, D-187 no baked-in places): no tracked file names an absolute
host path. The scan has no host path of its own: it derives them at run time (the folders above this checkout, the checkout of
the main worktree, the home directory) and adds generic patterns (a user's home folder, a capitalised mount name).
Exempt: docs/ (design history), the build log (PROGRESS/GOALS/EXCEPTIONS) and the two files named in ALLOWED, each with its
reason; a new place is never added here without one."""
import os
import pwd
import re
import socket
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = ("docs/",)
SKIP_FILES = ("PROGRESS.md", "GOALS.md", "EXCEPTIONS.md", "BACKLOG.md")
ALLOWED = {
    "ka_resume.sh": "a host kit file: its two defaults go with the one kit version (plan 5e E3), changing it alone would "
                    "change the kit's pinned hash",
    "docker/host_exec.py": "the retired pre-kit bridge (replaced by docker/host-kit/); removed with the 5e clean-up (E8)",
}
HOME_NAMES_OK = {"afclaude", "user", "you", "youruser", "owner", "someone", "me", "x", "name", "runner", "node", "app"}
GENERIC = (re.compile(r"(?<![\w.])/home/([A-Za-z_][\w-]*)/"), re.compile(r"(?<![\w.])/Users/([A-Za-z_][\w-]*)/"),
           re.compile(r"(?<![\w.])/mnt/[A-Z][A-Za-z0-9]+/"))


def tracked() -> list[str]:
    out = subprocess.run(["git", "-C", HERE, "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def placeholder(name: str) -> bool:
    return name in HOME_NAMES_OK or name in ("root", "work", "tmp", "builds") or len(name) <= 2


def own_places(here: str = HERE) -> list[str]:
    """The places of THIS host that must not be in the tree: the folders above the checkout (two components or more) and
    the main checkout's when this is a linked worktree, and the home directory. A place with a placeholder component (a clone
    under /home/user, a CI runner's work folder) is not one: the tree may name those."""
    places = set()
    for start in (here, os.path.dirname(os.path.realpath(subprocess.run(
            ["git", "-C", here, "rev-parse", "--git-common-dir"], capture_output=True, text=True).stdout.strip() or here))):
        p = os.path.dirname(os.path.abspath(start))
        while p.count("/") >= 2:
            places.add(p)
            p = os.path.dirname(p)
    home = os.path.expanduser("~")
    if home.count("/") >= 2:
        places.add(home)
    return sorted(pl for pl in places if not any(placeholder(c) for c in pl.split("/") if c))


def own_words() -> list["re.Pattern[str]"]:
    """Host details that are not paths, derived at run time: this account's name, the host's name and its family (the same
    letters with any number: the owner's other hosts), and the dash-encoded form of each place (Claude Code's project folder
    names)."""
    out = []
    user = pwd.getpwuid(os.getuid()).pw_name
    if not placeholder(user):
        out.append(re.compile(r"(?<![\w-])" + re.escape(user) + r"(?![\w-])"))
    label = socket.gethostname().split(".")[0]
    stem = re.sub(r"[0-9]+$", "", label)
    if len(stem) >= 3 and not placeholder(stem):
        out.append(re.compile(r"(?<![A-Za-z0-9])" + re.escape(stem) + r"[0-9]+(?![A-Za-z0-9])"))
    for pl in own_places():
        out.append(re.compile(r"(?<![A-Za-z0-9])" + re.escape(re.sub(r"[^A-Za-z0-9]", "-", pl)) + r"(?![A-Za-z0-9])"))
    return out


def findings(files: list[str], read, places: list[str], words: list["re.Pattern[str]"] = ()) -> list[str]:
    out = []
    for rel in files:
        if rel.startswith(SKIP_DIRS) or rel in SKIP_FILES or rel in ALLOWED:
            continue
        try:
            text = read(rel)
        except (OSError, UnicodeError):
            continue
        for n, line in enumerate(text.split("\n"), 1):
            hit = next((pl for pl in places if re.search(r"(?<![\w.])" + re.escape(pl) + r"(?![\w-])", line)), None)
            if hit is None:
                m = next((m for w in words for m in [w.search(line)] if m), None)
                hit = m.group(0) if m else None
            if hit is None:
                for g in GENERIC:
                    m = g.search(line)
                    if m and not (g.groups and (m.group(1) in HOME_NAMES_OK or len(m.group(1)) <= 2)):
                        hit = m.group(0)
                        break
            if hit:
                out.append(f"{rel}:{n}: {hit}")
    return out


def read_file(rel: str) -> str:
    with open(os.path.join(HERE, rel), encoding="utf-8") as fh:
        return fh.read()


class NoHostPaths(unittest.TestCase):
    def test_the_tree_names_no_host_path(self) -> None:
        found = findings(tracked(), read_file, own_places(), own_words())
        self.assertEqual(found, [], "an absolute host path in a tracked file: take it from the settings, the launch plan or "
                                    "the checkout's own location, or use a placeholder (/path/to/..)")

    def test_the_scan_fails_on_a_planted_path(self) -> None:
        places = own_places()
        self.assertTrue(places or os.path.expanduser("~").count("/") < 2)
        planted = {"a.py": "x = '" + (places[0] if places else "/mnt/Volume") + "/work/app'\n",
                   "b.sh": "cd /home/" + "carol/projects\n", "c.md": "see /Users/" + "dave/dev for it\n",
                   "ok.md": "use /path/to/checkout and /home/user/x and /srv/afclaude\n",
                   "docs/x.md": "/home/" + "carol/old\n", "ka_resume.sh": "/home/" + "carol/kit\n"}
        got = findings(list(planted), planted.__getitem__, places)
        self.assertEqual(sorted(g.split(":")[0] for g in got), ["a.py", "b.sh", "c.md"], got)

    def test_the_scan_derives_the_account_and_the_encoded_places(self) -> None:
        words = own_words()
        planted = {}
        user = pwd.getpwuid(os.getuid()).pw_name
        if not placeholder(user):
            planted["u.py"] = f"USER = '{user}'\n"
        places = own_places()
        if places:
            planted["e.py"] = "d = '~/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", places[-1]) + "/memory'\n"
        planted["ok.py"] = "USER = 'someone'\n"
        got = findings(list(planted), planted.__getitem__, places, words)
        self.assertEqual(sorted(g.split(":")[0] for g in got), sorted(k for k in planted if k != "ok.py"), got)

    def test_a_clone_under_a_placeholder_home_or_a_runner_has_no_forbidden_places(self) -> None:
        for name in ("user", "runner", "work"):
            self.assertTrue(placeholder(name))
        self.assertFalse(placeholder("somebody"))

    def test_every_exemption_still_needs_itself(self) -> None:
        tr = set(tracked())
        for rel in ALLOWED:
            self.assertIn(rel, tr, f"{rel} is gone: drop its exemption")


if __name__ == "__main__":
    unittest.main()
