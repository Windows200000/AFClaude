#!/usr/bin/env python3
"""The stage of the phase 5e rehearsal R1 (docs/phase5e_plan.md §5 E5), used by test_cutover_5e.Rehearsal: the real cut-over code and the
real host kit on a copy of the live install, with the live system out of reach. Never imported by the app.

Three layers, one script (`rehearsal_testkit.py inner|box|ssh ...`):

  outer (the test)   makes a private run folder in the scratch folder, reads the live state before and after (live_state), starts `inner` in
                     its own user, mount, pid and NETWORK namespace (no model call, no push, no login refresh can leave it), and deletes the
                     run folder, pass or fail.
  inner (the "host") everything live is read only or hidden: the workspace is mounted read-only, the home folder is an overlay (writes land in
                     the run folder), the login file reads empty, ~/.ssh is empty, the docker socket is /dev/null, /tmp is its own (so is
                     tmux). A copy of the database, the WAL archive and the key is mounted over the live data folder, a clone of this
                     branch's commit over the live checkout: the old paths are real, the files are not. Then the steps of
                     tools/cutover_5e.py run with its own command builders.
  box (a container)  each one-off container the driver starts is run in its own mount namespace built from `docker compose config` (the real
                     mounts and env of that side): the container sees its data folder, the run folder and the image's code, no host path.
                     `ssh` in it reaches the inner "host" and runs the kit's host_exec.py in its test mode (`--run`) with a throwaway
                     host.json.

What it does not cover (E6's part): the real target folders, the installed kit behind sshd, services, the login, pip installs, and the
move's refusal within 30 minutes of a session-window start (the copy's move runs with `--force`, so R1 runs at any time of day)."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = "/srv/r1"                          # inside the inner namespace only (a tmpfs over /srv)
RUN = STAGE + "/run"                       # the run folder, writable, whatever the workspace mount says
NEW_ROOT = STAGE + "/AFClaude-work"
NEW_DATA = STAGE + "/AFClaude-data"
KIT = RUN + "/kit/afclaude/host-kit/current"
VENV = "/venv"                             # inside a box; on the inner "host" it is RUN/venv
PYTHON = RUN + "/venv/bin/python3"
MISSING_SESSION = "00000000-0000-4000-8000-000000000000"      # the lookup's negative control
FREE_FLOOR = 10 * 1024 ** 3                # the run's peak (~8 GB) plus room for the others on the volume
STEP_TIMEOUT = 3600
PLAN = "team"                              # any plan: the answers must name one (D-229)
SHARED_DAYS = 14                           # the throwaway host.json's end date of `shared`, as the install writes it (D-416)


class RehearsalError(RuntimeError):
    pass


def sha(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def write_private(path: str, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)


def dir_bytes(path: str) -> int:
    return sum(os.lstat(os.path.join(d, f)).st_size for d, _n, fs in os.walk(path) for f in fs)


# ------------------------------------------------------------------ the live system, read only (outer)

# the live system changes these itself (a token refresh, a merge, a session started in a new folder): reported, no failure. A rehearsal's own
# folder among the Claude projects is claude_json_stage, which is not on this list
LIVE_ON_ITS_OWN = ("login_file", "checkout", "containers", "claude_json_projects")
CLAUDE_JSON_KEYS = ("mcpServers", "oauthAccount", "hasCompletedOnboarding", "theme")


def live_state(checkout: str) -> dict[str, Any]:
    """What a rehearsal must not change on the live install, as hashes and flags (never contents): the pause and fence state, the owner's
    Claude settings and login file, the bridge's authorized_keys and kit, cron, the containers' start times, the two D-396 folders."""
    import store
    home = os.path.expanduser("~")
    db = os.path.join(checkout, "data", "afclaude.db")
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        auto = dict(c.execute("SELECT key, value FROM settings WHERE key LIKE 'automation%' OR key IN ('working_root', 'claude_config_mode')"))
        meta = dict(c.execute("SELECT key, value FROM meta WHERE key IN ('install_id', 'install_epoch', 'moved_at', 'restored_at', 'schema_version')"))
    finally:
        c.close()
    with open(os.path.join(home, ".claude.json"), encoding="utf-8") as fh:
        cj = json.load(fh)
    share = os.path.join(home, ".local", "share", "afclaude")
    kit = sorted(p for p in glob.glob(os.path.join(share, "host-kit", "*", "*")) if os.path.isfile(p))
    root = os.path.dirname(json.loads(auto["working_root"]))
    out: dict[str, Any] = {
        "automation": auto, "install": meta, "fence": store.fence_read(db),
        "claude_settings": {n: sha(os.path.join(home, ".claude", n)) for n in ("settings.json", "settings.local.json", "CLAUDE.md")},
        "claude_json": {k: hashlib.sha256(json.dumps(cj.get(k), sort_keys=True).encode()).hexdigest() for k in CLAUDE_JSON_KEYS},
        "claude_json_projects": hashlib.sha256(json.dumps(sorted(cj.get("projects") or {})).encode()).hexdigest(),
        "claude_json_stage": sorted(p for p in cj.get("projects") or {} if p == STAGE or p.startswith(STAGE + "/")),
        "login_file": sha(os.path.join(home, ".claude", ".credentials.json")),
        "ssh": {n: sha(os.path.join(home, ".ssh", n)) for n in ("authorized_keys", "known_hosts", "config")},
        "host_json": sha(os.path.join(share, "host.json")), "kit": {os.path.relpath(p, share): sha(p) for p in kit},
        "targets": {n: os.path.lexists(os.path.join(root, n)) for n in ("AFClaude-data", "AFClaude-work")}}
    for name, argv in (("crontab", ["crontab", "-l"]), ("containers", ["docker", "ps", "--no-trunc", "--format", "{{.Names}} {{.ID}}"]),
                       ("checkout", ["git", "-C", checkout, "rev-parse", "HEAD"])):
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        out[name] = [r.returncode, sorted(r.stdout.splitlines()) if name != "crontab" else hashlib.sha256(r.stdout.encode()).hexdigest()]
    return out


# ------------------------------------------------------------------ mounts

def mount(*args: str) -> None:
    r = subprocess.run(["mount", *args], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RehearsalError(f"mount {' '.join(args)}: {r.stderr.strip()}")


def bind(src: str, dst: str, ro: bool = False, recursive: bool = False) -> None:
    mount("--rbind" if recursive else "--bind", src, dst)
    if ro:
        mount("-o", "remount,bind,ro", dst)


def build_host(run: str, workspace: str) -> None:
    """The inner "host" (this process's private mount namespace). `run`: the run folder's real path."""
    home = os.path.expanduser("~")
    for d in ("home-up", "home-work", "new-data", "new-work", "rundir", "empty", "boxes"):
        os.makedirs(os.path.join(run, d), mode=0o700)
    mount("-t", "tmpfs", "tmpfs", "/srv")
    for d in (RUN, NEW_DATA, NEW_ROOT):
        os.makedirs(d)
    bind(run, RUN)
    bind(os.path.join(run, "new-data"), NEW_DATA)
    bind(os.path.join(run, "new-work"), NEW_ROOT)
    login = os.path.join(home, ".claude", ".credentials.json")
    mount("-t", "overlay", "overlay", "-o", f"lowerdir={home},upperdir={RUN}/home-up,workdir={RUN}/home-work,userxattr", home)
    if os.path.exists(login):
        bind("/dev/null", login)
    if os.path.isdir(os.path.join(home, ".ssh")):
        bind(RUN + "/empty", os.path.join(home, ".ssh"), ro=True)
    mount("-t", "tmpfs", "tmpfs", "/tmp")
    if os.path.exists("/run/docker.sock"):
        bind("/dev/null", "/run/docker.sock")
    top = workspace
    while not os.path.ismount(top):
        top = os.path.dirname(top)
    for d in dict.fromkeys((top, "/")):                    # the run folder is bound at RUN, writable
        mount("-o", "remount,bind,ro", d)


# ------------------------------------------------------------------ box: one "container"

def box(spec: Mapping[str, Any]) -> None:
    """This process (in a mount namespace of its own) becomes the container of `spec`: {root, binds: [[src, dst, ro]], env, argv}."""
    root = str(spec["root"])
    mount("-t", "tmpfs", "tmpfs", root)
    for top in os.listdir("/"):
        src, dst = "/" + top, os.path.join(root, top)
        if os.path.islink(src):
            os.symlink(os.readlink(src), dst)
        elif top in ("usr", "etc", "proc", "dev", "sys"):
            os.mkdir(dst)
            bind(src, dst, recursive=True)
    mount("-t", "tmpfs", "tmpfs", root + "/usr/local")
    for d in ("/tmp", "/app", "/usr/local/bin"):
        os.makedirs(root + d, exist_ok=True)
    mount("-t", "tmpfs", "-o", "mode=1777", "tmpfs", root + "/tmp")
    for src, dst, ro in spec["binds"]:
        target = root + dst
        if os.path.isdir(src):
            os.makedirs(target, exist_ok=True)
        elif not os.path.exists(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w"):
                pass
        bind(src, target, ro=ro)
    os.chroot(root)
    os.chdir("/app")
    os.execvpe(spec["argv"][0], list(spec["argv"]), dict(spec["env"]))


def ssh(argv: Sequence[str]) -> None:
    """`ssh ... user@host -- <command>` of host.ssh_argv, from a box: the kit's host_exec.py on the inner host, in its test mode."""
    command = argv[argv.index("--") + 1]
    host, home = os.environ["R1_HOST_PID"], os.environ["R1_HOST_HOME"]
    env = {"HOME": home, "USER": os.path.basename(home), "PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "DISABLE_AUTOUPDATER": "1"}
    os.execv("/usr/bin/nsenter", ["nsenter", "-t", host, "-m", "-r", "--wd=" + home, "--", "/usr/bin/env", "-i",
                                  *(f"{k}={v}" for k, v in env.items()), "/usr/bin/python3", KIT + "/host_exec.py", "--run", command])


NOTIFY_STUB = '''"""The rehearsal's notify: the real module, but push() records instead of sending."""
import os
with open("/app/notify_real.py", encoding="utf-8") as _fh:
    exec(compile(_fh.read(), "/app/notify.py", "exec"))


def push(text, *a, **kw):
    with open("/rehearsal/pushes", "a", encoding="utf-8") as fh:
        fh.write(str(text).replace("\\n", " ") + "\\n")
    return phone_push.SENT
'''


class Stage:
    """The inner side: containers for the driver's docker calls, the driver object, the steps, the measurements `m` (counts, sizes, times)."""

    def __init__(self, checkout: str, commit: str, litestream: str):
        self.checkout, self.commit, self.litestream = checkout, commit, litestream
        self.home = os.path.expanduser("~")
        self.m: dict[str, Any] = {"commit": commit}
        self.boxes = 0
        self.secret = RUN + "/private.json"        # facts about sessions: never in the report

    def timed(self, what: str, fn: Callable[[], Any]) -> Any:
        t0 = time.monotonic()
        try:
            return fn()
        finally:
            self.m[what + "_s"] = round(time.monotonic() - t0, 1)
            print(f"r1: {what} {self.m[what + '_s']} s", file=sys.stderr, flush=True)

    # --- the files -------------------------------------------------------------------------------------------

    def copy_live(self) -> None:
        """The live install, read through the read-only mount: the database (sqlite's online backup), the WAL archive, the key; the local-only
        files of the checkout; the bridge key's place holds a dummy."""
        import backup
        live, old = os.path.join(self.checkout, "data"), RUN + "/old/data"
        os.makedirs(old + "/bridge", mode=0o700, exist_ok=True)
        backup.snapshot(os.path.join(live, "afclaude.db"), old + "/afclaude.db")
        backup._copy_archive(os.path.join(live, "wal-archive"), old + "/wal-archive")
        shutil.copy2(os.path.join(live, "master.key"), old + "/master.key")
        with open(old + "/bridge/host_bridge_ed25519", "w") as fh:
            fh.write("not a key: the rehearsal's ssh asks for none\n")
        os.chmod(fh.name, 0o600)
        shutil.copytree(old + "/bridge", NEW_DATA + "/bridge")
        for rel in ("BACKLOG.md", "backlog", "docker/.env", "quickview/.env"):
            src = os.path.join(self.checkout, rel)
            if os.path.isdir(src):
                shutil.copytree(src, f"{RUN}/old/{rel}", dirs_exist_ok=True)
            elif os.path.isfile(src):
                shutil.copy2(src, f"{RUN}/old/{rel}")
        self.m["db_bytes"] = os.path.getsize(old + "/afclaude.db")
        self.m["wal_archive_bytes"] = dir_bytes(old + "/wal-archive")

    def image(self) -> None:
        """/app as docker/Dockerfile makes it, from the commit's tree (RUN/app, cloned by the outer side)."""
        app = RUN + "/app"
        for f in ("PROGRESS.md", "ALERTS.md", "BACKLOG.md", "GOALS.md", "EXCEPTIONS.md", "README.md", "backlog"):
            if os.path.isdir(f"{app}/{f}"):
                shutil.rmtree(f"{app}/{f}")
            elif os.path.lexists(f"{app}/{f}"):
                os.unlink(f"{app}/{f}")
            os.symlink(f"/host/repo/{f}", f"{app}/{f}")
        shutil.rmtree(app + "/.git")
        os.makedirs(app + "/data", exist_ok=True)
        with open(app + "/CODE_VERSION", "w") as fh:
            fh.write(self.commit + "\n")
        os.rename(app + "/notify.py", app + "/notify_real.py")
        with open(app + "/notify.py", "w") as fh:
            fh.write(NOTIFY_STUB)
        bin_ = RUN + "/bin"
        os.makedirs(bin_)
        for name, line in (("python3", f'exec {VENV}/bin/python3 "$@"'), ("ssh", 'exec ' + VENV + '/bin/python3 /rehearsal/testkit.py ssh "$@"')):
            with open(f"{bin_}/{name}", "w") as fh:
                fh.write(f"#!/bin/sh\n{line}\n")
            os.chmod(f"{bin_}/{name}", 0o755)
        shutil.copy2(self.litestream, bin_ + "/litestream")
        os.makedirs(RUN + "/rehearsal")
        shutil.copy2(os.path.abspath(__file__), RUN + "/rehearsal/testkit.py")

    def kit(self) -> None:
        """The kit's files as the install lays them out, and the host.json the owner's one install line would write (§3.3, D-406)."""
        import host
        import workroot
        d = f"{RUN}/kit/afclaude/host-kit/{host.HOST_KIT_VERSION}"
        os.makedirs(d, mode=0o700)
        for name, rel in host.KIT_FILES:
            shutil.copy2(os.path.join(HERE, rel), os.path.join(d, name))
            os.chmod(os.path.join(d, name), 0o755)
        os.symlink(host.HOST_KIT_VERSION, KIT)
        conf = {"format": 2, "roots": [self.workspace(), NEW_ROOT], "repo": self.checkout, "repos": [self.new_checkout()],
                "claude": f"{self.home}/.local/bin/claude", "data": os.path.join(self.checkout, "data"), "data_dirs": [NEW_DATA],
                "config_dirs": {"afc": workroot.afclaude_config_dir(NEW_ROOT)}, "claude_config_mode": "shared",
                "claude_config_shared_until": (datetime.now(timezone.utc) + timedelta(days=SHARED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        path = RUN + "/kit/afclaude/host.json"
        with open(path, "w") as fh:
            json.dump(conf, fh, indent=2)
        os.chmod(path, 0o600)

    def workspace(self) -> str:
        return os.path.dirname(os.path.dirname(self.checkout))

    def new_checkout(self) -> str:
        return os.path.join(NEW_ROOT, os.path.basename(self.checkout))

    # --- docker -------------------------------------------------------------------------------------------------

    def service(self, compose: Sequence[str], env: Mapping[str, str]) -> dict[str, Any]:
        r = subprocess.run([*compose, "config", "--format", "json"], capture_output=True, text=True, env=dict(env), timeout=120)
        if r.returncode != 0:
            raise RehearsalError(f"docker compose config: {r.stderr.strip()[:400]}")
        svc: dict[str, Any] = json.loads(r.stdout)["services"]["afclaude-runner"]
        return svc

    def container(self, compose: Sequence[str], env: Mapping[str, str], mounts: Sequence[str], argv: Sequence[str]) -> list[str]:
        """The command that runs `argv` in a box with that side's real mounts and env."""
        svc = self.service(compose, env)
        self.boxes += 1
        root = f"{RUN}/boxes/{self.boxes}"
        os.makedirs(root, mode=0o700)
        binds: list[list[Any]] = [[RUN + "/app", "/app", True], [RUN + "/bin", "/usr/local/bin", True], [RUN + "/venv", VENV, True],
                                  [RUN + "/rehearsal", "/rehearsal", False]]
        for v in svc["volumes"]:
            if v["type"] != "bind":
                raise RehearsalError(f"a {v['type']} mount is not covered: {v}")
            binds.append([v["source"], v["target"], bool(v.get("read_only"))])
        for m in mounts:
            src, dst, mode = m.rsplit(":", 2)
            binds.append([src, dst, mode == "ro"])
        cenv = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "AFCLAUDE_IN_CONTAINER": "1",
                "KEEPALIVE_STATE_DIR": "/app/data/keepalive", "AFCLAUDE_BRIDGE_KNOWN_HOSTS": "/tmp/afclaude_known_hosts",
                **{k: str(v) for k, v in svc["environment"].items() if v is not None},
                "R1_HOST_PID": str(os.getpid()), "R1_HOST_HOME": self.home}
        spec = {"root": root, "binds": binds, "env": cenv, "argv": list(argv)}
        path = f"{RUN}/boxes/{self.boxes}.json"
        with open(path, "w") as fh:
            json.dump(spec, fh)
        return ["unshare", "-m", PYTHON, os.path.abspath(__file__), "box", path]

    def run(self, argv: list[str], **kw: Any) -> "subprocess.CompletedProcess[str]":
        """The driver's injected runner: its one-off containers become boxes, git runs as it is, the two venv steps are left out (no
        network here; E6 has them), anything else of docker is refused."""
        if argv[:2] == ["docker", "compose"] and "run" in argv:
            i = argv.index("run")
            tail = argv[i + 1:]
            j = tail.index("afclaude-runner")
            mounts = [tail[n + 1] for n in range(j) if tail[n] == "-v"]
            entry = tail[tail.index("--entrypoint") + 1]
            env = dict(kw.pop("env", None) or os.environ)
            inside = [entry, *tail[j + 1:]]
            if "--move" in inside and "--dry-run" not in inside:          # no runner on the copy whose start a move could cut (D-257)
                inside.append("--force")
                self.m.setdefault("skipped", []).append("window guard")
            return subprocess.run(self.container(argv[:i], env, mounts, inside), stdin=subprocess.DEVNULL, **kw)
        if argv[0] == "docker":
            raise RehearsalError(f"not in a rehearsal: {' '.join(argv)}")
        if "venv" in argv or os.path.basename(argv[-1]) == "sync_venv.py":
            self.m.setdefault("skipped", []).append("venv" if "venv" in argv else "venv packages")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.run(argv, **kw)

    def call(self, cut: Any, new: bool, argv: Sequence[str], mode: str = "ro") -> "subprocess.CompletedProcess[str]":
        """One one-off container of a side, built by the driver."""
        cmd, env = cut.oneoff(new, argv, [cut.run_mount(mode)])
        return self.run(cmd, env=dict(os.environ, **env), capture_output=True, text=True, timeout=STEP_TIMEOUT)

    # --- the steps ----------------------------------------------------------------------------------------------

    def history(self, cut: Any) -> None:
        """Litestream on the copy as the runner runs it, until it holds the copy's newest write; then it ends, as `old_down` does."""
        import wal_archive
        argv, env = cut.oneoff(False, ["wal_archive.py", "wal-run"])
        i = argv.index("run")
        child = subprocess.Popen(self.container(argv[:i], dict(os.environ, **env), [], ["python3", "wal_archive.py", "wal-run"]),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        archive, began = os.path.join(cut.old_data(), "wal-archive"), time.time()
        try:
            r = self.call(cut, False, ["tasks.py", "add", "rehearsal task", "--project", cut.projects()[0]["name"]])
            if r.returncode != 0:
                raise RehearsalError(f"a write on the copy failed: {r.stderr.strip()[:300]}")
            end = time.monotonic() + 300
            while not any(f["created"].timestamp() > began for f in wal_archive.ltx_files(archive)):
                if child.poll() is not None or time.monotonic() > end:
                    raise RehearsalError(f"Litestream did not take the copy's write into the archive (rc {child.poll()})")
                time.sleep(1)
        finally:
            child.terminate()                      # our own child
            child.wait(60)

    def selection(self, cut: Any) -> dict[str, Any]:
        """`create --move --dry-run`: the Claude selection, its digest and list (the list stays private)."""
        r = self.call(cut, False, ["backup.py", "create", "--move", "--dry-run", "--out", "/cutover/move", "--with-claude", "--no-credentials",
                                   "--undo-history", "take"], "rw")
        if r.returncode != 0:
            raise RehearsalError(f"the dry run failed: {r.stderr.strip()[-600:]}")
        out: dict[str, Any] = json.loads(r.stdout)
        return out

    def resume_probe(self, sid: str, cwd: str, transcript: Optional[str]) -> str:
        """`claude -p hi --resume SID` in an empty throwaway config folder without a login: -> what it printed. Hooks off (the new
        checkout's own would run)."""
        conf = RUN + f"/probe-{sid[:8]}"
        os.makedirs(conf, mode=0o700)
        if transcript:
            d = os.path.join(conf, "projects", os.path.basename(os.path.dirname(transcript)))
            os.makedirs(d)
            shutil.copy2(transcript, d)
        env = {"HOME": self.home, "PATH": f"{self.home}/.local/bin:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": conf, "DISABLE_AUTOUPDATER": "1"}
        r = subprocess.run(["claude", "-p", "hi", "--settings", '{"disableAllHooks": true}', "--strict-mcp-config", "--resume", sid], env=env,
                           cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        shutil.rmtree(conf)
        return ((r.stdout or "") + (r.stderr or "")).strip()      # whole: the answer lies before or after the trust warnings of the empty folder


ITEM8 = ("import json, store, actions, validate_restore as v\n"
         "c = store.connect()\n"
         "print(json.dumps(v.item_resume_lookup(v.Run(c, v.BridgeVerifyKit(), v.Probes(), actions.restore_record(c))).to_json()))\n")


def steps(st: Stage) -> None:
    """R1's steps in order, each the driver's own phase where it has one; the first problem raises."""
    sys.path.insert(0, os.path.join(HERE, "tools"))
    import cutover_5e as c5e
    import store
    lines: list[str] = []
    cut = c5e.Cutover(st.run, apply=True, new_root=NEW_ROOT, new_data=NEW_DATA, rundir=RUN + "/rundir", out=lines.append,
                      alert=lambda *_a: None, push=lambda _t: "push sent to the phone", old_checkout=st.checkout, task_manager="")
    try:
        cut.derive()
        head = subprocess.run(["git", "-C", st.checkout, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        cut.facts["projects"] = [dict(p, branch="r1", sha=head, remote=p["old_path"]) for p in cut.facts["projects"]]
        if [p["old_path"] for p in cut.facts["projects"]] != [st.checkout]:
            raise RehearsalError("R1 clones AFClaude's own project only: another project has a folder now, add its clone here")
        cut.facts["version"] = st.commit
        os.makedirs(cut.run_path(c5e.MOVE_DIR), mode=0o700)
        cut.begin_state(False)
        st.m["projects"], st.m["task_managers"] = len(cut.projects()), len(cut.facts["task_managers"])
        if not cut.facts["task_managers"]:
            raise RehearsalError("the copy names no task-manager session: there is nothing to look up")
        st.timed("litestream", lambda: st.history(cut))
        st.timed("pause", cut.do_pause)
        look = st.timed("selection", lambda: st.selection(cut))
        with open(st.secret, "w", encoding="utf-8") as fh:
            json.dump(look, fh, indent=1)
        # confirmed as the owner does it, days before the move: the summary's file, so sessions of the confirmed kinds may have started since (§3.2)
        summary, confirmed = look["claude"]["summary"], cut.run_path("selection.json")
        write_private(confirmed, json.dumps(summary))
        cut.state["answers"] = {"credentials": "none", "selection_digest": summary["digest"], "selection_file": confirmed, "claude_plan": PLAN}
        why = cut.selection_problem(confirmed, summary["digest"], "none")
        if why:
            raise RehearsalError(f"the driver refuses the summary of the dry run: {why}")
        st.m["selection"] = {"sessions": len(summary["sessions"]), "carried": sum(s["included"] for s in summary["sessions"]),
                             "foreign": sum(len(v) for v in summary["foreign"].values()), "project_dirs": len(summary["project_dirs"]),
                             "memory_dirs": len(summary["memory_dirs"]), "extras": len(summary["extras"]),
                             "bytes": look["claude"]["claude_bytes"]}
        st.timed("move_file", cut.do_move_file)
        st.m["bundle_bytes"] = os.path.getsize(cut.state["bundle"])
        fence = store.fence_read(os.path.join(cut.old_data(), "afclaude.db"))
        if fence is None or store.fence_kind(fence) != "move":
            raise RehearsalError(f"the copy is not fenced after the move: {fence}")
        refused = st.call(cut, False, ["tasks.py", "add", "refused", "--project", cut.projects()[0]["name"]])
        if refused.returncode == 0:
            raise RehearsalError("the fenced copy still took a write")
        st.timed("verify", cut.do_verify)
        st.timed("checkout", cut.do_checkout)
        st.timed("setup", cut.do_setup)
        st.m["new_data_bytes"], st.m["new_root_bytes"] = dir_bytes(NEW_DATA), dir_bytes(NEW_ROOT)
        st.m["new_config_bytes"] = dir_bytes(cut.config_dir())
        left = [os.path.join(d, f) for top in (NEW_DATA, NEW_ROOT) for d, _n, fs in os.walk(top) for f in fs if f == ".credentials.json"]
        if left:
            raise RehearsalError(f"{len(left)} login file(s) in the new folders")
        st.timed("validate_a", cut.do_validate_a)
        st.m["validation_a"] = [f"{i['item']} {i['name']}: {'ok' if i['ok'] else 'FAILED'}" for i in cut.state["validation"]["a"]]
        st.timed("resume_lookup", lambda: lookup(st, cut))
    finally:
        with open(RUN + "/driver.log", "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        if os.path.exists(RUN + "/rehearsal/pushes"):
            with open(RUN + "/rehearsal/pushes", encoding="utf-8") as fh:
                st.m["pushes_recorded"] = len(fh.readlines())


def lookup(st: Stage, cut: Any) -> None:
    """Per task-manager: item 8's runner lookup, then the real `claude --resume` up to "Not logged in"; a made-up id must not get there."""
    r = st.call(cut, True, ["-c", ITEM8])
    if r.returncode != 0:
        raise RehearsalError(f"the runner's lookup failed: {r.stderr.strip()[-600:]}")
    item = json.loads(r.stdout.strip().splitlines()[-1])
    if not item["ok"]:
        raise RehearsalError(f"the runner does not find a task-manager's session: {item['detail']}")
    for sid in cut.new_task_managers():
        found = glob.glob(os.path.join(cut.config_dir(), "projects", "*", sid + ".jsonl"))
        if len(found) != 1:
            raise RehearsalError(f"{len(found)} transcripts of a task-manager in the new config folder")
        got = st.resume_probe(sid, cut.new_checkout(), found[0])
        if "Not logged in" not in got:
            raise RehearsalError(f"--resume of a task-manager did not reach the login: {got[:900]}")
    got = st.resume_probe(MISSING_SESSION, cut.new_checkout(), None)
    if "No conversation found" not in got:
        raise RehearsalError(f"--resume of a made-up id answered: {got[:900]}")


def save(m: Mapping[str, Any]) -> None:
    with open(RUN + "/report.json", "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=1, sort_keys=True)


def inner(run: str, checkout: str, litestream: str) -> int:
    """In the namespace, from the worktree: builds the "host" and the copies, then runs the steps from the old checkout's path, as the owner
    would start the driver there. -> 0 passed."""
    commit = subprocess.run(["git", "-C", run + "/app", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    build_host(run, os.path.dirname(os.path.dirname(checkout)))
    bind(os.path.join(checkout, ".venv"), RUN + "/venv", ro=True)
    st = Stage(checkout, commit, litestream)
    try:
        st.timed("copy_live", st.copy_live)
        st.image()
        st.kit()
    except Exception as e:  # noqa: BLE001 - the reason goes to the test, which fails with it
        save({**st.m, "passed": False, "error": f"preparing the copies: {type(e).__name__}: {e}"})
        raise
    save(st.m)
    bind(RUN + "/old", checkout)                          # from here on the live checkout and data folder are the copies
    os.chdir(checkout)
    return subprocess.run([PYTHON, os.path.join(checkout, os.path.basename(__file__)), "steps", checkout, commit, litestream]).returncode


def run_steps(checkout: str, commit: str, litestream: str) -> int:
    """The measurements go to <run>/report.json, a failure's reason with them."""
    st = Stage(checkout, commit, litestream)
    with open(RUN + "/report.json", encoding="utf-8") as fh:
        st.m.update(json.load(fh))
    try:
        st.timed("steps", lambda: steps(st))
        st.m["passed"] = True
    except Exception as e:  # noqa: BLE001 - the reason goes to the test, which fails with it
        import traceback
        traceback.print_exc()
        st.m.update(passed=False, error=f"{type(e).__name__}: {e}")
    save(st.m)
    return 0 if st.m["passed"] else 1


def main(argv: Sequence[str]) -> int:
    if argv[0] == "box":
        with open(argv[1], encoding="utf-8") as fh:
            spec = json.load(fh)
        box(spec)
    elif argv[0] == "ssh":
        ssh(argv[1:])
    elif argv[0] == "inner":
        return inner(*argv[1:4])
    elif argv[0] == "live":                               # a process of its own: testenv keeps a test process off the live database
        print(json.dumps(live_state(argv[1])))
        return 0
    elif argv[0] == "steps":
        return run_steps(*argv[1:4])
    raise SystemExit(f"unknown command {argv[0]}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
