#!/usr/bin/env python3
"""validate_restore.py: post-restore validation (phase 5d X6, docs/phase5d_plan.md §3.6; D-165, D-180, D-173, D-234, D-235, D-338, D-380, D-400).

`afclaude validate --part a|b|c --json [--restore-record PATH]` checks that a restored install (the setup's restore into a new working
root, X5) is complete and usable, item by item (docs/phase5e_plan.md §3.7 items 1-9):

  part a (no login):  1 bundle      the restore is recorded (meta.restored_from, meta.restore_record) and consistent
                      2 database    the restored database's paths sit under the new root and config dir; nothing left unmapped
                      3 claude_files every file the restore wrote is there with its checksum (the host kit's read-only `claude-verify`)
                      4 host_checks the host checks in the new layout (bridge, kit, tmux, claude, mcp, disk, clock, root, config dir, machine)
                      5 dispatcher  a dispatcher dry run on the restored database (usage is not read)
  part b (login):     6 login       the new config dir is signed in (`claude auth status` of that dir, through the kit)
                      7 e2e_session a Haiku session in tmux, started in the new root with the new config dir (hostcheck `e2e`)
                      8 resume_lookup per task-manager: its row names the new config dir, its transcript is found by id under it, and the
                                      launch cwd the runner uses (`keepalive.launch_cwd`: the row's mapped cwd, there on the host)
                                      lies under the new root; the real `--resume` is the first continue after the owner resumed
  part c:             9 first_continue: not recorded automatically (no code writes it yet): check the first continue by hand; a
                      stored record (install.validation) is read here, never written by the driver

stdout (`--json`): {"part", "ok", "items": [{"item", "name", "ok", "detail"}]}; exit 1 when any item failed (or a part-c record is
missing). A failed item keeps the install paused with the item named (failstop.fail: alert + pause, D-235) and the result is kept in
meta.restore_validation (action `install.validation`, audited); `automation resume` of a restored install is refused until parts a
and b passed (actions.validation_pending; `--force-unvalidated` is the owner's override). `afclaude status` prints the stored result.

Validation runs ON TOP of the setup, it does not replace it: a restore bumps install_epoch, which drops meta.setup_state, and the
setup re-runs (it provisions the new host side and signs in); part B runs while that setup is still unfinished (the owner's
steps come after it), so item 7's test session alone passes the launch gate (setupstate.gate); a same-host rollback keeps the setup (actions.install_restored) and does
not need this validation (no restore record). The kit never writes here: `claude-verify` is read-only, and nothing in this module
writes to the host or to host.json (D-338); a missing kit command is a failed item naming the reinstall, never a skipped one."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional, Protocol

import actions
import claudehome
import export
import failstop
import host
import hostcheck
import identity
import store
import workroot

PARTS = actions.VALIDATION_PARTS
ITEMS: dict[int, str] = {1: "bundle", 2: "database", 3: "claude_files", 4: "host_checks", 5: "dispatcher", 6: "login",
                         7: "e2e_session", 8: "resume_lookup", 9: "first_continue"}
PART_ITEMS: dict[str, tuple[int, ...]] = {"a": (1, 2, 3, 4, 5), "b": (6, 7, 8), "c": (9,)}
# Part a needs no login: the checks that read the host and the install, not a signed-in session.
PART_A_CHECKS = ("bridge", "kit", "tmux", "claude", "mcp", "disk", "clock", "working_root", "claude_config", "machine")
KIT_COMMAND = "claude-verify"
VERIFY_TIMEOUT = 1800.0            # seconds the kit may take to read and hash the restored files (D-234: a timeout is a failed item)
LIST_MAX = 5                       # names shown per finding in an item's detail
# Claude Code's state file: the restore checks its checksum as it writes it; the provisioning after it merges keys into it (claude-config
# apply) and Claude Code rewrites it, so for another checksum item 3 asks that it still parses and holds every key the restore wrote
MERGED_MEMBER = "config/.claude.json"
DISPATCH_TIMEOUT = 300.0
RESUME_TURN_BUDGET = 420.0         # seconds one task-manager's --resume turn may take (hostcheck.E2E_WAIT plus the start and the kill)
FIRST_CONTINUE_PENDING = ("not recorded: item 9 is not recorded automatically (install.validation, part c): check the first "
                          "continue after the resume by hand")


class ValidateError(RuntimeError):
    """The validation could not run at all (no restore record, a bad argument): exit 2, nothing recorded (D-235)."""


@dataclass(frozen=True)
class Item:
    item: int
    name: str
    ok: bool
    detail: str

    def to_json(self) -> dict[str, Any]:
        return {"item": self.item, "name": self.name, "ok": self.ok, "detail": self.detail}


def _item(n: int, ok: bool, detail: str) -> Item:
    return Item(n, ITEMS[n], ok, detail)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _names(names: Sequence[str]) -> str:
    return ", ".join(names[:LIST_MAX]) + (f" (+{len(names) - LIST_MAX} more)" if len(names) > LIST_MAX else "")


# ------------------------------------------------------------------ the kit

class VerifyKit(export.Kit, Protocol):
    def verify(self, config_id: str, root_index: int, files: Mapping[str, str]) -> dict[str, Any]: ...
    def auth_status(self, config_id: str) -> tuple[int, str]: ...


class BridgeVerifyKit(claudehome.BridgeConfigKit):
    """The kit over the bridge: `claude-verify <config id> <root index>` (kit 14, read-only) and the config dir's `auth-status`."""

    def check(self) -> None:
        super().check()
        try:
            info = getattr(host, "check_kit")(old_ok=True, oldest=getattr(host, "NEW_ARGS_KIT"))
        except getattr(host, "HostKitError") as e:
            raise export.ExportError(f"the host kit does not match this code: {e}") from e
        if info is None or KIT_COMMAND not in info.get("commands", []):
            raise export.KitUnavailable(f"{export.KIT_MISSING}: the installed kit lacks {KIT_COMMAND} (kit 14, "
                                        "docs/phase5d_x6_kit_claude_verify.patch)")

    def verify(self, config_id: str, root_index: int, files: Mapping[str, str]) -> dict[str, Any]:
        proc = self._call([KIT_COMMAND, config_id, str(root_index)])
        try:
            out, err = proc.communicate(json.dumps(dict(files)).encode(), timeout=VERIFY_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise export.ExportError(f"{KIT_COMMAND} did not answer within {VERIFY_TIMEOUT:g} s") from None
        self._rc(proc.returncode, err, KIT_COMMAND)
        try:
            answer = json.loads(out.decode("utf-8"))
        except ValueError as e:
            raise export.ExportError(f"{KIT_COMMAND} answered something that is not JSON: {e}") from e
        if not isinstance(answer, dict):
            raise export.ExportError(f"{KIT_COMMAND} answered something that is not an object")
        return answer


# ------------------------------------------------------------------ what a run needs from outside

class Probes:
    """The calls that reach the host or the live code, one place so a test replaces them (never a real bridge in a unit test)."""

    def host_checks(self, conn: sqlite3.Connection, names: list[str], *, for_validation: bool = False) -> list[hostcheck.Outcome]:
        return hostcheck.run_checks(conn, names, for_validation=for_validation)

    def dispatcher_dry_run(self, conn: sqlite3.Connection) -> str:
        """One dispatcher pass without arming and without reading usage (a usage reading would fail while logged out and would
        alert and pause): -> a one-line summary; any error raises. Every continue it would make must name a cwd under the new root."""
        disp: Any = importlib.import_module("dispatcher")
        cfg = disp.load_config(None)
        state = disp.load_state()
        rep = disp.run_pass(conn, cfg, state, disp.datetime.now(disp.UTC), False, lambda _now: None)
        return str(disp.summary(rep, False)) + f" (usage not read: {len(rep['continue'])} would continue)"

    def bridge_readers(self) -> bool:
        tx: Any = importlib.import_module("txsource")
        return bool(tx.bridge_on())

    def transcript(self, session_id: str) -> Optional[str]:
        ka: Any = importlib.import_module("keepalive")
        path = ka.transcript_path(session_id)
        return str(path) if path else None

    def launch_cwd(self, conn: sqlite3.Connection, session_id: str, path: str) -> str:
        """The cwd the runner launches the session with (keepalive.launch_cwd): its row's mapped cwd, checked on the host.
        One that is gone or could not be checked raises LaunchCwdError."""
        ka: Any = importlib.import_module("keepalive")
        return str(ka.launch_cwd(conn, session_id, path))

    def resume_turn(self, conn: sqlite3.Connection, session_id: str, cwd: str, config_dir: str) -> tuple[bool, str]:
        """`--resume-turn`: one real Haiku turn of `claude --resume <session id>` in tmux (ka_resume.sh through the kit, the e2e check's
        session name; the kit offers no private tmux socket), started with `cwd` and the new config dir; the reply seen, the session
        killed, with no tool and no MCP server (`--no-tools`: the resumed task-manager's own project settings allow tasks.py, deploy and the
        afclaude tools). A context too big for Haiku is a failed turn. -> (ok, detail). A rehearsal only: the turn is appended to the transcript."""
        ctx = hostcheck.Ctx(conn=conn)
        ctx.budget = RESUME_TURN_BUDGET
        ctx.deadline = time.monotonic() + RESUME_TURN_BUDGET
        try:
            res = hostcheck.haiku_turn(ctx, session_id, cwd, config_dir, new=False, no_tools=True)
        except subprocess.TimeoutExpired:
            return False, f"no answer within {RESUME_TURN_BUDGET:g} s"
        return res.status == "ok", res.detail

    def recorded_cwd(self, path: str) -> Optional[str]:
        ka: Any = importlib.import_module("keepalive")
        cwd = (ka.last_message(path) or {}).get("cwd")
        return str(cwd) if cwd else None


@dataclass
class Run:
    conn: sqlite3.Connection
    kit: VerifyKit
    probes: Probes
    record: dict[str, Any]
    file_record: Optional[dict[str, Any]] = None        # the setup's `restore_record` as given with --restore-record
    resume_turn: bool = False                            # part b: one real Haiku --resume turn per task-manager (a rehearsal only)


# ------------------------------------------------------------------ part a

def item_bundle(r: Run) -> Item:
    rec = r.record
    raw = store.get_meta(r.conn, "restored_from")
    if raw is None or store.get_meta(r.conn, "restored_at") is None:
        return _item(1, False, "meta.restored_from / restored_at are not set: this database was not restored (install.restored)")
    src = json.loads(raw)
    if not isinstance(src, dict) or not src.get("bundle_sha256"):
        return _item(1, False, "meta.restored_from names no bundle checksum")
    if src.get("install_epoch") is None or int(actions.install_epoch(r.conn)) <= int(src["install_epoch"]):
        return _item(1, False, f"install_epoch {actions.install_epoch(r.conn)} was not bumped past the bundle's {src.get('install_epoch')}")
    if r.file_record is not None:
        fr = r.file_record
        bad = [k for k in ("new_root", "new_config_dir", "recorded_at") if fr.get(k) != rec.get(k)]
        if bad:
            return _item(1, False, f"the restore record file given does not match meta.restore_record ({', '.join(bad)} differ): "
                         "it is another restore's")
    return _item(1, True, f"restored from a {src.get('kind')} bundle of {src.get('created_at')} (sha256 {str(src['bundle_sha256'])[:12]}), "
                 f"install_epoch {actions.install_epoch(r.conn)}, restore record of {rec.get('recorded_at')}")


def item_database(r: Run) -> Item:
    rec, conn = r.record, r.conn
    problems: list[str] = []
    check = conn.execute("PRAGMA quick_check").fetchone()
    if check is None or check[0] != "ok":
        problems.append(f"quick_check: {check[0] if check else 'no answer'}")
    root = str(rec.get("new_root") or "")
    cdir = str(rec.get("new_config_dir") or "")
    for key, want in (("working_root", root), ("working_root_origin", workroot.ORIGIN_RESTORE), ("claude_config_mode", workroot.MODE_SEPARATE)):
        have = actions.get_setting(conn, key)
        if have != want:
            problems.append(f"setting {key} is {have!r}, the restore record says {want!r}")
    if not root or cdir != workroot.afclaude_config_dir(root):
        problems.append(f"the record's config dir {cdir!r} is not the one derived from the root {root!r}")
    outside = [f"project {n} ({p})" for n, p in conn.execute("SELECT name, path FROM projects WHERE path IS NOT NULL")
               if not _under(str(p), root)]
    if outside:
        problems.append(f"projects outside the new root: {_names(outside)}")
    bad_sessions = []
    for sid, kind, cwd, cd in conn.execute("SELECT session_id, kind, cwd, config_dir FROM driven_sessions"):
        if kind not in actions.PATH_MAP_AFCLAUDE_KINDS:
            continue
        if cd != cdir or (cwd and not _under(str(cwd), root)):
            bad_sessions.append(f"{str(sid)[:8]} ({kind}: cwd {cwd}, config dir {cd})")
    if bad_sessions:
        problems.append(f"AFClaude sessions not on the new root and config dir: {_names(bad_sessions)}")
    n_unmapped = int(rec.get("unmapped_count") or 0)
    if n_unmapped:
        problems.append(f"{n_unmapped} path value(s) of the database no pair of the path map covers: "
                        f"{_names([str(x) for x in rec.get('unmapped') or []])}")
    if problems:
        return _item(2, False, "; ".join(problems))
    mapped = rec.get("mapped") or {}
    return _item(2, True, f"integrity ok, working root {root} (origin restore, separate mode), mapped: "
                 f"{mapped.get('projects', 0)} project(s), {mapped.get('driven_sessions', 0)} session row(s), "
                 f"{len(mapped.get('settings') or [])} setting(s); {rec.get('kept_count', 0)} value(s) kept on purpose (listed in the record)")


def _place(r: Run) -> claudehome.Place:
    """The new root and config dir as host.json lists them (claudehome.place: a fail when the kit does not)."""
    return claudehome.place(r.conn, r.kit)


def _merged_problem(r: Run, place: claudehome.Place) -> Optional[str]:
    """Why a .claude.json with another checksum no longer holds what the restore wrote, or None: it must be a JSON object with every
    top-level key and every `projects` path of the restore record. The file can hold the login: it is read into a private temp dir
    that is removed, and only key names are reported."""
    want = (r.record.get("claude") or {}).get("claude_json_keys")
    if not want:
        return "has another checksum and the restore record has no key list to check it against (restored by older code)"
    with tempfile.TemporaryDirectory(prefix="afclaude-verify-") as tmp:
        try:
            got = r.kit.fetch(export.Scope("json", place.config_id), [export.CLAUDE_JSON], os.path.join(tmp, "got"))
            with open(got[export.CLAUDE_JSON].local, "rb") as f:
                doc = json.loads(f.read().decode("utf-8"))
        except export.ExportError as e:
            return f"could not be read: {str(e)[:300]}"
        except ValueError:
            return "does not parse as JSON"
    if not isinstance(doc, dict):
        return "is not a JSON object"
    projects = doc.get("projects")
    gone = [str(k) for k in want["top"] if k not in doc]
    gone += [f"projects[{p}]" for p in want["projects"] if not isinstance(projects, dict) or p not in projects]
    if gone:
        return f"no longer holds {len(gone)} restored key(s): {_names(gone)}"
    return None


def item_claude_files(r: Run) -> Item:
    files = actions.restore_files(r.conn)
    if not files:
        return _item(3, False, "meta.restore_files is empty: the restore recorded no files to verify (restored without a Claude part, "
                     "or by code older than X6)")
    try:
        r.kit.check()
        place = _place(r)
        ans = r.kit.verify(place.config_id, place.root_index, files)
    except (export.ExportError, claudehome.ClaudeHomeError) as e:
        return _item(3, False, f"{KIT_COMMAND} could not run: {str(e)[:300]}" + (
            "; the owner installs the new host kit (docs/phase5d_x6_kit_claude_verify.patch)" if isinstance(e, export.KitUnavailable) else ""))
    if ans.get("config") != place.config_id or ans.get("root") != place.root_index:
        return _item(3, False, f"{KIT_COMMAND} answered for another config dir or root ({ans.get('config')!r}, {ans.get('root')!r})")
    n_bad = {k: int(ans.get(f"{k}_count") or 0) for k in ("missing", "mismatch", "bad")}
    if ans.get("checked") != len(files) or ans.get("ok") != len(files) - sum(n_bad.values()):
        return _item(3, False, f"{KIT_COMMAND} checked {ans.get('checked')} of {len(files)} files and found {ans.get('ok')} ok: "
                     "its answer does not add up")
    merged = MERGED_MEMBER in (ans.get("mismatch") or [])
    if merged:
        n_bad["mismatch"] -= 1
    if any(n_bad.values()):
        parts = []
        if n_bad["missing"]:
            parts.append(f"{n_bad['missing']} missing ({_names([str(x) for x in ans.get('missing') or []])})")
        if n_bad["mismatch"]:
            parts.append(f"{n_bad['mismatch']} with another checksum "
                         f"({_names([str(x) for x in ans.get('mismatch') or [] if x != MERGED_MEMBER])})")
        if n_bad["bad"]:
            parts.append(f"{n_bad['bad']} unreadable or not regular files ({_names([str(b.get('member')) + ': ' + str(b.get('why')) for b in ans.get('bad') or []])})")
        return _item(3, False, f"of {len(files)} restored files in {place.config_dir} and the root: " + "; ".join(parts))
    if merged:
        why = _merged_problem(r, place)
        if why:
            return _item(3, False, f"{MERGED_MEMBER} {why}")
    rec_claude = r.record.get("claude") or {}
    per_name = (rec_claude.get("not_restored") or {}).get("files_per_name") or {}
    n_left = sum(int(v) for v in per_name.values()) if isinstance(per_name, dict) else 0
    changed = f"; {MERGED_MEMBER} has another checksum (the provisioning's merge) and still holds the restored keys" if merged else ""
    return _item(3, True, f"all {len(files)} restored files are there with their checksum under {place.config_dir} and the root "
                 f"(encoded names as mapped){changed}; {n_left} bundle member(s) were deliberately not restored (D-400, listed in the record)")


def item_host_checks(r: Run) -> Item:
    outcomes = r.probes.host_checks(r.conn, list(PART_A_CHECKS))
    seen = {o.name for o in outcomes}
    missing = [n for n in PART_A_CHECKS if n not in seen]
    bad = [f"{o.name}: {o.status} ({o.detail[:160]})" for o in outcomes if o.status in ("fail", "skip")]
    if missing:
        bad.append(f"not run: {', '.join(missing)}")
    if bad:
        return _item(4, False, "; ".join(bad))
    warns = [o.name for o in outcomes if o.status == "warn"]
    return _item(4, True, f"{len(outcomes)} host checks ok" + (f"; warnings (read them): {', '.join(warns)}" if warns else ""))


def item_dispatcher(r: Run) -> Item:
    try:
        return _item(5, True, r.probes.dispatcher_dry_run(r.conn))
    except Exception as e:  # noqa: BLE001 - a crashing dry run is a failed item naming it (D-235)
        return _item(5, False, f"the dispatcher dry run on the restored database raised {type(e).__name__}: {str(e)[:300]}")


# ------------------------------------------------------------------ part b

def _single(outcomes: list[hostcheck.Outcome], name: str) -> hostcheck.Outcome:
    for o in outcomes:
        if o.name == name:
            return o
    raise ValidateError(f"the host check {name} did not run")


def item_login(r: Run) -> Item:
    o = _single(r.probes.host_checks(r.conn, ["logged_in"]), "logged_in")
    if o.status != "ok":
        return _item(6, False, f"{o.status}: {o.detail[:300]}" + (f" (fix: {o.fix[:200]})" if o.fix else ""))
    return _item(6, True, o.detail + ". Not checked: `claude doctor` and Remote Control eligibility of the new dir (the kit's "
                 "`claude doctor` runs for the owner's default dir only)")


def item_e2e(r: Run) -> Item:
    # the one launch that passes the setup gate (setupstate.gate): the owner finishes the setup only after this validation
    o = _single(r.probes.host_checks(r.conn, ["e2e"], for_validation=True), "e2e")
    if o.status != "ok":
        return _item(7, False, f"{o.status}: {o.detail[:300]}")
    return _item(7, True, o.detail + " (in the new working root, with the new config dir; the MCP round trip of that session is "
                 "not part of this check, the mcp host check covers the server)")


def item_resume_lookup(r: Run) -> Item:
    """Per task-manager: its row names the new config dir and a cwd under the new root (as the path map wrote it), its transcript is
    found by id, and the launch cwd the runner would use equals that row cwd and exists: a launch cwd that differs (the transcript's old
    path, or the repo the runner falls back to) fails, whatever else it is under. With `--resume-turn` one real Haiku `--resume`
    of the session in that cwd answers too."""
    conn = r.conn
    ka: Any = importlib.import_module("keepalive")
    root, cdir = str(r.record.get("new_root") or ""), str(r.record.get("new_config_dir") or "")
    tms = store.manager_sessions(conn)
    if not tms:
        return _item(8, False, "no project has a task-manager session (projects.manager_session): nothing to resume")
    if not r.probes.bridge_readers():
        return _item(8, False, "AFCLAUDE_READERS is not `bridge`: the container reads no transcript under the new config dir "
                     "(the mounts show the owner's default dir only)")
    bad: list[str] = []
    notes: list[str] = []
    for t in tms:
        sid, who = str(t["session"]), f"{t['name']} ({str(t['session'])[:8]})"
        row = conn.execute("SELECT config_dir, cwd FROM driven_sessions WHERE session_id=?", (sid,)).fetchone()
        if row is None or row[0] != cdir:
            bad.append(f"{who}: its driven_sessions row names {row[0] if row else 'no row'}, not the new config dir")
            continue
        row_cwd = str(row[1] or "")
        if not row_cwd or not _under(row_cwd, root):
            bad.append(f"{who}: its driven_sessions row cwd {row_cwd or 'is empty'} is not under the new root {root}")
            continue
        path = r.probes.transcript(sid)
        if path is None:
            bad.append(f"{who}: no transcript with that id under the new config dir (the real --resume would fall to the "
                       "hand-off path, design §11.3 step 9)")
            continue
        try:
            launch = r.probes.launch_cwd(conn, sid, path)
        except ka.LaunchCwdError as e:
            bad.append(f"{who}: the runner has no launch cwd: {e}")
            continue
        if launch != row_cwd:
            recorded = r.probes.recorded_cwd(path)
            bad.append(f"{who}: the runner would launch it in {launch}, not in its row's mapped cwd {row_cwd}"
                       + (f" (the transcript's last cwd is {recorded})" if recorded else "") + ": the launch cwd must come from the row")
            continue
        note = f"{who}: transcript found, launch cwd {launch} = the row's"
        if r.resume_turn:
            ok, detail = r.probes.resume_turn(conn, sid, launch, cdir)
            if not ok:
                bad.append(f"{who}: the --resume turn failed: {detail}")
                continue
            note += f", one Haiku --resume turn answered ({detail})"
        notes.append(note)
    if bad:
        return _item(8, False, "; ".join(bad))
    return _item(8, True, "; ".join(notes))


# ------------------------------------------------------------------ part c, the record, the run

def item_first_continue(r: Run) -> Item:
    val = actions.restore_validation(r.conn)
    got = ((val or {}).get("parts") or {}).get("c") if val and val.get("restore_recorded_at") == r.record.get("recorded_at") else None
    if not got:
        return _item(9, False, FIRST_CONTINUE_PENDING)
    for i in got.get("items") or []:
        if i.get("item") == 9:
            return _item(9, bool(i.get("ok")), str(i.get("detail")))
    return _item(9, False, "the stored part c holds no item 9")


CHECKS: dict[int, Callable[[Run], Item]] = {1: item_bundle, 2: item_database, 3: item_claude_files, 4: item_host_checks, 5: item_dispatcher,
                                             6: item_login, 7: item_e2e, 8: item_resume_lookup, 9: item_first_continue}


def run_part(conn: sqlite3.Connection, part: str, *, kit: Optional[VerifyKit] = None, probes: Optional[Probes] = None,
             file_record: Optional[dict[str, Any]] = None, resume_turn: bool = False) -> list[Item]:
    """The items of `part` on this install; every item runs (no stopping at the first failure), an item that raises is a failed
    item naming the exception. ValidateError when there is no restore record."""
    if part not in PARTS:
        raise ValidateError(f"part must be one of {', '.join(PARTS)}")
    if resume_turn and part != "b":
        raise ValidateError("--resume-turn belongs to part b")
    record = actions.restore_record(conn)
    if record is None:
        raise ValidateError("this install has no restore record (meta.restore_record): it was not restored with a Claude part, "
                            "there is nothing to validate (setup, then `afclaude restore --working-root`)")
    run = Run(conn, kit or BridgeVerifyKit(), probes or Probes(), record, file_record, resume_turn)
    out: list[Item] = []
    for n in PART_ITEMS[part]:
        try:
            out.append(CHECKS[n](run))
        except Exception as e:  # noqa: BLE001 - a crashing item is a failed item, not a silent one (D-235)
            out.append(_item(n, False, f"the check itself raised {type(e).__name__}: {str(e)[:300]}"))
    return out


def record_part(conn: sqlite3.Connection, part: str, items: Sequence[Item], *, actor: Optional[str] = None, via: str = "cli",
                alert: Optional[Callable[..., Any]] = None) -> None:
    """Store the result (audited) and, for a failed item, keep the install paused with the item named: failstop.fail (alert, error
    log, the install-wide pause with the reason) once for the first failed item of this part."""
    ok = all(i.ok for i in items)
    # the real principal, not a hard-coded `cli`: a task-manager or agent running this is refused or turned into a proposal
    actions.perform(conn, "install.validation", {"part": part, "ok": ok, "items": [i.to_json() for i in items]},
                    actor=actor or identity.cli_actor(), via=via)
    if ok:
        return
    failed = [i for i in items if not i.ok]
    first = failed[0]
    fail: Callable[..., Any] = failstop.fail
    kw: dict[str, Any] = {"alert": alert} if alert is not None else {}
    fail("validate", f"post-restore validation part {part.upper()} failed at item {first.item} {first.name}",
         "; ".join(f"item {i.item} {i.name}: {i.detail}" for i in failed)[:1500], **kw)


def report(part: str, items: Sequence[Item]) -> dict[str, Any]:
    return {"part": part, "ok": all(i.ok for i in items), "items": [i.to_json() for i in items]}


def render(part: str, items: Sequence[Item]) -> str:
    lines = [f"post-restore validation, part {part.upper()}: " + ("passed" if all(i.ok for i in items) else "FAILED")]
    lines += [f"  {'ok  ' if i.ok else 'FAIL'} item {i.item} {i.name}: {i.detail}" for i in items]
    return "\n".join(lines)


def status_text(conn: sqlite3.Connection) -> str:
    """What `afclaude status` prints about the restore: the validation's stored result per part, and what keeps the pause."""
    rec = actions.restore_record(conn)
    if rec is None:
        return "restore: this install was not restored with a Claude part (no post-restore validation)"
    val = actions.restore_validation(conn)
    cur = val if val and val.get("restore_recorded_at") == rec.get("recorded_at") else None
    lines = [f"restore: into {rec.get('new_root')} (record of {rec.get('recorded_at')})"]
    for p in PARTS:
        got = ((cur or {}).get("parts") or {}).get(p)
        if not got:
            lines.append(f"  part {p.upper()}: not run" + (" (not recorded automatically: check the first continue by hand)" if p == "c" else ""))
            continue
        lines.append(f"  part {p.upper()}: {'passed' if got['ok'] else 'FAILED'} at {got['at']}")
        lines += [f"    {'ok  ' if i['ok'] else 'FAIL'} item {i['item']} {i['name']}: {i['detail']}" for i in got["items"] if p == "c" or not i["ok"]]
    pending = actions.validation_pending(conn)
    lines.append("  the pause may be lifted: validation passed parts A and B" if pending is None else f"  the pause stays: {pending}")
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI

def _read_record(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise ValidateError(f"--restore-record {path}: {e}") from e
    if isinstance(doc, dict) and isinstance(doc.get("restore_record"), dict):     # setup's stdout: {"steps", "restore_record", "paused"}
        doc = doc["restore_record"]
    if not isinstance(doc, dict):
        raise ValidateError(f"--restore-record {path} is not a JSON object")
    return doc


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="afclaude validate", description="Post-restore validation of a restored install (phase 5d X6). "
                                 "`afclaude status` prints the stored result.")
    ap.add_argument("--part", choices=PARTS, help="a: items 1-5 (no login), b: items 6-8, c: item 9 (the first continue: not recorded automatically, only read here)")
    ap.add_argument("--json", action="store_true", help='print {"part", "ok", "items": [{"item", "name", "ok", "detail"}]}')
    ap.add_argument("--restore-record", metavar="PATH", help="the setup's restore record as JSON (or setup's whole stdout): must be "
                    "this database's own record")
    ap.add_argument("--resume-turn", action="store_true", help="part b, a rehearsal only: one real Haiku `--resume` turn per task-manager "
                    "(it adds to the transcript the real continue resumes: the real run never passes it)")
    ap.add_argument("--status", action="store_true", help="print the stored validation result and exit")
    args = ap.parse_args(argv)
    if not args.status and args.part is None:
        ap.error("--part is required (or --status)")
    conn = store.connect()
    try:
        if args.status:
            print(status_text(conn))
            return 0
        try:
            file_record = _read_record(args.restore_record) if args.restore_record else None
            items = run_part(conn, args.part, file_record=file_record, resume_turn=args.resume_turn)
        except ValidateError as e:
            print(f"afclaude validate: {e}", file=sys.stderr)
            return 2
        if args.part != "c":              # part c is the runner's record: reading it stores nothing
            try:
                record_part(conn, args.part, items)
            except (actions.Proposed, actions.Forbidden) as e:      # not the owner: nothing was recorded, nothing was validated (D-235)
                print(f"afclaude validate: the result was not recorded ({type(e).__name__}): {e}", file=sys.stderr)
                return 2
    finally:
        conn.close()
    print(json.dumps(report(args.part, items)) if args.json else render(args.part, items))
    return 0 if all(i.ok for i in items) else 1


if __name__ == "__main__":
    sys.exit(main())
