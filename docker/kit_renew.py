#!/usr/bin/env python3
"""The host kit renews itself and goes back: `install_host_bridge.sh --renew VERSION FINGERPRINT` and `--back`
(docs/host_part_update_plan.md sections 2 and 5, D-692, D-696), and `--undo`, which tools/deploy.py uses when what
came after one of the two failed: back to the version folder that run started from. A renewal makes one new version folder and moves the
link `current`; authorized_keys, the key, host.json and ~/.local/bin/afclaude are never written.

The kit's files are read with `git cat-file` from the commit checked out in host.json's `repo`, never from the working
folder, and VERSION and FINGERPRINT are compared with that commit (parsed, not run) before anything of it runs.

One lock (renew.lock) and one state file (renew.state: running, done or failed, with reason and time) beside host.json.
`running` with the lock free is a run that was cut off (`status`). Nothing tries again by itself. Stdlib only, Python 3.9.

A copy is part of the kit: the bridge's `kit-renew` (host_exec.py) runs that installed copy, never the checkout's working folder,
and hands it the lock it already holds (LOCK_FD_ENV)."""

from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

VERSION_RE = re.compile(r"[1-9][0-9]{0,5}\Z")
FINGERPRINT_RE = re.compile(r"[0-9a-f]{64}\Z")
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
PLAIN = ("session_limit.sh", "memory_guard.py", "memcap.py", "kit_renew.py")   # installed 0644, every other kit file 0755
LOCK_FD_ENV = "AFCLAUDE_RENEW_LOCK_FD"   # the descriptor of renew.lock, taken by host_exec.py before it started this program
STAGE_PREFIX, LINK_PREFIX = ".renew.", ".current.renew."       # its own names: the installer's .stage.* is never touched
GUARD_WAIT = 90.0


class Refused(Exception):
    """Why it did not happen, in words for the owner."""


def step(name: str) -> None:
    """Called between the steps; the tests end the process here."""


def fingerprint(files: Mapping[str, bytes]) -> str:
    """One sha256 over all files of a kit: a line `name sha256` per file, sorted by name."""
    text = "".join(f"{name} {hashlib.sha256(files[name]).hexdigest()}\n" for name in sorted(files))
    return hashlib.sha256(text.encode()).hexdigest()


# --- the commit ---

def git(repo: str, *args: str) -> bytes:
    # no replace refs, and no fetch of a missing object: in a partial clone that would run a program the repo's config names
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.expanduser("~"), "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
    try:
        r = subprocess.run(["git", "-C", repo, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"git could not be run on the checkout {repo}: {e}")
    if r.returncode != 0:
        raise Refused(f"git {args[0]} failed in the checkout {repo}: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return r.stdout


def constants(source: bytes, path: str) -> Dict[str, ast.expr]:
    """The module-level NAME = value lines of a python file, parsed and never run."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as e:
        raise Refused(f"{path} of the commit can't be read: {e}")
    return {n.targets[0].id: n.value for n in tree.body
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)}


def literal(values: Dict[str, ast.expr], name: str, default: Any = None) -> Any:
    if name not in values:
        return default
    try:
        return ast.literal_eval(values[name])
    except ValueError:
        raise Refused(f"{name} of the commit's host_exec.py is no plain value")


def source_paths(source: bytes) -> Dict[str, str]:
    """host.py's KIT_FILES: {installed name: path in the checkout}; each path a string or os.path.join(strings)."""
    node = constants(source, "host.py").get("KIT_FILES")
    out: Dict[str, str] = {}
    try:
        if not isinstance(node, ast.Tuple):
            raise ValueError
        for pair in node.elts:
            if not isinstance(pair, ast.Tuple) or len(pair.elts) != 2:
                raise ValueError
            name, path = pair.elts
            if isinstance(path, ast.Call) and ast.dump(path.func) == ast.dump(ast.parse("os.path.join", mode="eval").body):
                rel = "/".join(str(ast.literal_eval(a)) for a in path.args)
            else:
                rel = str(ast.literal_eval(path))
            key = str(ast.literal_eval(name))
            if not NAME_RE.match(key) or rel.startswith("/") or ".." in rel.split("/"):
                raise ValueError
            out[key] = rel
    except ValueError:
        raise Refused("the KIT_FILES list of the commit's host.py can't be read")
    return out


class Kit:
    """The kit as the checked-out commit of `repo` holds it."""

    def __init__(self, repo: str) -> None:
        commit = git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()

        def blob(path: str) -> bytes:
            return git(repo, "cat-file", "blob", f"{commit}:{path}")

        self.commit = commit
        paths = source_paths(blob("host.py"))
        self.files = {name: blob(path) for name, path in paths.items()}
        if "host_exec.py" not in paths or "afclaude" not in paths:
            raise Refused("the commit's kit has no host_exec.py or afclaude: run the full installer")
        values = constants(self.files["host_exec.py"], "host_exec.py")
        if set(literal(values, "KIT_FILES", ())) != set(paths):
            raise Refused("host.py and host_exec.py of the commit list different kit files")
        self.version = literal(values, "HOST_KIT_VERSION")
        if not isinstance(self.version, str) or not VERSION_RE.match(self.version):
            raise Refused(f"the commit's kit version {self.version!r} is no number")
        # what a renewal can't change: host.json's format, and the key and its authorized_keys line
        self.formats = (literal(values, "CONFIG_FORMAT"), literal(values, "BRIDGE_KEY_FORMAT", 1))

    @classmethod
    def installed(cls, folder: str) -> "Kit":
        """The kit as a version folder holds it, without the checkout (--undo: the checkout has moved on)."""
        kit = cls.__new__(cls)
        path = os.path.join(folder, "host_exec.py")
        try:
            with open(path, "rb") as fh:
                values = constants(fh.read(), path)
            kit.files = {}
            for name in literal(values, "KIT_FILES", ()):
                with open(os.path.join(folder, str(name)), "rb") as fh:
                    kit.files[str(name)] = fh.read()
        except OSError as e:
            raise Refused(f"the kit in {folder} can't be read: {e}")
        kit.version = literal(values, "HOST_KIT_VERSION")
        if kit.version != os.path.basename(folder) or "afclaude" not in kit.files:
            raise Refused(f"{folder} holds no complete kit of its version")
        kit.commit, kit.formats = "", (literal(values, "CONFIG_FORMAT"), literal(values, "BRIDGE_KEY_FORMAT", 1))
        return kit


# --- the folders ---

class Install:
    def __init__(self, base: Optional[str] = None) -> None:
        if base is None:
            share = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
            if not os.path.isabs(share):
                raise Refused(f"the share directory '{share}' is not absolute")
            base = os.path.join(share, "afclaude")
        self.base = base
        self.kits = os.path.join(self.base, "host-kit")
        self.link = os.path.join(self.kits, "current")
        self.host_json = os.path.join(self.base, "host.json")
        self.lock = os.path.join(self.base, "renew.lock")
        self.state = os.path.join(self.base, "renew.state")

    def current(self) -> str:
        try:
            version = os.readlink(self.link)
        except OSError:
            version = ""
        if not VERSION_RE.match(version) or not os.path.isdir(os.path.join(self.kits, version)):
            raise Refused(f"{self.link} does not name an installed kit version: run the full installer")
        return version

    def conf(self) -> Dict[str, Any]:
        try:
            with open(self.host_json) as fh:
                conf = json.load(fh)
            if not isinstance(conf["repo"], str) or not os.path.isabs(conf["repo"]):
                raise ValueError("repo is no absolute path")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Refused(f"{self.host_json} can't be read ({type(e).__name__}: {e}): run the full installer")
        return dict(conf)

    def installer_line(self) -> str:
        return os.path.join(str(self.conf()["repo"]), "docker", "install_host_bridge.sh")

    def write_state(self, **values: str) -> None:
        values["at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd, tmp = tempfile.mkstemp(dir=self.base, prefix=".renew.state.")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(values, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.state)
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)

    def read_state(self) -> Dict[str, str]:
        try:
            with open(self.state) as fh:
                return dict(json.load(fh))
        except FileNotFoundError:
            return {}

    def take_lock(self) -> int:
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Refused("another renewal or way back of the host part is running")
        return fd

    def inherited_lock(self, value: str) -> int:
        """The lock the caller took and left open for this process; refused when `value` is not that file."""
        try:
            fd = int(value)
            if os.fstat(fd).st_ino != os.stat(self.lock).st_ino:
                raise ValueError("another file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.set_inheritable(fd, False)
        except (ValueError, OSError) as e:
            raise Refused(f"{LOCK_FD_ENV} is not the renewal's lock ({e})")
        return fd

    def sweep(self) -> None:
        """What a cut-off run left; only with the lock held."""
        for name in os.listdir(self.kits):
            path = os.path.join(self.kits, name)
            if name.startswith(LINK_PREFIX):
                os.unlink(path)
            elif name.startswith(STAGE_PREFIX):
                shutil.rmtree(path)
        for name in os.listdir(self.base):
            if name.startswith(".renew.state."):
                os.unlink(os.path.join(self.base, name))

    def switch(self, version: str) -> None:
        tmp = os.path.join(self.kits, f"{LINK_PREFIX}{os.getpid()}")
        os.symlink(version, tmp)
        step("before-rename")
        os.replace(tmp, self.link)
        sync(self.kits)

    # --- running a kit ---

    def selftest(self, kit_dir: str, kit: Kit) -> None:
        """As the installer's: host_exec.py exactly as sshd runs it, the wrapper, and the memory guard's own check."""
        def forced(command: str) -> "subprocess.CompletedProcess[str]":
            return run([os.path.join(kit_dir, "host_exec.py")], dict(os.environ, SSH_ORIGINAL_COMMAND=command))

        r = forced("kit-version")
        try:
            answer = json.loads(r.stdout) if r.returncode == 0 else {}
            good = answer["kit_version"] == kit.version \
                and answer["files"] == {n: hashlib.sha256(b).hexdigest() for n, b in kit.files.items()}
        except (ValueError, KeyError, TypeError):
            good = False
        if not good:
            raise Refused(f"self-test of kit {kit.version}: kit-version failed (exit {r.returncode}: {last_line(r.stderr or r.stdout)})")
        wrapper = os.path.join(kit_dir, "afclaude")
        if not os.access(wrapper, os.X_OK) or kit.files["afclaude"][:2] != b"#!":
            raise Refused(f"self-test of kit {kit.version}: the afclaude wrapper is not executable or no script")
        r = forced("cat /etc/passwd")
        if r.returncode != 126:
            raise Refused(f"self-test of kit {kit.version}: a command outside the list was not refused (exit {r.returncode})")
        if os.path.exists(os.path.join(kit_dir, "guard_start.py")):
            guard(kit_dir, "check")

    def check_config(self, kit_dir: str, version: str) -> None:
        r = run([sys.executable, "-I", "-B", os.path.join(kit_dir, "host_exec.py"), "--check-config", self.host_json])
        if r.returncode != 0:
            raise Refused(f"kit {version} needs a new host.json ({last_line(r.stderr)}): run {self.installer_line()}")

    def ensure_guard(self, version: str) -> None:
        """Replace the memory guard by the one of this version. With no Claude folder of AFClaude there is none to run."""
        default = os.path.realpath(os.path.join(os.path.expanduser("~"), ".claude"))
        folders = [d for d in dict(self.conf().get("config_dirs") or {}).values() if os.path.realpath(d) != default and os.path.isdir(d)]
        kit_dir = os.path.join(self.kits, version)
        if folders and os.path.exists(os.path.join(kit_dir, "guard_start.py")):
            guard(kit_dir, "ensure")


def run(argv: List[str], env: Optional[Dict[str, str]] = None) -> "subprocess.CompletedProcess[str]":
    try:
        return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=GUARD_WAIT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"{os.path.basename(argv[-1])}: {e}")


def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def guard(kit_dir: str, what: str) -> None:
    r = run([sys.executable, "-I", "-B", os.path.join(kit_dir, "guard_start.py"), what])
    if r.returncode != 0:
        raise Refused(f"memory guard ({what}) failed: {last_line(r.stderr) or f'exit code {r.returncode}'}")


def sync(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def same_files(folder: str, files: Mapping[str, bytes]) -> bool:
    for name, content in files.items():
        try:
            with open(os.path.join(folder, name), "rb") as fh:
                if fh.read() != content:
                    return False
        except FileNotFoundError:
            return False
    return True


def stage(install: Install, kit: Kit) -> str:
    folder = tempfile.mkdtemp(dir=install.kits, prefix=STAGE_PREFIX)
    try:
        os.chmod(folder, 0o700)
        for name, content in kit.files.items():
            with open(os.path.join(folder, name), "wb") as fh:
                os.fchmod(fh.fileno(), 0o644 if name in PLAIN else 0o755)
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            step("staging")
        sync(folder)
    except BaseException:
        shutil.rmtree(folder)
        raise
    return folder


def switch_checked(install: Install, old: str, kit: Kit) -> None:
    """Move the link to the kit's version folder, test it through the link and replace the guard; put back on failure."""
    new_dir = os.path.join(install.kits, kit.version)
    try:
        install.switch(kit.version)
        step("switched")
        install.selftest(install.link, kit)
        step("before-guard")
        install.ensure_guard(kit.version)
        step("guard-replaced")
    except BaseException as failure:
        if os.readlink(install.link) != kit.version:
            raise
        try:
            install.switch(old)
            if not os.path.exists(os.path.join(install.kits, old, "guard_start.py")) and os.path.exists(os.path.join(new_dir, "guard_start.py")):
                guard(new_dir, "stop")                 # a kit from before the guard would leave this one running
            install.ensure_guard(old)
        except BaseException as second:
            repair = f"ln -sfn {old} {install.link} && python3 {os.path.join(install.kits, old, 'guard_start.py')} ensure"
            raise Refused(f"{failure}; and going back to kit {old} failed too: {second}. Repair with: {repair}")
        raise Refused(f"{failure}; kit {old} is back")


def renew(install: Install, version: str, wanted: str) -> str:
    old = install.current()
    conf = install.conf()
    kit = Kit(conf["repo"])
    step("commit-read")
    if kit.version != version:
        raise Refused(f"the checkout {conf['repo']} holds kit {kit.version}, not {version}: pull and build first")
    if fingerprint(kit.files) != wanted:
        raise Refused(f"the fingerprint of kit {version} in the checkout {conf['repo']} differs from the one asked for: "
                      "was it pulled without a rebuild?")
    if int(version) <= int(old):
        raise Refused(f"kit {version} is not newer than the installed kit {old}")
    old_exec = os.path.join(install.kits, old, "host_exec.py")
    with open(old_exec, "rb") as fh:
        values = constants(fh.read(), old_exec)
    if (literal(values, "CONFIG_FORMAT"), literal(values, "BRIDGE_KEY_FORMAT", 1)) != kit.formats:
        raise Refused(f"kit {version} needs a new host.json or bridge key: run {install.installer_line()}")
    final = os.path.join(install.kits, version)
    if os.path.lexists(final):
        if not same_files(final, kit.files):
            raise Refused(f"{final} exists with other files than the commit's: a version folder is never changed")
        folder = final
    else:
        folder = stage(install, kit)
    try:
        step("staged")
        install.selftest(folder, kit)
        install.check_config(folder, version)
        step("tested")
        if folder != final:
            os.rename(folder, final)
            sync(install.kits)
    finally:
        if folder != final and os.path.isdir(folder):
            shutil.rmtree(folder)
    step("version-folder")
    switch_checked(install, old, kit)
    return f"host kit {version} installed (before: {old})"


def back(install: Install) -> str:
    old = install.current()
    conf = install.conf()
    kit = Kit(conf["repo"])
    if int(kit.version) >= int(old):
        raise Refused(f"the checkout {conf['repo']} holds kit {kit.version}, no older one than the installed {old}: check out the older "
                      "version first")
    folder = os.path.join(install.kits, kit.version)
    if not same_files(folder, kit.files):
        raise Refused(f"{folder} is missing or differs from the checkout {conf['repo']}: run {install.installer_line()}")
    install.check_config(folder, kit.version)
    step("tested")
    switch_checked(install, old, kit)
    return f"host kit {kit.version} is the current one again (before: {old})"


def undo(install: Install, last: Mapping[str, str]) -> str:
    """Back to the version the last --renew or --back started from (`last`: the state it left)."""
    old = install.current()
    before = last.get("from", "")
    if last.get("action") not in ("renew", "back") or not VERSION_RE.match(before) or before == old \
            or (last.get("action") == "renew" and last.get("version") != old):
        raise Refused(f"the last run left nothing to undo: kit {old} stays")
    folder = os.path.join(install.kits, before)
    switch_checked(install, old, Kit.installed(folder))
    new_dir = os.path.join(install.kits, old)
    if not os.path.exists(os.path.join(folder, "guard_start.py")) and os.path.exists(os.path.join(new_dir, "guard_start.py")):
        guard(new_dir, "stop")                          # a kit from before the guard would leave this one running
    return f"host kit {before} is the current one again (before: {old})"


def status(install: Install) -> Dict[str, str]:
    """The state file, with a `running` that nobody holds the lock of told as what it is: cut off."""
    state = install.read_state()
    if state.get("state") != "running":
        return state
    try:
        fd = install.take_lock()
    except Refused:
        return state
    os.close(fd)
    state = install.read_state()            # it may have ended between the first read and the lock
    if state.get("state") != "running":
        return state
    now = install.current()
    return dict(state, state="failed", reason=f"stopped halfway, version {now} is still running")


def main(argv: List[str]) -> int:
    if not (len(argv) == 3 and argv[0] == "--renew" and VERSION_RE.match(argv[1]) and FINGERPRINT_RE.match(argv[2])) \
            and argv not in (["--back"], ["--undo"]):
        print("install_host_bridge: --renew VERSION FINGERPRINT (64 hex characters), --back or --undo, each alone", file=sys.stderr)
        return 2

    def ended(signum: int, _frame: object) -> None:
        raise Refused(f"ended by signal {signum}")

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, ended)
    action = argv[0][2:]
    handed = os.environ.pop(LOCK_FD_ENV, None)      # no program started from here sees it
    try:
        install = Install()
        install.current()                       # nothing is made where no kit is installed
        lock = install.take_lock() if handed is None else install.inherited_lock(handed)
        try:
            cut = install.read_state()
            if handed is None and cut.get("state") == "running":     # (handed: the caller has just written it)
                print(f"install_host_bridge: the run of {cut.get('at')} was cut off; version {install.current()} is the current one",
                      file=sys.stderr)
            install.sweep()
            about = {"action": action, "from": install.current()}
            if action == "renew":
                about["version"] = argv[1]
            install.write_state(state="running", **about)
            step("locked")
            try:
                if action == "renew":
                    done = renew(install, argv[1], argv[2])
                else:
                    done = back(install) if action == "back" else undo(install, cut)
            except BaseException as e:
                reason = str(e) if isinstance(e, Refused) else f"{type(e).__name__}: {e}"
                install.write_state(state="failed", reason=reason, **about)
                raise Refused(reason)
            install.write_state(state="done", **dict(about, version=install.current()))
        finally:
            os.close(lock)
    except (Refused, OSError, ValueError) as e:
        print(f"install_host_bridge: --{action} failed: {e}", file=sys.stderr)
        return 1
    print(done)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
