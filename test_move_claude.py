#!/usr/bin/env python3
"""Tests for the move file with the Claude part and its password (phase 5e step E2 of docs/phase5e_plan.md §3.2 and §5;
D-381, D-397, D-174, D-375, D-392, D-235): `create --move --with-claude` over fixture config dirs (the export's shared-mode
layout through its stub kit), the password envelope around the move file (round trip, wrong password, a changed or cut
file, no password), the password never in argv, the environment, a log, the audit row, the manifest or an alert, the Claude
part read after the fence, the selection's superset rule, a failure after the fence, the fence's destination words, and
the export's password option. Temp databases and directories; no Litestream (the undo history is left; the take path with
the real binary is test_move.Rehearsal); no process is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import io
import json
import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

import actions
import backup
import bundle_crypt
import export
import failstop
import move
import rollback
import store
import test_export as te

PW = "an-owner-chosen-pass-phrase"
PWB = PW.encode()


class ClaudeMove(te.SharedFixture):
    def setUp(self) -> None:
        super().setUp()
        near = mock.patch.object(rollback, "window_start_near", return_value=None)
        near.start()
        self.addCleanup(near.stop)
        self.alerts = mock.patch.object(failstop, "fail", return_value={"alerted": True})
        self.fail_mock = self.alerts.start()
        self.addCleanup(self.alerts.stop)
        self.addCleanup(store._FENCE_HELD.clear)
        self.stub = self.kit()
        self.pwfile = os.path.join(self.tmp, "move.pw")
        bundle_crypt.write_password_file(self.pwfile, PW)

    def opts(self, **kw: Any) -> move.ClaudeOpts:
        kw.setdefault("kit", self.stub)
        if "accept" not in kw and "confirmed" not in kw and "confirm" not in kw:
            kw["accept"] = self.digest()
        return move.ClaudeOpts(**kw)

    def digest(self) -> str:
        return self.sel_text()[1]

    def mv(self, claude: Any = "default", password: Any = PWB, **kw: Any) -> dict[str, Any]:
        kw.setdefault("alive", lambda name: False)
        kw.setdefault("wait", 2)
        kw.setdefault("actor", "cli")
        return move.move(self.out, self.db, "leave", claude=self.opts() if claude == "default" else claude, password=password, **kw)

    def meta(self, key: str) -> Any:
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else None
        finally:
            c.close()

    def audit(self, action: str) -> list[Any]:
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return c.execute("SELECT * FROM audit_log WHERE action=?", (action,)).fetchall()
        finally:
            c.close()

    def unchanged(self) -> None:
        """A refusal before the fence: no fence, nothing moved, no bundle, no leftover."""
        self.assertIsNone(store.fence_read(self.db))
        self.assertIsNone(self.meta("moved_at"))
        self.assertEqual([n for n in os.listdir(self.out)] if os.path.isdir(self.out) else [], [])

    def paused(self) -> bool:
        return bool(self.sql(lambda c: actions.get_setting(c, "automation_paused")))


class Roundtrip(ClaudeMove):
    def test_a_move_with_the_claude_part_is_one_encrypted_file_that_restores_with_the_password(self) -> None:
        res = self.mv()
        path = res["bundle"]
        self.assertTrue(path.endswith(".tar.gz.enc"), path)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertTrue(res["encrypted"])
        self.assertTrue(bundle_crypt.is_encrypted(path))
        m = res["manifest"]
        self.assertEqual((m["kind"], m["format_version"]), ("move", 3))
        self.assertTrue(m["claude"]["credentials"])
        self.assertIn("claude/config/.credentials.json", m["files"])
        self.assertNotIn(backup.GUIDE_MEMBER, m["files"])
        self.assertEqual(backup.verify(path, PWB)["kind"], "move")
        into, cl = os.path.join(self.tmp, "new-data"), os.path.join(self.tmp, "staged")
        r = backup.restore(path, into, password=PWB, claude_into=cl)
        self.assertTrue(r["paused"])
        self.assertTrue(os.path.isfile(os.path.join(into, "master.key")) or r["master_key"] is None)
        with open(os.path.join(cl, "config", "projects", export.encode_cwd(self.proj), te.SID_A + ".jsonl"), "rb") as fh:
            self.assertEqual(fh.read(), b"a")
        self.assertTrue(os.path.isfile(os.path.join(cl, "config", ".credentials.json")))
        self.assertFalse(os.path.exists(os.path.join(cl, "config", "projects", export.encode_cwd(self.proj), te.SID_F + ".jsonl")))
        self.assertEqual(self.meta("moved_bundle"), os.path.basename(path))

    def test_without_credentials_the_login_is_left_out_of_the_file(self) -> None:
        res = self.mv(claude=self.opts(credentials=False, accept=self.sel_text(credentials=False)[1]))
        self.assertFalse(res["manifest"]["claude"]["credentials"])
        self.assertNotIn("claude/config/.credentials.json", res["manifest"]["files"])
        backup.verify(res["bundle"], PWB)

    def test_a_bundle_with_a_claude_part_is_not_restored_without_claude_into(self) -> None:
        res = self.mv()
        into = os.path.join(self.tmp, "new-data")
        with self.assertRaisesRegex(backup.BackupError, "claude/ part"):
            backup.restore(res["bundle"], into, password=PWB)
        self.assertFalse(os.path.exists(os.path.join(into, "afclaude.db")))
        os.makedirs(os.path.join(self.tmp, "full"))
        with open(os.path.join(self.tmp, "full", "x"), "w") as fh:
            fh.write("x")
        with self.assertRaisesRegex(backup.BackupError, "not an empty directory"):
            backup.restore(res["bundle"], into, password=PWB, claude_into=os.path.join(self.tmp, "full"))

    def test_a_failed_restore_leaves_no_staged_claude_part(self) -> None:
        res = self.mv()
        into, cl = os.path.join(self.tmp, "new-data"), os.path.join(self.tmp, "staged")
        with mock.patch.object(rollback, "settle_runner", side_effect=backup.BackupError("boom")):
            with self.assertRaises(backup.BackupError):
                backup.restore(res["bundle"], into, password=PWB, claude_into=cl)
        self.assertFalse(os.path.exists(cl))

    def test_a_failed_restore_empties_an_existing_empty_staging_dir_and_the_dirs_are_private(self) -> None:
        res = self.mv()
        into, cl = os.path.join(self.tmp, "new-data"), os.path.join(self.tmp, "staged")
        os.makedirs(cl)
        with mock.patch.object(rollback, "settle_runner", side_effect=backup.BackupError("boom")):
            with self.assertRaises(backup.BackupError):
                backup.restore(res["bundle"], into, password=PWB, claude_into=cl)
        self.assertEqual(os.listdir(cl), [])                    # empty again, and still there
        ok = os.path.join(self.tmp, "n3")
        backup.restore(res["bundle"], ok, password=PWB, claude_into=cl)
        for d, _dirs, _files in os.walk(cl):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode) & 0o077, 0, d)

    def test_a_non_empty_staging_dir_is_refused_and_left_alone(self) -> None:
        res = self.mv()
        cl = os.path.join(self.tmp, "full2")
        te.put(os.path.join(cl, "mine"), "keep")
        with self.assertRaisesRegex(backup.BackupError, "not an empty directory"):
            backup.restore(res["bundle"], os.path.join(self.tmp, "nd"), password=PWB, claude_into=cl)
        self.assertEqual(os.listdir(cl), ["mine"])

    def test_the_cli_paths_take_the_password_from_a_file_and_never_from_the_command_line(self) -> None:
        res = self.mv()
        for argv in (["verify", res["bundle"], "--password-file", self.pwfile],):
            with mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(backup.main(argv), 0)
        into, cl = os.path.join(self.tmp, "n2"), os.path.join(self.tmp, "st2")
        with mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(backup.main(["restore", res["bundle"], "--into", into, "--password-file", self.pwfile, "--claude-into", cl]), 0)
        self.assertTrue(os.path.isfile(os.path.join(into, "afclaude.db")))
        # no terminal and no file: the error names the file option
        err = io.StringIO()
        with mock.patch("sys.stderr", new=err):
            self.assertEqual(backup.main(["verify", res["bundle"]]), 1)
        self.assertIn("--password-file", err.getvalue())

    def test_a_password_for_a_plain_bundle_is_refused_and_a_daily_bundle_cannot_have_one(self) -> None:
        plain = backup.create(os.path.join(self.tmp, "plain"), self.db)
        with self.assertRaisesRegex(backup.BackupError, "not password-protected"):
            backup.verify(plain["path"], PWB)
        with self.assertRaisesRegex(backup.BackupError, "daily bundle is not password-protected"):
            backup.create(os.path.join(self.tmp, "x"), self.db, password=PWB)
        self.assertEqual(backup.verify(plain["path"])["kind"], "backup")          # unchanged: a plain bundle needs none
        self.assertEqual(plain["manifest"]["format_version"], 2)
        self.assertNotIn("claude", plain["manifest"])


class PasswordRefusals(ClaudeMove):
    def test_no_password_no_move_with_the_claude_part_and_nothing_changes(self) -> None:
        with self.assertRaisesRegex(move.MoveError, "protected with a password"):
            self.mv(password=None)
        self.unchanged()
        self.assertFalse(self.paused())

    def test_a_short_password_is_refused_before_the_fence(self) -> None:
        with self.assertRaisesRegex(move.MoveError, "too short"):
            self.mv(password=b"short")
        self.unchanged()
        self.assertFalse(self.paused())
        with self.assertRaisesRegex(backup.BackupError, "too short"):          # and the bundle itself refuses one too
            backup.create(os.path.join(self.tmp, "o2"), self.db, kind="move", password=b"short")

    def test_a_wrong_password_a_changed_byte_and_a_cut_file_are_each_refused_with_their_message(self) -> None:
        path = self.mv()["bundle"]
        with open(path, "rb") as fh:
            blob = fh.read()
        for name, data, pw, regex in (
                ("wrong", blob, b"some other password", "wrong password"),
                ("flip", blob[:len(blob) // 2] + bytes([blob[len(blob) // 2] ^ 4]) + blob[len(blob) // 2 + 1:], PWB, "damaged at chunk"),
                ("cut", blob[:-30], PWB, "damaged at chunk|cut short"),
                ("cut-end", blob[:bundle_crypt.HEADER_LEN + 40], PWB, "cut")):
            bad = os.path.join(self.tmp, f"bad-{name}.tar.gz.enc")
            with open(bad, "wb") as fh:
                fh.write(data)
            with self.assertRaisesRegex(backup.BackupError, regex, msg=name):
                backup.verify(bad, pw)
        with self.assertRaisesRegex(backup.BackupError, "is password-protected: give its password"):
            backup.verify(path)

    def test_a_move_without_the_claude_part_is_format_2_but_still_password_protected(self) -> None:
        res = move.move(self.out, self.db, "leave", alive=lambda n: False, wait=2, actor="cli", password=PWB)
        self.assertTrue(res["bundle"].endswith(".tar.gz.enc"))
        self.assertTrue(res["encrypted"])
        self.assertEqual(res["manifest"]["format_version"], 2)
        self.assertNotIn("claude", res["manifest"])
        self.assertEqual(backup.verify(res["bundle"], PWB)["kind"], "move")
        self.assertIn("holds AFClaude's own data only", res["note"])

    def test_no_move_of_any_kind_without_a_password_and_nothing_changes(self) -> None:
        with self.assertRaisesRegex(move.MoveError, "protected with a password"):
            move.move(self.out, self.db, "leave", alive=lambda n: False, wait=2, actor="cli")
        self.unchanged()
        self.assertFalse(self.paused())
        with self.assertRaisesRegex(backup.BackupError, "move file is protected with a password"):      # the backstop
            backup.create(os.path.join(self.tmp, "o3"), self.db, kind="move")
        err = io.StringIO()
        argv = ["create", "--move", "--out", self.out, "--db", self.db, "--undo-history", "leave"]
        with mock.patch("sys.stderr", new=err), mock.patch("sys.stdin", new=mock.Mock(isatty=lambda: False)):
            self.assertEqual(move.main(argv), 1)
        self.assertIn("--password-file", err.getvalue())
        self.unchanged()
        plan = move.plan(self.out, self.db, "leave")                          # a dry run needs none
        self.assertTrue(plan["dry_run"])

    def test_a_confirmed_selection_file_with_a_bad_digest_or_shape_is_refused_before_the_fence(self) -> None:
        good = SupersetRule.summary(self)           # type: ignore[arg-type]
        for name, bad in (("number", {**good, "digest": 12345}), ("short", {**good, "digest": "abc"}),
                          ("list", {**good, "digest": ["0" * 16]}), ("no sessions", {k: v for k, v in good.items() if k != "sessions"}),
                          ("mode", {**good, "mode": 7}), ("foreign", {**good, "foreign": []})):
            with self.assertRaises(move.MoveError, msg=name):
                self.mv(claude=self.opts(confirmed=bad, accept=None))
            self.unchanged()

    def test_a_new_file_in_a_carried_session_after_the_look_does_not_fail_the_move(self) -> None:
        extra = os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), te.SID_A, "subagents", "agent-late.jsonl")
        real = self.stub.listing
        calls = {"n": 0}

        def listing(scope: Any, prefixes: Any = ()) -> Any:
            if scope.kind == "config":
                calls["n"] += 1
                if calls["n"] == 2:                    # the read after the fence: a subagent file of a carried session appeared
                    te.put(extra, "late")
            return real(scope, prefixes)
        self.stub.listing = listing      # type: ignore[method-assign]
        res = self.mv()
        self.assertEqual(res["selection"]["rule"], "digest")
        self.assertIn(f"claude/config/projects/{export.encode_cwd(self.proj)}/{te.SID_A}/subagents/agent-late.jsonl", res["manifest"]["files"])

    def test_a_killed_moves_plain_staging_directories_are_swept_at_the_next_move(self) -> None:
        iid = self.meta("install_id")

        def staging(name: str, install_id: Any = iid, purpose: str = "move", marker: bool = True, mode: int = 0o700) -> None:
            te.put(os.path.join(self.out, name, "config", ".credentials.json"), "LOGIN")
            if marker:
                backup.mark_staging(os.path.join(self.out, name), install_id, purpose)
            os.chmod(os.path.join(self.out, name), mode)
        staging(".backup-claude-abcd1234")                       # this move's: swept
        staging(".backup-wxyz9876")                              # the database copy of a killed move create: swept
        staging(".backup-photos", marker=False)                  # a user's look-alike: stays
        staging(".backup-abcdefgh", marker=False)                # the exact pattern but no marker: stays
        staging(".backup-export-abcd1234", purpose="export")     # an export's staging (the pattern does not match): stays
        staging(".backup-claude-qqqq1111", purpose="export")     # right pattern, another purpose: stays
        staging(".backup-claude-rrrr2222", install_id="0" * 32)  # another install's: stays
        staging(".backup-claude-ssss3333", mode=0o755)           # not private: stays
        te.put(os.path.join(self.out, "keep-me.txt"), "x")
        res = self.mv()
        self.assertEqual(res["swept"], [".backup-claude-abcd1234", ".backup-wxyz9876"])
        self.assertEqual(sorted(os.listdir(self.out)), sorted([
            "keep-me.txt", os.path.basename(res["bundle"]), ".backup-photos", ".backup-abcdefgh", ".backup-export-abcd1234",
            ".backup-claude-qqqq1111", ".backup-claude-rrrr2222", ".backup-claude-ssss3333"]))
        self.assertTrue(os.path.isfile(os.path.join(self.out, ".backup-photos", "config", ".credentials.json")))


class NeverLeaks(ClaudeMove):
    def test_the_password_is_in_no_argv_env_log_audit_row_manifest_result_or_alert(self) -> None:
        secret = "Zq9-never-print-this-secret-7"
        os.remove(self.pwfile)
        bundle_crypt.write_password_file(self.pwfile, secret)
        logs = io.StringIO()
        out = io.StringIO()
        argv = ["create", "--move", "--out", self.out, "--db", self.db, "--undo-history", "leave", "--with-claude",
                "--password-file", self.pwfile, "--no-session-check", "--wait", "2"]
        with mock.patch.object(export, "BridgeKit", return_value=self.stub), mock.patch("sys.stdout", new=out), \
                mock.patch("sys.stderr", new=logs), mock.patch.object(sys, "argv", ["backup.py", *argv]), \
                mock.patch.object(driven_alive(), "tmux_alive", return_value=False), \
                mock.patch("sys.stdin", new=mock.Mock(isatty=lambda: False)):
            rc = move.main(argv[:])
        self.assertEqual(rc, 1, logs.getvalue())      # no terminal: the selection must be confirmed first, nothing was changed
        self.assertIn("--accept-selection", logs.getvalue())
        argv += ["--accept-selection", self.digest()]
        out, logs = io.StringIO(), io.StringIO()
        with mock.patch.object(export, "BridgeKit", return_value=self.stub), mock.patch("sys.stdout", new=out), \
                mock.patch("sys.stderr", new=logs), mock.patch.object(driven_alive(), "tmux_alive", return_value=False):
            rc = move.main(argv)
        self.assertEqual(rc, 0, logs.getvalue())
        printed = out.getvalue()
        result = json.loads(printed)
        self.assertTrue(result["encrypted"])
        haystacks = {"stdout": printed, "stderr": logs.getvalue(), "argv": " ".join(argv), "env": " ".join(os.environ.values()),
                     "manifest": json.dumps(result["manifest"]), "audit": json.dumps(self.audit("install.moved"), default=str)
                     + json.dumps([tuple(r) for r in self.audit("setting.set")], default=str),
                     "alerts": json.dumps(self.fail_mock.call_args_list, default=str)}
        for name, text in haystacks.items():
            self.assertNotIn(secret, text, name)
        with open(result["bundle"], "rb") as fh:
            self.assertNotIn(secret.encode(), fh.read())
        self.assertEqual(backup.verify(result["bundle"], secret.encode())["kind"], "move")

    def test_an_alert_for_a_failure_after_the_fence_does_not_carry_the_password(self) -> None:
        with mock.patch.object(backup, "create", side_effect=backup.BackupError("disk full")):
            with self.assertRaises(backup.BackupError):
                self.mv()
        self.assertTrue(self.fail_mock.called)
        self.assertNotIn(PW, json.dumps(self.fail_mock.call_args_list, default=str))


def driven_alive() -> Any:
    import driven
    return driven


class AfterTheFence(ClaudeMove):
    def test_the_claude_part_is_read_after_the_fence_and_holds_what_was_written_before_it(self) -> None:
        seen: list[Any] = []
        real = self.stub.fetch

        def fetch(scope: Any, paths: Any, dest: str) -> Any:
            f = store.fence_read(self.db)
            seen.append((scope.kind, None if f is None else (f["kind"], f["phase"])))
            return real(scope, paths, dest)
        self.stub.fetch = fetch      # type: ignore[method-assign]
        transcript = os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), te.SID_A + ".jsonl")

        wrote: list[int] = []

        def alive(name: str) -> bool:
            if not wrote:
                wrote.append(1)
                with open(transcript, "ab") as fh:       # the last line a session wrote before the move (the check before the fence)
                    fh.write(b"-written-before-the-fence")
            return False
        res = self.mv(alive=alive)
        # the first fetch is the pre-fence look's .claude.json (no fence yet); every later one is under the move fence
        self.assertEqual(seen[0], ("json", None))
        self.assertTrue(all(k == ("move", "archived") for _s, k in seen[1:]), seen)
        self.assertGreater(len(seen), 2)
        cl = os.path.join(self.tmp, "st")
        backup.restore(res["bundle"], os.path.join(self.tmp, "nd"), password=PWB, claude_into=cl)
        with open(os.path.join(cl, "config", "projects", export.encode_cwd(self.proj), te.SID_A + ".jsonl"), "rb") as fh:
            self.assertEqual(fh.read(), b"a-written-before-the-fence")

    def test_the_audit_row_names_both_selection_digests_and_how_the_second_passed(self) -> None:
        d = self.digest()
        res = self.mv()
        text = json.dumps(self.audit("install.moved")[0], default=str).replace("\\", "")
        self.assertEqual(text.count(d), 2, text)           # the confirmed and the carried digest
        self.assertIn('"rule": "digest"', text)
        self.assertEqual(res["selection"]["confirmed"], d)
        self.assertEqual(res["selection"]["current"], d)
        self.assertEqual(res["selection"]["rule"], "digest")

    def test_a_selection_that_changes_between_the_look_and_the_read_fails_the_move_and_ends_the_fence(self) -> None:
        extra = os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), "55555555-0000-4000-8000-0000000000aa.jsonl")
        real = self.stub.listing
        calls = {"n": 0}

        def listing(scope: Any, prefixes: Any = ()) -> Any:
            if scope.kind == "config":
                calls["n"] += 1
                if calls["n"] == 2:                    # the read after the fence: a new transcript appeared meanwhile
                    te.put(extra, "new")
                    self.sql(lambda c: store.upsert_driven_session(c, "55555555-0000-4000-8000-0000000000aa", kind="request",
                                                                  tmux="x", config_dir="default", cwd=self.proj))
            return real(scope, prefixes)
        self.stub.listing = listing      # type: ignore[method-assign]
        with self.assertRaisesRegex(export.ExportError, "not AFClaude's appeared"):
            self.mv()
        self.assertIsNone(store.fence_read(self.db))           # ended: no bundle existed
        self.assertIsNone(self.meta("moved_at"))
        self.assertTrue(self.paused())
        self.assertEqual([n for n in os.listdir(self.out)], [])      # no partial, no staging directory
        self.assertTrue(self.fail_mock.called)

    def test_the_fence_names_the_destination_on_this_host(self) -> None:
        dest = "/srv/afclaude-new/data"
        seen: list[str] = []
        real = self.stub.fetch

        def fetch(scope: Any, paths: Any, dest_: str) -> Any:
            f = store.fence_read(self.db)
            if f is not None:
                seen.append(store.fence_message(f))
            return real(scope, paths, dest_)
        self.stub.fetch = fetch      # type: ignore[method-assign]
        self.mv(destination=dest)
        self.assertTrue(any(f"moved to {dest} on this host" in m for m in seen) or any(f"being moved to {dest} on this host" in m for m in seen), seen)
        msg = store.fence_message(store.fence_read(self.db) or {})
        self.assertIn(f"this install moved to {dest} on this host on ", msg)
        self.assertIn("read-only for good", msg)
        self.assertIn("work on the new install", msg)
        self.assertIn("to another server", store.fence_message({"kind": "move", "phase": "moved", "since": "t"}))
        self.assertIn("work on the new server", store.fence_message({"kind": "move", "phase": "moved", "since": "t"}))
        with self.assertRaises(ValueError):
            store.fence_acquire(self.db, "x", kind="move", destination="two\nlines")


class SupersetRule(ClaudeMove):
    def summary(self) -> dict[str, Any]:
        return json.loads(json.dumps(move._look_at_claude(move.ClaudeOpts(kit=self.stub, accept=self.digest()), self.db, True)["summary"]))

    def test_a_new_session_of_a_confirmed_kind_in_a_confirmed_dir_passes_and_both_digests_differ(self) -> None:
        confirmed = self.summary()
        sid = "55555555-0000-4000-8000-0000000000bb"
        te.put(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), sid + ".jsonl"), "newer")
        self.sql(lambda c: store.upsert_driven_session(c, sid, kind="review", tmux="x", config_dir="default", cwd=self.proj))
        res = self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.assertEqual(res["selection"]["rule"], "superset")
        self.assertEqual(res["selection"]["confirmed"], confirmed["digest"])
        self.assertNotEqual(res["selection"]["current"], confirmed["digest"])
        self.assertIn(f"claude/config/projects/{export.encode_cwd(self.proj)}/{sid}.jsonl", res["manifest"]["files"])

    def test_a_new_project_dir_stops_before_the_fence_and_asks(self) -> None:
        confirmed = self.summary()
        sid = "55555555-0000-4000-8000-0000000000cc"
        other = os.path.join(self.root, "work", "other-project")
        te.put(os.path.join(self.cdir, "projects", export.encode_cwd(other), sid + ".jsonl"), "x")
        self.sql(lambda c: store.upsert_driven_session(c, sid, kind="review", tmux="x", config_dir="default", cwd=other))
        with self.assertRaisesRegex(move.MoveError, "project dir .* which was not confirmed|new project dirs"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.unchanged()
        self.assertFalse(self.paused())

    def test_a_foreign_session_that_appeared_a_missing_confirmed_session_and_a_new_kind_are_refused(self) -> None:
        confirmed = self.summary()
        te.put(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), "66666666-0000-4000-8000-000000000066.jsonl"), "STRANGER")
        with self.assertRaisesRegex(move.MoveError, "not AFClaude's appeared"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.unchanged()
        os.remove(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), "66666666-0000-4000-8000-000000000066.jsonl"))
        os.remove(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), te.SID_A + ".jsonl"))
        with self.assertRaisesRegex(move.MoveError, "missing, changed or no longer carried"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        # a kind nobody confirmed (checked on the summaries: every AFClaude kind is in the fixture)
        trimmed = json.loads(json.dumps(confirmed))
        trimmed["sessions"] = [s for s in trimmed["sessions"] if s["kind"] != "request"]
        now = json.loads(json.dumps(confirmed))
        self.assertTrue(any("kind 'request'" in p for p in export.compare_selection(trimmed, now)))
        self.assertEqual(export.compare_selection(confirmed, confirmed), [])
        changed = json.loads(json.dumps(confirmed))
        changed["extras"] = changed["extras"] + ["claude/config/hooks/new.sh"]
        self.assertTrue(export.compare_selection(confirmed, changed))
        changed = json.loads(json.dumps(confirmed))
        changed["credentials"] = False
        self.assertTrue(any("credentials" in p for p in export.compare_selection(confirmed, changed)))
        with self.assertRaises(export.ExportError):
            export.compare_selection({"nonsense": 1}, now)
        with self.assertRaisesRegex(export.ExportError, "links"):                  # a list confirmed without them
            export.check_summary({k: v for k, v in confirmed.items() if k != "links"})

    def link(self, sid: str, name: str, target: str) -> str:
        """A link in that session's subagents dir of AFClaude's project dir -> its member path."""
        rel = f"projects/{export.encode_cwd(self.proj)}/{sid}/subagents/{name}"
        path = os.path.join(self.cdir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.lexists(path):
            os.remove(path)
        os.symlink(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), target), path)
        return rel

    def test_a_link_that_changed_after_the_confirmation_stops_before_the_fence(self) -> None:
        link = self.link(te.SID_A, "agent-9.jsonl", f"{te.SID_A}/subagents/agent-1.jsonl")
        confirmed, digest = self.summary(), self.digest()
        self.assertEqual(confirmed["links"], {link: link.replace("agent-9", "agent-1")})
        self.link(te.SID_A, "agent-9.jsonl", f"{te.SID_F}.jsonl")                # now another session's transcript (the owner's)
        self.assertNotEqual(self.digest(), digest)
        with self.assertRaisesRegex(move.MoveError, "changed since it was confirmed"):
            self.mv(claude=self.opts(accept=digest))
        with self.assertRaisesRegex(move.MoveError, "confirmed link .*agent-9.jsonl is gone or resolves to another file"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        os.remove(os.path.join(self.cdir, link))
        with self.assertRaisesRegex(move.MoveError, "confirmed link .*agent-9.jsonl is gone"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.unchanged()

    def test_a_new_link_passes_only_to_a_file_that_is_carried_anyway(self) -> None:
        confirmed = self.summary()
        sid = "55555555-0000-4000-8000-0000000000dd"
        te.put(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), sid + ".jsonl"), "after a /clear")
        self.sql(lambda c: store.upsert_driven_session(c, sid, kind="review", tmux="x", config_dir="default", cwd=self.proj))
        self.link(sid, "agent-9.jsonl", f"{te.SID_F}.jsonl")
        with self.assertRaisesRegex(move.MoveError, "new link .*agent-9.jsonl brings .*, which is not carried"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.unchanged()
        link = self.link(sid, "agent-9.jsonl", f"{te.SID_A}/subagents/agent-1.jsonl")   # as Claude Code links after a /clear
        res = self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.assertEqual(res["selection"]["rule"], "superset")
        self.assertIn(f"claude/config/{link}", res["manifest"]["files"])

    def test_a_digest_that_does_not_match_stops_before_the_fence(self) -> None:
        with self.assertRaisesRegex(move.MoveError, "changed since it was confirmed"):
            self.mv(claude=self.opts(accept="0" * 16))
        self.unchanged()

    def test_no_confirmation_at_all_stops_before_the_fence_and_shows_the_list_and_the_digest(self) -> None:
        with self.assertRaisesRegex(move.MoveError, "owner confirms the selection first") as cm:
            self.mv(claude=move.ClaudeOpts(kit=self.stub))
        self.assertIn(self.digest(), str(cm.exception))
        self.unchanged()
        ok = self.mv(claude=move.ClaudeOpts(kit=self.stub, confirm=lambda text: "digest" in text))
        self.assertEqual(ok["selection"]["rule"], "prompt")

    def test_the_dry_run_prints_the_summary_the_confirmation_file_needs_and_changes_nothing(self) -> None:
        plan = move.plan(self.out, self.db, "leave", claude=move.ClaudeOpts(kit=self.stub))
        self.assertEqual(plan["claude"]["mode"], "shared")
        self.assertIsNone(plan["claude"]["how"])
        self.assertEqual(plan["claude"]["summary"]["digest"], self.digest())
        self.assertIn("password envelope", " ".join(plan["steps"]))
        self.assertIn("password envelope", plan["note"])
        self.unchanged()
        self.assertEqual(export.compare_selection(plan["claude"]["summary"], plan["claude"]["summary"]), [])
        json.dumps(plan)             # printable as the CLI does

    def test_the_kit_failing_before_the_fence_is_a_refusal_that_changes_nothing(self) -> None:
        kit = mock.Mock(spec=export.Kit)
        kit.check.side_effect = export.KitUnavailable(export.KIT_MISSING)
        with self.assertRaisesRegex(move.MoveError, "kit command not available"):
            self.mv(claude=move.ClaudeOpts(kit=kit, accept="x"))
        self.unchanged()


DAY = 86400
NOW = 1_800_000_000.0
GONE, KEPT = "77777777-0000-4000-8000-000000000001", "77777777-0000-4000-8000-000000000002"


class CleanupRule(unittest.TestCase):
    """compare_selection with a Cleanup, on summaries: which gone transcripts Claude Code's own cleanup explains."""

    def summaries(self, last_write: Any = NOW - 40 * DAY) -> tuple[dict[str, Any], dict[str, Any]]:
        def one(sid: str, pdir: str, at: Any) -> dict[str, Any]:
            return {"session_id": sid, "kind": "review", "included": True, "project_dir": pdir, "last_write": at}
        link = f"projects/P/{GONE}/subagents/agent-9.jsonl"
        old = {"mode": "shared", "credentials": True, "project_dirs": ["P", "R"], "memory_dirs": ["P"], "extras": ["e"],
               "foreign": {}, "links": {link: "projects/P/x.jsonl"},
               "sessions": [one(GONE, "R", None if last_write is None else int(last_write)), one(KEPT, "P", int(NOW))]}
        new = json.loads(json.dumps(old))
        new["sessions"][0].update(project_dir=None, last_write=None)
        new.update(project_dirs=["P"], links={})
        return old, new

    def evidence(self, days: Any = 30, why: str = "", swept: Any = NOW, survivor: Any = None, left: Any = None,
                 managers: Any = (), **known: Any) -> export.Cleanup:
        return export.Cleanup(days, why, {GONE: v for v in known.values()}, NOW, swept, survivor, left or {}, set(managers))

    def test_table(self) -> None:
        old_enough = NOW - 40 * DAY
        # (name, the summary's last_write, the DB's, the period, accepted)
        cases: list[tuple[str, Any, dict[str, Any], Any, bool]] = [
            ("the summary's time is old enough", old_enough, {}, 30, True),
            ("a summary without the time, the DB's is old enough", None, {"db": old_enough}, 30, True),
            ("exactly the period ago", NOW - 30 * DAY, {}, 30, True),
            ("a second too young", NOW - 30 * DAY + 1, {}, 30, False),
            ("a longer period", old_enough, {}, 90, False),
            ("a shorter period", NOW - 3 * DAY, {}, 2, True),
            ("the DB saw a later write than the summary", old_enough, {"db": NOW - DAY}, 30, False),
            ("the summary's time is later than the DB's", NOW - DAY, {"db": old_enough}, 30, False),
            ("no time is known at all", None, {}, 30, False),
            ("the DB's time can't be read", old_enough, {"db": None}, 30, False),
            ("the setting can't be read", old_enough, {}, None, False),
        ]
        for name, at, db, days, ok in cases:
            with self.subTest(name):
                old, new = self.summaries(at)
                ev = self.evidence(days, "unreadable setting" if days is None else "", **db)
                removed = export.removed_by_cleanup(old, new, ev)[0]
                problems = export.compare_selection(old, new, ev)
                self.assertEqual(removed, [GONE] if ok else [])
                if ok:
                    self.assertEqual(problems, [])           # with its link and its project dir
                else:
                    text = "; ".join(problems)
                    for want in (f"confirmed session {GONE} is missing", "confirmed link", "project dirs are missing"):
                        self.assertIn(want, text)

    def test_without_a_cleanup_that_explains_it_an_old_one_stays_a_problem(self) -> None:
        """Its age alone is no proof: the cleanup must have run since it was old enough, and have worked."""
        for name, kw, want in (
                ("no cleanup ran at all", {"swept": None}, "no sign that Claude Code's cleanup ran"),
                ("the last cleanup came before it was old enough", {"swept": NOW - 11 * DAY}, "29.0 days before Claude Code's last cleanup"),
                ("the cleanup keeps older ones too (off, or a longer period set elsewhere)", {"survivor": "projects/P/z.jsonl"},
                 "did not remove what is older than 30 days: projects/P/z.jsonl"),
                ("a part of it is still there", {"left": {GONE: f"projects/P/{GONE}.jsonl.bak"}}, "not all of it is gone"),
                ("a task-manager's", {"managers": [GONE]}, "a project's task-manager")):
            with self.subTest(name):
                old, new = self.summaries()
                ev = self.evidence(**kw)
                self.assertEqual(export.removed_by_cleanup(old, new, ev)[0], [])
                self.assertIn(want, "; ".join(export.compare_selection(old, new, ev)))
        old, new = self.summaries()
        self.assertEqual(export.removed_by_cleanup(old, new, self.evidence(swept=NOW - 10 * DAY))[0], [GONE])
        old, new = self.summaries(NOW - 20 * DAY)                                   # a clock that ran ahead when it was cleaned
        self.assertEqual(export.removed_by_cleanup(old, new, self.evidence(swept=NOW + 20 * DAY))[0], [])

    def test_the_traces_of_a_cleanup_in_the_listing(self) -> None:
        def at(path: str, days: float, kind: str = "f", size: int = 1) -> export.Entry:
            return export.Entry(path, kind, size, int(NOW - days * DAY))
        other = f"projects/P/{KEPT}.jsonl"
        for name, entries, want in (
                ("nothing", [], (None, None, {})),
                ("the mark", [at(".last-cleanup", 1), at(other, 5)], (NOW - DAY, None, {})),
                ("a mark that is a link", [at(".last-cleanup", 1, "l")], (None, None, {})),
                ("one that should be gone", [at(".last-cleanup", 1), at(other, 33)], (NOW - DAY, other, {})),
                ("an empty one is left by the cleanup", [at(".last-cleanup", 1), at(other, 33, size=0)], (NOW - DAY, None, {})),
                ("less than the slack", [at(".last-cleanup", 1), at(other, 31.5)], (NOW - DAY, None, {})),
                ("moved inside projects/", [at(f"projects/P/old/{GONE}.jsonl", 40)], (None, None, {GONE: f"projects/P/old/{GONE}.jsonl"})),
                ("its other files are not under projects/", [at(f"file-history/{GONE}/a", 40)], (None, None, {}))):
            with self.subTest(name):
                self.assertEqual(export.cleanup_traces(export.Listing("/c", entries), 30, [GONE]), want)

    def test_everything_else_stays_a_problem(self) -> None:
        def present_not_carried(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["sessions"][0].update(project_dir="R", included=False)

        def gone_not_carried(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["sessions"][0]["included"] = False

        def kind(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["sessions"][0]["kind"] = "own"

        def folder(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["sessions"][0]["project_dir"] = "P"

        def unlisted(o: dict[str, Any], n: dict[str, Any]) -> None:
            del n["sessions"][0]

        def other_link(o: dict[str, Any], n: dict[str, Any]) -> None:
            o["links"][f"projects/P/{KEPT}/subagents/agent-9.jsonl"] = "projects/P/x.jsonl"

        def moved_link(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["links"] = {link: "projects/P/y.jsonl" for link in o["links"]}

        def memory_dir(o: dict[str, Any], n: dict[str, Any]) -> None:
            o["memory_dirs"] = ["P", "R"]

        def dir_with_another(o: dict[str, Any], n: dict[str, Any]) -> None:
            o["sessions"][1]["project_dir"] = "R"          # R also held a session that is still there

        def extra(o: dict[str, Any], n: dict[str, Any]) -> None:
            n["extras"] = []

        for change, want in ((present_not_carried, "missing, changed or no longer carried"),
                             (gone_not_carried, "missing, changed or no longer carried"),
                             (kind, "missing, changed or no longer carried"), (folder, "missing, changed"),
                             (unlisted, "missing, changed"), (other_link, f"{KEPT}/subagents/agent-9.jsonl is gone"),
                             (moved_link, "resolves to another file"), (memory_dir, "memory dirs are missing"),
                             (dir_with_another, "project dirs are missing"), (extra, "root files are missing")):
            with self.subTest(change.__name__):
                old, new = self.summaries()
                change(old, new)
                problems = export.compare_selection(old, new, self.evidence())
                self.assertIn(want, "; ".join(problems))
        old, new = self.summaries()
        self.assertTrue(export.compare_selection(old, new))                        # without evidence nothing is excused

    def test_a_summary_time_that_is_no_number_is_refused(self) -> None:
        old, _new = self.summaries()
        old.update(digest="0" * 16)
        export.check_summary(old)
        for bad in ("2026-01-01", True, 1.5):
            with self.subTest(bad=bad):
                old["sessions"][0]["last_write"] = bad
                with self.assertRaisesRegex(export.ExportError, "last_write"):
                    export.check_summary(old)


class RemovedByCleanup(ClaudeMove):
    """The move with a confirmed transcript that is gone since (5e §3.2)."""

    def setUp(self) -> None:
        super().setUp()
        te.put(os.path.join(self.transcript()[:-len(".jsonl")], "subagents", "agent-1.jsonl"), "o-sub")
        self.swept(0)

    def swept(self, days_ago: float) -> None:
        """Claude Code's mark of its last cleanup."""
        mark, at = os.path.join(self.cdir, ".last-cleanup"), time.time() - days_ago * DAY
        te.put(mark, "x")
        os.utime(mark, (at, at))

    def transcript(self, sid: str = te.SID_O) -> str:
        return os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), sid + ".jsonl")

    def confirmed(self, age_days: float) -> dict[str, Any]:
        at = time.time() - age_days * DAY
        os.utime(self.transcript(), (at, at))
        return json.loads(json.dumps(move._look_at_claude(move.ClaudeOpts(kit=self.stub, accept=self.digest()), self.db, True)["summary"]))

    def clean_up(self) -> None:
        """What Claude Code's cleanup deletes: the transcript and the session's own folder."""
        os.remove(self.transcript())
        shutil.rmtree(self.transcript()[:-len(".jsonl")])

    def row(self, age_days: float) -> None:
        at = store.iso(datetime.fromtimestamp(time.time() - age_days * DAY, timezone.utc))
        self.sql(lambda c: store.upsert_session(c, te.SID_O, updated_at=at, last_activity=at))

    def look(self, confirmed: dict[str, Any]) -> dict[str, Any]:
        return move._look_at_claude(move.ClaudeOpts(kit=self.stub, confirmed=confirmed), self.db, True)

    def test_an_old_one_passes_the_move_and_is_named_in_the_plan_the_result_and_the_audit_row(self) -> None:
        confirmed = self.confirmed(31)
        self.assertEqual({s["session_id"]: s["last_write"] for s in confirmed["sessions"]}[te.SID_O],
                         int(os.stat(self.transcript()).st_mtime))
        self.clean_up()
        note = f"removed by Claude's own cleanup since: 1 ({te.SID_O})"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            plan = move.plan(self.out, self.db, "leave", claude=move.ClaudeOpts(kit=self.stub, confirmed=confirmed))
        self.assertIn(note, plan["claude"]["how"])
        self.assertEqual(plan["claude"]["removed_by_cleanup"], [te.SID_O])
        self.assertIn(note, err.getvalue())
        res = self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.assertEqual(res["selection"]["removed_by_cleanup"], te.SID_O)
        self.assertIn(te.SID_O, str(tuple(self.audit("install.moved")[0])))

    def test_a_list_without_the_time_takes_it_from_the_db_and_keeps_its_digest(self) -> None:
        confirmed = self.confirmed(0)
        for s in confirmed["sessions"]:
            del s["last_write"]                                  # a list made before the field
        self.clean_up()
        with self.assertRaisesRegex(move.MoveError, "no time of its last write is known"):
            self.look(confirmed)
        self.row(5)
        with self.assertRaisesRegex(move.MoveError, "last written 5.0 days before Claude Code's last cleanup, which removes only after 30"):
            self.look(confirmed)
        self.row(31)
        looked = self.look(confirmed)
        self.assertEqual((looked["removed_by_cleanup"], looked["confirmed"]), ([te.SID_O], confirmed["digest"]))

    def test_the_period_comes_from_the_config_dirs_settings(self) -> None:
        confirmed = self.confirmed(31)
        self.clean_up()
        settings = os.path.join(self.cdir, "settings.json")
        te.put(settings, '{"cleanupPeriodDays": 10}')
        self.assertEqual(self.look(confirmed)["removed_by_cleanup"], [te.SID_O])
        for text, want in (('{"cleanupPeriodDays": 60}', "removes only after 60"), ("not json", "can't be read"),
                           ("[]", "can't be read"), ('{"cleanupPeriodDays": 0}', "not a whole number"),
                           ('{"cleanupPeriodDays": "5"}', "not a whole number"), ('{"cleanupPeriodDays": true}', "not a whole number")):
            with self.subTest(text):
                te.put(settings, text)
                with self.assertRaisesRegex(move.MoveError, want):
                    self.look(confirmed)
        self.unchanged()

    def test_the_transcript_of_a_session_that_is_there_is_checked_as_before(self) -> None:
        confirmed = self.confirmed(31)
        te.put(os.path.join(self.cdir, "settings.json"), "not json")          # only read when something is to be explained
        self.assertEqual(self.look(confirmed)["removed_by_cleanup"], [])

    def test_one_deleted_by_hand_is_told_from_the_cleanups(self) -> None:
        confirmed = self.confirmed(31)
        self.clean_up()
        self.swept(2)
        with self.assertRaisesRegex(move.MoveError, "29.0 days before Claude Code's last cleanup"):
            self.look(confirmed)
        os.remove(os.path.join(self.cdir, ".last-cleanup"))
        with self.assertRaisesRegex(move.MoveError, "no sign that Claude Code's cleanup ran"):
            self.look(confirmed)
        self.swept(0)
        te.put(self.transcript() + ".bak", "moved aside")
        with self.assertRaisesRegex(move.MoveError, "not all of it is gone"):
            self.look(confirmed)
        os.remove(self.transcript() + ".bak")
        old = self.transcript(te.SID_F)                                  # the owner's, in the same dir: a cleanup would have taken it
        os.utime(old, (time.time() - 50 * DAY,) * 2)
        with self.assertRaisesRegex(move.MoveError, "did not remove what is older than 30 days"):
            self.look(confirmed)
        self.unchanged()

    def test_a_task_managers_transcript_is_never_excused(self) -> None:
        self.sql(lambda c: c.execute("UPDATE projects SET manager_session=? WHERE manager_session=?", (te.SID_O, te.SID_A)))
        confirmed = self.confirmed(31)
        self.clean_up()
        with self.assertRaisesRegex(move.MoveError, "a project's task-manager"):
            self.look(confirmed)

    def test_a_cleanup_between_the_listing_and_the_copy_fails_the_move_and_ends_the_fence(self) -> None:
        confirmed = self.confirmed(31)
        orig = self.stub.fetch

        def fetch(scope: Any, paths: Any, dest: str) -> Any:
            if any(p.endswith(f"{te.SID_O}.jsonl") for p in paths):
                self.clean_up()
                raise export.ExportError("the kit denies a file that vanished")
            return orig(scope, paths, dest)
        with mock.patch.object(self.stub, "fetch", fetch), self.assertRaisesRegex(export.ExportError, "vanished"):
            self.mv(claude=self.opts(confirmed=confirmed, accept=None))
        self.assertIsNone(store.fence_read(self.db))
        self.assertIsNone(self.meta("moved_at"))
        self.assertEqual(os.listdir(self.out), [])
        self.assertEqual(self.look(confirmed)["removed_by_cleanup"], [te.SID_O])      # run again: it passes, named

    def test_a_link_from_a_surviving_session_into_a_removed_one_stops_the_export_before_the_comparison(self) -> None:
        """D-420: a dangling link stops, also when Claude Code's own cleanup took what it points at."""
        target = os.path.join(self.transcript()[:-len(".jsonl")], "subagents", "agent-1.jsonl")
        link = os.path.join(self.transcript(te.SID_A)[:-len(".jsonl")], "subagents", "agent-9.jsonl")
        os.symlink(target, link)
        confirmed = self.confirmed(31)
        self.assertEqual(len(confirmed["links"]), 1)
        self.clean_up()
        with self.assertRaisesRegex(move.MoveError, "(?s)can't be read.*agent-9.jsonl"):
            self.look(confirmed)
        self.unchanged()


class RehearsalFile(ClaudeMove):
    """`create --with-claude` without --move (5e E6): the rehearsal's move file of a running install, never with a login; a
    list confirmed with one is compared with the login set aside."""

    def confirmed(self) -> str:
        """The dry run's summary of a list confirmed WITH the login, as the owner's selection file."""
        summary = move._look_at_claude(move.ClaudeOpts(kit=self.stub), self.db, True)["summary"]
        self.assertTrue(summary["credentials"])
        path = os.path.join(self.tmp, "sel.json")
        with open(path, "w") as fh:
            json.dump(summary, fh)
        return path

    def create(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = ["create", "--out", self.out, "--db", self.db, "--with-claude", "--password-file", self.pwfile, *extra]
        with mock.patch.object(export, "BridgeKit", return_value=self.stub), mock.patch("sys.stdout", out), \
                mock.patch("sys.stderr", err):
            return backup.main(argv), out.getvalue(), err.getvalue()

    def test_a_selection_confirmed_with_the_login_passes_and_the_file_holds_none(self) -> None:
        audit = len(self.sql(lambda c: c.execute("SELECT * FROM audit_log").fetchall()))
        for pick in (["--confirmed-selection", self.confirmed()], ["--accept-selection", self.digest()],
                     ["--accept-selection", self.sel_text(credentials=False)[1]]):
            with self.subTest(pick=pick[0]):
                rc, out, err = self.create("--no-credentials", *pick)
                self.assertEqual(rc, 0, err)
                res = json.loads(out)
                m = res["manifest"]
                self.assertEqual((m["kind"], m["claude"]["credentials"]), ("move", False))
                self.assertNotIn(export.LOGIN_MEMBER, m["files"])
                seen = backup.verify(res["path"], PWB)                    # verify shows what the file is
                self.assertEqual((seen["kind"], seen["rehearsal"]), ("move", True))
                self.assertIn("-rehearsal-", os.path.basename(res["path"]))
                into, staged = os.path.join(self.tmp, "new-data"), os.path.join(self.tmp, "staged")
                backup.restore(res["path"], into, password=PWB, claude_into=staged, accept_rehearsal=True)
                self.assertFalse(os.path.exists(os.path.join(staged, "config", ".credentials.json")))
                self.assertEqual([n for n in os.listdir(self.out)], [os.path.basename(res["path"])])    # no staging left
                os.unlink(res["path"])
                shutil.rmtree(into)
                shutil.rmtree(staged)
        self.assertIsNone(store.fence_read(self.db))              # the install runs on: no fence, nothing written
        self.assertIsNone(self.meta("moved_at"))
        self.assertEqual(len(self.sql(lambda c: c.execute("SELECT * FROM audit_log").fetchall())), audit)

    def test_a_restore_refuses_the_rehearsals_file_without_the_flag(self) -> None:
        rc, out, err = self.create("--no-credentials", "--confirmed-selection", self.confirmed())
        self.assertEqual(rc, 0, err)
        path = json.loads(out)["path"]
        into, staged = os.path.join(self.tmp, "new-data"), os.path.join(self.tmp, "staged")
        with self.assertRaisesRegex(backup.BackupError, "rehearsal's move file.*nothing was restored"):
            backup.restore(path, into, password=PWB, claude_into=staged)
        self.assertFalse(os.path.exists(os.path.join(into, backup.DB_NAME)))
        self.assertFalse(os.path.lexists(staged))
        argv = ["restore", path, "--into", into, "--claude-into", staged, "--password-file", self.pwfile]
        with mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()) as e:
            self.assertEqual(backup.main(argv), 1)
        self.assertIn("--accept-rehearsal", e.getvalue())
        with mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()) as e:
            self.assertEqual(backup.main([*argv, "--accept-rehearsal"]), 0, e.getvalue())

    def test_the_real_move_does_not_set_the_login_aside(self) -> None:
        confirmed = json.load(open(self.confirmed()))
        with self.assertRaisesRegex(move.MoveError, "credentials choice changed"):
            self.mv(claude=self.opts(credentials=False, confirmed=confirmed))
        with self.assertRaisesRegex(move.MoveError, "changed since it was confirmed"):
            self.mv(claude=self.opts(credentials=False, accept=self.digest()))
        self.unchanged()

    def test_everything_else_in_the_list_still_counts(self) -> None:
        path = self.confirmed()
        te.put(os.path.join(self.cdir, "projects", export.encode_cwd(self.proj), "66666666-0000-4000-8000-000000000066.jsonl"), "STRANGER")
        rc, _out, err = self.create("--no-credentials", "--confirmed-selection", path)
        self.assertEqual(rc, 1)
        self.assertIn("not AFClaude's appeared", err)
        rc, _out, err = self.create("--no-credentials", "--accept-selection", "0" * 16)
        self.assertIn("changed since it was confirmed", err)
        self.assertEqual(os.listdir(self.out) if os.path.isdir(self.out) else [], [])

    def test_a_login_or_a_missing_with_claude_is_refused(self) -> None:
        rc, _out, err = self.create("--accept-selection", self.digest())
        self.assertEqual(rc, 1)
        self.assertIn("never carries the Claude login", err)
        with mock.patch("sys.stderr", io.StringIO()) as e:
            self.assertEqual(backup.main(["create", "--out", self.out, "--db", self.db, "--no-credentials"]), 1)
        self.assertIn("belong to --with-claude", e.getvalue())
        self.assertFalse(os.path.isdir(self.out) and os.listdir(self.out))


class ExportPassword(ClaudeMove):
    def test_an_export_with_a_password_is_one_enc_file_whose_guide_still_prints(self) -> None:
        r = export.make(os.path.join(self.tmp, "ex"), db=self.db, kit=self.stub, shared_selection=True, accept=self.digest(),
                        password=PWB, echo=lambda t: None)
        self.assertTrue(r["path"].endswith(".tar.gz.enc"))
        m = backup.verify(r["path"], PWB)
        self.assertEqual((m["kind"], m["format_version"]), ("export", 3))
        self.assertIn(backup.GUIDE_MEMBER, m["files"])
        text = export.guide_of_bundle(r["path"], PWB)
        self.assertIn("a bundle whose name ends in `.enc` is password-protected", text.replace("A bundle", "a bundle"))
        with self.assertRaisesRegex(export.ExportError, "password-protected"):
            export.guide_of_bundle(r["path"])
        # the command: password from a file
        with mock.patch("builtins.print") as pr:
            self.assertEqual(export.main(["guide", r["path"], "--password-file", self.pwfile]), 0)
        self.assertIn("Reinstate guide", pr.call_args[0][0])

    def test_the_export_command_reads_the_password_from_a_file_and_refuses_a_short_one(self) -> None:
        short = os.path.join(self.tmp, "short.pw")
        bundle_crypt.write_password_file(short, "short")
        err = io.StringIO()
        with mock.patch("sys.stderr", new=err):
            self.assertEqual(export.main(["--out", os.path.join(self.tmp, "e2"), "--db", self.db, "--password-file", short]), 1)
        self.assertIn("too short", err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "e2")))


if __name__ == "__main__":
    unittest.main()
