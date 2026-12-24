#!/usr/bin/env python3
"""The steps of `afclaude setup` after the data folder (phase 5d X3, docs/phase5d_plan.md §3.3; D-187, D-180, D-398,
D-229, D-195, D-173, D-165, D-296, D-338, D-031, D-148, D-235). The same steps back the dashboard wizard (6a): each is a
callable `step(env) -> detail` that does its work through the actions and the host kit, and `run()` records it in
meta.setup_state (action install.setup_step) when it worked, so an interrupted setup resumes at the first step not done.

The order (setupstate.STEPS): data_dir and install_mode are the host-side part (setup_cli.py, 5c B7) and are recorded
here when the database is there; then

  host_checks   5b K6's checks of the bridge, the kit, tmux and Claude Code; a failure stops here with its fix
  working_root  the working folder: no default, no prefilled path, an empty answer is refused; a restore shows the
                backup's old folder for reference only (D-187)
  config_mode   separate (AFClaude's own Claude folder, the choice) or shared (the owner's default folder, the fallback)
  claude_plan   D-229: the plan, with its default numbers (plans.py)
  provision     the owner's install line for host.json (D-338: only the installer writes it; this prints it and waits,
                then checks), the root exists on the host, AFClaude's Claude folder written through the kit (X2)
  login         the owner signs in AFClaude's folder (the printed line; `claude auth status` is what is waited on)
  trust         the folder's files, trust flags and permissions checked again after the login and shown; the owner accepts
  machine       this host as a machine user (5a; run by the owner in a plain shell on the host) and its grant
  time_zone     the schedule's time zone (D-031: Berlin until the owner says another)
  finish        automation paused, the install is ready: the owner resumes after looking (D-173)

Nothing is skipped: a step runs only when every step before it is recorded as done (the action refuses too), and a
failing step raises StepError with what to fix; the state stays, the next run resumes there.
"""
from __future__ import annotations

import os
import shlex
import socket
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

import actions
import claudehome
import export
import host
import hostcheck
import identity
import plans
import setupstate
import store
import workroot

MAX_TRIES = 3                      # an invalid answer is asked again this many times, then the step stops
HOST_CHECKS = ("bridge", "kit", "tmux", "claude", "claude_version", "disk", "clock")   # the owner's default dir's login is not one: the new dir's comes later
LOGIN_TIMEOUT = claudehome.LOGIN_TIMEOUT
LOGIN_POLL = claudehome.LOGIN_POLL
Checks = Callable[[sqlite3.Connection, list[str]], list[hostcheck.Outcome]]
# the questions the steps ask: named, because the answers mode (setup_answers.py, X3b) answers exactly these from its file
PROMPT_WORKING_ROOT = "Working folder on this host (an absolute path; there is no default): "
PROMPT_CONFIG_MODE = "Config mode [separate/shared, Enter = separate]: "
PROMPT_CLAUDE_PLAN = "Claude plan: "


class StepError(RuntimeError):
    """A step can't go on (D-235): the message names the fix; the setup state is as it was, the next run resumes at the step."""


def _run_checks(conn: sqlite3.Connection, names: list[str]) -> list[hostcheck.Outcome]:
    return hostcheck.run_checks(conn, names)


def machine_registered(conn: sqlite3.Connection) -> bool:
    return identity.machine_registered(conn)


@dataclass
class Env:
    """What the steps work with (tests pass scripted ones): the database, the host kit, the prompt and the output, who acts."""
    conn: sqlite3.Connection
    kit: claudehome.ConfigKit
    actor: str
    ask: Callable[[str], str] = input
    out: Callable[[str], None] = print
    via: str = "cli"
    checks: Checks = _run_checks
    machine_registered: Callable[[sqlite3.Connection], bool] = machine_registered
    sleep: Callable[[float], None] = time.sleep
    login_timeout: float = LOGIN_TIMEOUT
    login_poll: float = LOGIN_POLL
    repo_dir: Callable[[], str] = host.repo_dir
    params: dict[str, Any] = field(default_factory=dict)
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    at_terminal: Callable[[], bool] = identity.at_terminal

    def perform(self, name: str, params: Mapping[str, Any]) -> Any:
        return actions.perform(self.conn, name, dict(params), actor=self.actor, via=self.via)

    def setting(self, key: str) -> Any:
        return actions.get_setting(self.conn, key)

    def mode(self) -> str:
        rec = actions.setup_state(self.conn)
        mode = rec["mode"]
        if mode not in setupstate.MODES:
            raise StepError("the setup does not know yet whether this is a new install or a restore")
        return str(mode)


def _answer(env: Env, prompt: str, check: Callable[[str], Any], what: str) -> Any:
    """Ask until `check(answer)` accepts (it raises ValueError with the reason); MAX_TRIES answers, then StepError."""
    for _ in range(MAX_TRIES):
        try:
            return check(env.ask(prompt).strip())
        except ValueError as e:
            env.out(f"refused: {e}")
    raise StepError(f"no valid answer for {what} after {MAX_TRIES} tries: nothing was changed, run the setup again")


# ------------------------------------------------------------------ host_checks

def step_host_checks(env: Env) -> dict[str, Any]:
    outcomes = env.checks(env.conn, list(HOST_CHECKS))
    bad: list[str] = []
    for o in outcomes:
        env.out(f"  [{o.status}] {o.name}: {o.detail}" + (f"  (fix: {o.fix})" if o.fix and o.status != "ok" else ""))
        if o.status in ("fail", "skip"):
            bad.append(f"{o.name}: {o.detail}" + (f" (fix: {o.fix})" if o.fix else ""))
    if not outcomes or bad:
        raise StepError("the host checks did not pass: " + ("; ".join(bad) if bad else "none ran") +
                        ". Fix it and run `afclaude setup` again: it resumes here")
    return {"results": {o.name: o.status for o in outcomes}}


# ------------------------------------------------------------------ working_root

def _ancestor_refusals(root: str, conf: Mapping[str, Any]) -> None:
    workroot.check_ancestors(root, conf)


def step_working_root(env: Env) -> dict[str, Any]:
    mode = env.mode()
    saved = env.setting("working_root")
    if mode == "restore" and saved:
        env.out(f"The backup was made with the working folder {saved} (shown for reference only: it is not taken over; "
                "choose the folder of this host)")
    conf = env.kit.host_config()

    def check(answer: str) -> str:
        if not answer:
            raise ValueError("an empty answer is refused: the working folder has no default, choose one (an absolute path)")
        if saved and answer != saved:                   # the restored database names another root: X5's path map moves it
            raise StepError(f"the restored database names the working folder {saved}, not {answer}: restoring into a "
                            "different folder needs the path-map restore (`restore --working-root`, phase 5d X5)")
        workroot.check_root(answer)
        _ancestor_refusals(answer, conf)
        env.perform("install.working_root", {"root": answer, "origin": origin})
        return answer
    origin = workroot.ORIGIN_RESTORE if mode == "restore" else workroot.ORIGIN_SETUP
    root: str = _answer(env, PROMPT_WORKING_ROOT, check, "the working folder")
    env.out(f"Working folder: {root}")
    return {"root": root, "origin": origin}


# ------------------------------------------------------------------ config_mode, claude_plan

def step_config_mode(env: Env) -> dict[str, Any]:
    env.out("Claude's own folder for AFClaude's sessions: `separate` (its own CLAUDE_CONFIG_DIR under the working folder, with a "
            "second login of your account; the choice, D-173) or `shared` (your default ~/.claude, the fallback).")

    def check(answer: str) -> str:
        mode = answer.lower() or workroot.MODE_SEPARATE
        if mode not in workroot.MODES:
            raise ValueError(f"answer separate or shared, not {answer!r}")
        if mode == workroot.MODE_SEPARATE and not workroot.SEPARATE_ENABLED:
            raise ValueError("separate is not usable yet")
        # shared in a new root is safe: the kit hands ka_resume.sh the host.json root of the launch's cwd as its trust root
        # (host_exec.py KA_TRUST_ROOT), and the provision step requires the working root in host.json (X7 lifted the refusal)
        env.perform("setting.set", {"key": "claude_config_mode", "value": mode})
        return mode
    mode: str = _answer(env, PROMPT_CONFIG_MODE, check, "the config mode")
    return {"mode": mode}


def step_claude_plan(env: Env) -> dict[str, Any]:
    env.out("Which Claude plan is the account on? " + ", ".join(f"{k} ({v.label})" for k, v in plans.PLANS.items()))

    def check(answer: str) -> str:
        plan = answer.lower()
        plans.defaults(plan)                                  # ValueError for an empty or unknown answer
        env.perform("setting.set", {"key": "claude_plan", "value": plan})
        return plan
    plan: str = _answer(env, PROMPT_CLAUDE_PLAN, check, "the Claude plan")
    env.out(plans.describe(plan))
    d = plans.defaults(plan)
    return {"plan": plan, "defaults": {"weekly_limit": d.weekly_limit, "session_hours": d.session_hours, "models": list(d.models)}}


# ------------------------------------------------------------------ provision

def install_line(root: str, config_dir: Optional[str], conf: Mapping[str, Any]) -> str:
    """The owner's line for the host kit's installer: the roots host.json has now, in their order (the guard hooks' root is
    named by index), then the working root; the config dir in separate mode. The installer is the only writer of host.json (D-338)."""
    roots = [r for r in (conf.get("roots") or []) if isinstance(r, str)]
    if root not in roots:
        roots.append(root)
    parts = ["docker/install_host_bridge.sh"] + [f"--root {shlex.quote(r)}" for r in roots]
    data = conf.get("data")
    if isinstance(data, str) and data:
        parts.append(f"--data {shlex.quote(data)}")
    claude = conf.get("claude")
    if isinstance(claude, str) and claude:
        parts.append(f"--claude {shlex.quote(claude)}")
    if config_dir is not None:
        parts.append(f"--claude-config-dir {shlex.quote(config_dir)}")
    return " ".join(parts)


def _host_json_ready(conf: Mapping[str, Any], root: str, config_dir: Optional[str]) -> bool:
    if root not in list(conf.get("roots") or []):
        return False
    return config_dir is None or config_dir in (conf.get("config_dirs") or {}).values()


def _hooks_root(env: Env, roots: Sequence[str], root: str) -> int:
    """Which root of host.json holds the owner's `.claude/settings.json` with the guard hooks (D-296): the only other
    root, else the owner says."""
    others = [i for i, r in enumerate(roots) if r != root]
    if len(others) == 1:
        return others[0]
    env.out("Roots of the host kit: " + ", ".join(f"{i}: {r}" for i, r in enumerate(roots)))

    def check(answer: str) -> int:
        if not answer.isdigit() or int(answer) >= len(roots):
            raise ValueError(f"answer the number (0..{len(roots) - 1}) of the root that holds your .claude/settings.json")
        return int(answer)
    result: int = _answer(env, "Which root holds your guard hooks (.claude/settings.json)? ", check, "the guard hooks' root")
    return result


def step_provision(env: Env) -> dict[str, Any]:
    root = env.setting("working_root")
    if root is None:
        raise StepError("no working folder is set")
    separate = env.setting("claude_config_mode") == workroot.MODE_SEPARATE
    cdir = workroot.afclaude_config_dir(root) if separate else None
    conf = env.kit.host_config()
    tries = 0
    while not _host_json_ready(conf, root, cdir):
        if tries >= MAX_TRIES:
            raise StepError("host.json still does not list the working folder" + (" and AFClaude's Claude folder" if cdir else "")
                            + ": run the line above on the host, then `afclaude setup` again")
        tries += 1
        env.out("The host kit's host.json must list the working folder" + (" and AFClaude's own Claude folder" if cdir else "")
                + ". Only the installer writes it (D-338). On the host, as yourself (delete host.json first if it exists: the "
                "installer keeps an existing one; it takes --from and --bin from the install that is there; --claude-config-dir needs the host kit "
                "of this checkout, version 9 or later):\n  " + install_line(root, cdir, conf))
        env.ask("Press Enter when it is done: ")
        conf = env.kit.host_config()
    env.kit.check()
    roots = [r for r in conf["roots"] if isinstance(r, str)]
    idx = roots.index(root)
    try:
        env.kit.listing(export.Scope("root", str(idx)), export.SHARED_ROOT_PREFIXES)      # the kit denies a root listing without prefixes
    except export.ExportError as e:
        raise StepError(f"the working folder {root} is not usable on the host ({e}): create it (mkdir) as the user the host "
                        "kit runs as, then run `afclaude setup` again") from e
    if cdir is None:
        env.out("Shared mode: AFClaude's sessions use your default Claude folder; nothing is provisioned.")
        return {"config_dir": workroot.DEFAULT_DIR, "root_index": idx}
    try:
        rec = claudehome.provision(env.conn, env.kit, hooks_root_index=_hooks_root(env, roots, root), actor=env.actor, via=env.via)
    except (claudehome.ClaudeHomeError, export.ExportError) as e:
        raise StepError(f"provisioning {cdir} failed: {e}") from e
    env.out(f"Provisioned {cdir}: {', '.join(sorted(rec['files']))}; guard hooks copied: {', '.join(h['name'] for h in rec['hooks'])}")
    return {"config_dir": cdir, "config_id": rec["config_id"], "root_index": idx, "files": sorted(rec["files"]),
            "hooks": [h["name"] for h in rec["hooks"]]}


# ------------------------------------------------------------------ login, trust

def step_login(env: Env) -> dict[str, Any]:
    if env.setting("claude_config_mode") != workroot.MODE_SEPARATE:
        outs = env.checks(env.conn, ["claude", "logged_in"])
        bad = [f"{o.name}: {o.detail}" for o in outs if o.status != "ok"]
        if bad:
            raise StepError("the default Claude folder is not signed in (" + "; ".join(bad) + "): run `claude auth login` on "
                            "the host, then `afclaude setup` again")
        return {"config_dir": workroot.DEFAULT_DIR}
    rec = actions.claude_config_record(env.conn)
    if rec is None:
        raise StepError("AFClaude's Claude folder was not provisioned")
    cdir, cid = rec["config_dir"], rec["config_id"]
    try:
        if not claudehome.logged_in(env.kit, cid, cdir):
            env.out("Sign in AFClaude's own Claude folder, on the host (the same account; the login is yours, AFClaude never "
                    f"does it):\n  {claudehome.login_line(cdir)}\nWaiting for `claude auth status`...")
            claudehome.wait_for_login(env.kit, cid, cdir, timeout=env.login_timeout, poll=env.login_poll, sleep=env.sleep)
    except claudehome.ClaudeHomeError as e:
        raise StepError(str(e)) from e
    env.out("Signed in.")
    return {"config_dir": cdir}


def step_trust(env: Env) -> dict[str, Any]:
    if env.setting("claude_config_mode") != workroot.MODE_SEPARATE:
        env.out("Shared mode: permissions are your default Claude folder's; every launch marks its folder trusted there, inside the "
                "working folder (the host kit's root of the launch).")
        return {"mode": workroot.MODE_SHARED, "accepted": True}
    try:
        findings = claudehome.check(env.conn, env.kit)
    except (claudehome.ClaudeHomeError, export.ExportError) as e:
        raise StepError(f"AFClaude's Claude folder can't be checked: {e}") from e
    for f in findings:
        env.out(f"  [{f.level}] {f.name}: {f.text}")
    failed = [f for f in findings if f.level == "fail"]
    if failed:
        raise StepError("AFClaude's Claude folder is not as provisioned after the login: " + "; ".join(f.text for f in failed)
                        + ". Run `afclaude setup --reapply`, then `afclaude setup` again")
    rec = actions.claude_config_record(env.conn)
    assert rec is not None
    tpl = claudehome.load_templates()
    allow = list(((tpl.settings.get("permissions") or {}).get("allow")) or [])
    trusted = [rec["root"], *claudehome.project_paths(env.conn, rec["root"])]
    env.out("AFClaude's sessions run with these permissions: allowed without asking: " + (", ".join(allow) or "nothing extra")
            + f"; the owner's guard hooks (copied, D-296): {', '.join(h['name'] for h in rec['hooks'])}; trusted folders: "
            + ", ".join(trusted))

    def check(answer: str) -> bool:
        if answer.lower() not in ("yes", "no"):
            raise ValueError("answer yes or no")
        return answer.lower() == "yes"
    if not _answer(env, "Accept these permissions for AFClaude's sessions? [yes/no]: ", check, "the permissions"):
        raise StepError("the permissions were not accepted: nothing more is set up; change claude_home/ and run "
                        "`afclaude setup --reapply`, or run `afclaude setup` again to answer")
    return {"mode": workroot.MODE_SEPARATE, "accepted": True, "allow": allow, "trusted": trusted}


# ------------------------------------------------------------------ machine, time_zone, finish

def step_machine(env: Env) -> dict[str, Any]:
    if env.machine_registered(env.conn):
        env.out("This host already has a machine user.")
        return {"registered": True}
    try:
        where = f"cd {shlex.quote(env.repo_dir())} && "
    except host.HostRepoError:
        where = "from AFClaude's checkout: "
    env.out("Register this host as a machine (its machine user acts for your own Claude sessions, D-195). In a plain shell on "
            f"the host, not in a Claude session and not in the container:\n  {where}python3 tasks.py machine register-host\n"
            "It grants the owner role at once (D-290; a machine user has no access until a role is granted, D-195). For another "
            "role: `machine code` then `machine register CODE` and `grant set`.")

    def check(answer: str) -> bool:
        a = answer.lower()
        if a not in ("done", "later"):
            raise ValueError("answer done (after running it) or later")
        if a == "done" and not env.machine_registered(env.conn):
            raise ValueError("no machine user with a token is registered yet: run the line above, then answer done (or later)")
        return a == "done"
    done: bool = _answer(env, "Registered? [done/later]: ", check, "the machine registration")
    if not done:
        env.out("Not registered yet: run the line above later. Until then this host's own sessions act as the owner (`cli`).")
    return {"registered": done, "deferred": not done}


def step_time_zone(env: Env) -> dict[str, Any]:
    current = env.setting("window_tz")

    def check(answer: str) -> str:
        tz = answer or str(current)
        env.perform("setting.set", {"key": "window_tz", "value": tz})
        return tz
    tz: str = _answer(env, f"Time zone of the schedule [{current}; Enter keeps it]: ", check, "the time zone")
    return {"tz": tz}


def step_finish(env: Env) -> dict[str, Any]:
    paused = bool(env.setting("automation_paused"))
    if not paused:
        env.perform("automation.set", {"paused": True, "reason": "set up: check the host, then resume (D-173)"})
    env.out("The setup is done: the install is ready and paused. Look at the host checks (on the host: `docker exec "
            "afclaude-runner afclaude host check`), then resume with `afclaude tasks automation resume`.")
    return {"paused": True}


STEP_FUNCS: dict[str, Callable[[Env], dict[str, Any]]] = {
    "host_checks": step_host_checks, "working_root": step_working_root, "config_mode": step_config_mode,
    "claude_plan": step_claude_plan, "provision": step_provision, "login": step_login, "trust": step_trust,
    "machine": step_machine, "time_zone": step_time_zone, "finish": step_finish,
}


# ------------------------------------------------------------------ the run

def begin(env: Env) -> dict[str, Any]:
    """Record the host-side part (the data folder is where this database is; new or restore from the database's own
    restore mark) when it is not there yet. -> the state."""
    if env.setting("working_root_origin") == workroot.ORIGIN_LEGACY:
        raise StepError(f"this install predates the setup: its working folder {env.setting('working_root')} is the legacy "
                        "root, recorded by the deploy step, and it keeps running as it is until its move (phase 5e); "
                        "nothing was changed")
    rec = actions.setup_state(env.conn)
    if "data_dir" not in rec["steps"]:
        env.perform("install.setup_step", {"step": "data_dir", "detail": {}})
    if "install_mode" not in actions.setup_state(env.conn)["steps"]:
        mode = "restore" if store.get_meta(env.conn, "restored_from") else "new"
        env.perform("install.setup_step", {"step": "install_mode", "detail": {"mode": mode}})
    return actions.setup_state(env.conn)


def run_step(env: Env, name: str) -> dict[str, Any]:
    """One step, only when it is the next one (never skips ahead); recorded when it worked. -> its detail."""
    if name not in STEP_FUNCS:
        raise StepError(f"{name} is not a step of the part after the data folder")
    rec = actions.setup_state(env.conn)
    if name in rec["steps"]:
        raise StepError(f"setup step {name} is already done")
    nxt = setupstate.next_step(rec)
    if nxt != name:
        raise StepError(f"setup step {name} can't run before {nxt}: the steps go in order ({', '.join(setupstate.STEPS)})")
    detail = STEP_FUNCS[name](env)
    env.perform("install.setup_step", {"step": name, "detail": detail})
    return detail


def offer_owner_link(env: Env) -> None:
    """The setup's last words where the dashboard is on (AFCLAUDE_PUBLIC_URL) and no person owns it yet: the
    first owner's link (docs/phase6a_plan.md §3.5, D-293), printed here only, and only on a screen: a captured
    run would keep a working link. Without the URL nothing changes."""
    url = env.environ.get("AFCLAUDE_PUBLIC_URL")
    if not url or store.has_person_owner(env.conn):
        return
    from dashboard import setup as signin         # late: the web's dependencies, only where the dashboard is on
    from dashboard.security import PublicUrl
    try:
        PublicUrl.parse(url)
    except ValueError as exc:                     # MCP takes more addresses than the dashboard (§10.2)
        env.out(f"The dashboard has no owner yet, and no link can be made for one with this AFCLAUDE_PUBLIC_URL: {exc}")
        return
    hint = ("The dashboard has no owner yet. For the link to become it, type in a plain terminal on the server: "
            "docker exec -it afclaude-mcp afclaude admin setup-link")
    if not env.at_terminal():
        env.out(hint)
        return
    try:
        link = signin.mint_first_owner_link(env.conn, url, env.environ)
    except signin.ClaudeRefused:                  # D-439: a Claude chat never gets a sign-in link
        env.out(hint)
        return
    env.out(f"The dashboard has no owner yet. Open this link to become it (works once, for 24 h):\n{link}")


def run(env: Env) -> int:
    """Everything that is not done yet, in order; resumes where an earlier run stopped. 0 when the setup is finished."""
    rec = begin(env)
    if setupstate.finished(rec):
        env.out("The setup of this install is finished.")
        offer_owner_link(env)
        return 0
    done = [s for s in setupstate.STEPS if s in rec["steps"] and s not in ("data_dir", "install_mode")]
    if done:
        env.out(f"Resuming the setup: done so far: {', '.join(done)}; next: {setupstate.next_step(rec)}.")
    while True:
        nxt = setupstate.next_step(actions.setup_state(env.conn))
        if nxt is None:
            break
        env.out(f"== {nxt}")
        run_step(env, nxt)
    offer_owner_link(env)
    return 0
