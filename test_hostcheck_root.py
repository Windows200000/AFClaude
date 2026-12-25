"""Phase 5d X7: the host checks for the working root and AFClaude's config dir (hostcheck.py: working_root, claude_config,
logged_in in separate mode, owner_login, machine), each ok / warn / fail against stub kit answers, the install that predates
the setup (kit 8, legacy root, shared mode, no setup state) giving no fail and no blocking fail, and the budget that stops a
hung kit call. Nothing here reaches a bridge or a host."""
import json
import os
import subprocess
import threading
import unittest
from unittest import mock

import testenv  # noqa: F401  (before any AFClaude module)
import actions
import claudehome
import export
import hostcheck
import host
import identity
import setup_steps
import setupstate
import workroot
from test_hostcheck import AUTH_OK, Base, HEALTHY, KIT, ROOT, done

KIT8 = ["kit-version", "tmux-check", "df", "clock"]                 # what the installed kit 8 has: no claude-config / claude-export
LEGACY = {"working_root": "/mnt/ws", "working_root_origin": "legacy", "claude_config_mode": "shared",
          "owner_session_continuation": True}
SEPARATE = {"working_root": ROOT, "working_root_origin": "setup", "claude_config_mode": "separate",
            "owner_session_continuation": True}
CDIR = ROOT + "/.claude-afclaude"


class RootBase(Base):
    def setUp(self):
        super().setUp()
        self.host_conf = {"roots": [ROOT], "repo": "/srv/afclaude", "data": "/srv/afclaude/data"}
        self.commands = list(KIT["commands"])

    def start(self, profile=None, commands=None, conf=None, **answers):
        """The stubs of Base, with this profile of settings, this kit's commands and this host.json."""
        if profile is not None:
            self.profile = profile
        if conf is not None:
            self.host_conf = conf
        s = self.stub(**answers)
        for obj, name, val in ((host, "host_config", lambda timeout=30: self.host_conf),
                               (host, "check_host", lambda timeout=30: dict(KIT, files=host.kit_source_hashes(),
                                                                            commands=commands if commands is not None else self.commands))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        return s

    def run_with_kit(self, name, **kw):
        """The check after the kit check (it fills ctx.kit, the commands the kit has) and the claude check (ctx.auth)."""
        ctx = hostcheck.Ctx(conn=self.conn)
        for dep in ("kit", "claude"):
            self.run_one(dep, ctx)
        return self.run_one(name, ctx)


class WorkingRoot(RootBase):
    def test_a_root_the_setup_chose_is_ok(self):
        self.start()
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "ok", o.detail)

    def test_no_root_chosen_is_a_warn_not_a_fail(self):
        self.start(profile={**HEALTHY, "working_root": None, "working_root_origin": None})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "warn")
        self.assertIn("afclaude setup", o.fix)

    def test_the_legacy_root_warns_and_names_the_move(self):
        self.start(profile=LEGACY, conf={"roots": ["/mnt/ws"], "repo": "/mnt/ws/work/afc", "data": "/mnt/ws/work/afc/data"})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "warn")        # the root holds the repo and the data folder: no ancestor refusal for the legacy root
        self.assertIn("legacy working root", o.detail)
        self.assertIn("phase 5e", o.fix)

    def test_a_root_host_json_does_not_list_is_a_fail(self):
        self.start(conf={"roots": ["/srv/other"], "repo": "/srv/afclaude", "data": "/srv/afclaude/data"})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "fail")
        self.assertIn("does not list the working root", o.detail)
        self.assertIn("installer", o.fix)

    def test_a_chosen_root_holding_the_data_folder_is_a_fail(self):
        self.start(conf={"roots": [ROOT], "repo": "/srv/afclaude", "data": ROOT + "/data"})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "fail")
        self.assertIn("must not be, or hold", o.detail)

    def test_the_checkout_in_the_root_beside_a_sibling_data_folder_is_ok(self):
        """The layout since the move (D-396): <root>/AFClaude is the checkout, the data folder lies next to the root."""
        self.start(conf={"roots": [ROOT], "repo": ROOT + "/AFClaude", "data": "/srv/afc-data"})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "ok", o.detail)

    def test_a_root_that_is_the_checkout_or_inside_it_is_a_fail(self):
        for repo in (ROOT, os.path.dirname(ROOT)):
            with self.subTest(repo=repo):
                self.start(conf={"roots": [ROOT], "repo": repo, "data": "/var/afc-data"})
                o = self.run_with_kit("working_root")
                self.assertEqual(o.status, "fail")
                self.assertIn("AFClaude's checkout", o.detail)
                self.assertIn("choose another root", o.fix)

    def test_settings_that_do_not_add_up_are_a_fail(self):
        self.start(profile={**HEALTHY, "working_root_origin": None})
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "fail")
        self.assertIn("settings do not add up", o.detail)

    def test_an_unfinished_setup_is_a_warn(self):
        self.start()
        why = setupstate.gate(setupstate.empty("i", 1), "setup")
        with mock.patch.object(actions, "launch_plan", side_effect=workroot.SetupUnfinished(why)):
            o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "warn")
        self.assertIn("setup is not finished", o.detail)

    def test_the_kit_lacking_claude_export_is_a_warn_naming_the_reinstall(self):
        self.start(commands=KIT8)
        o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "warn")
        self.assertIn("host bridge reinstall", o.detail)

    def test_the_root_listing_decides(self):
        self.start()
        for err, status in ((export.ExportError("claude-export list root failed on the host, rc 1: gone"), "fail"),
                            (export.KitUnavailable("kit command not available, host bridge reinstall needed"), "warn")):
            with self.subTest(status=status), mock.patch.object(hostcheck._BudgetKit, "listing", side_effect=err):
                o = self.run_with_kit("working_root")
                self.assertEqual(o.status, status)
        with mock.patch.object(hostcheck._BudgetKit, "listing", return_value=export.Listing(ROOT, [])):
            o = self.run_with_kit("working_root")
        self.assertEqual(o.status, "warn")
        self.assertIn("has no CLAUDE.md", o.detail)

    def test_a_hung_kit_call_is_a_failed_check_not_a_stuck_run(self):
        """_budget_kit kills the call at the check's deadline and the check fails naming the budget (D-234)."""
        killed = threading.Event()

        class Proc:
            def kill(self):
                killed.set()

        self.start()
        ctx = hostcheck.Ctx(conn=self.conn, kit=dict(KIT))

        def hang(ctx):
            with hostcheck._budget_kit(ctx) as kit:
                with mock.patch.object(export.BridgeKit, "_call", return_value=Proc()):
                    kit._call(["claude-export", "list"])
                self.assertTrue(killed.wait(5))
                raise export.ExportError("claude-export list failed on the host, rc -9: ")
        check = hostcheck.Check("hang", False, 0.2, lambda c: hang(c) or hostcheck.Result("ok"))
        o = hostcheck.execute(check, ctx)
        self.assertEqual(o.status, "fail")
        self.assertIn("no answer within 0.2 s", o.detail)


    def test_e2e_names_afclaude_setup_for_an_unfinished_setup(self):
        self.start()
        with mock.patch.object(actions, "launch_plan", side_effect=workroot.SetupUnfinished("the setup is not finished")):
            o = self.run_one("e2e")
        self.assertEqual(o.status, "fail")
        self.assertIn("`afclaude setup`", o.fix)
        with mock.patch.object(actions, "launch_plan", side_effect=workroot.WorkingRootUnset("no working root")):
            o = self.run_one("e2e")
        self.assertIn("choose the working root", o.fix)


class ClaudeConfig(RootBase):
    def separate(self, **kw):
        self.start(profile=SEPARATE, **kw)

    def test_shared_mode_and_the_legacy_root_have_no_dir_of_their_own(self):
        for profile in (HEALTHY, LEGACY):
            with self.subTest(profile=profile["working_root_origin"]):
                self.start(profile=profile, commands=KIT8)
                o = self.run_with_kit("claude_config")
                self.assertEqual(o.status, "ok")

    def test_no_root_yet_is_a_warn(self):
        self.start(profile={**SEPARATE, "working_root": None, "working_root_origin": None})
        self.assertEqual(self.run_with_kit("claude_config").status, "warn")

    def test_an_unfinished_setup_is_a_warn(self):
        self.separate()
        with mock.patch.object(actions, "setup_state", lambda conn: setupstate.empty("i", 1)), \
                mock.patch.object(actions, "claude_config_record", lambda conn: None):
            o = self.run_with_kit("claude_config")
        self.assertEqual(o.status, "warn")
        self.assertIn("not provisioned yet", o.detail)

    def test_kit_8_needs_the_reinstall_a_warn(self):
        self.separate(commands=KIT8)
        o = self.run_with_kit("claude_config")
        self.assertEqual(o.status, "warn")
        self.assertIn("needs the host bridge reinstall", o.detail)

    def run_findings(self, findings, place=None):
        with mock.patch.object(claudehome, "place", return_value=place or mock.Mock()) as pl, \
                mock.patch.object(claudehome, "check", return_value=findings):
            return self.run_with_kit("claude_config"), pl

    def test_the_findings_become_the_status(self):
        self.separate()
        ok = claudehome.Finding("settings.json", "ok", "settings.json matches")
        hook = claudehome.Finding("guard hook guard-destructive-bash.sh", "warn",
                                  "the owner's original of guard-destructive-bash.sh changed since it was copied")
        gone = claudehome.Finding("CLAUDE.md", "fail", "CLAUDE.md is missing on the host: afclaude setup --reapply")
        o, _ = self.run_findings([ok, ok])
        self.assertEqual(o.status, "ok")
        o, _ = self.run_findings([ok, hook])
        self.assertEqual((o.status, "original of guard-destructive-bash.sh changed" in o.detail), ("warn", True))
        self.assertIn("--reapply", o.fix)
        o, _ = self.run_findings([ok, hook, gone])
        self.assertEqual(o.status, "fail")
        self.assertIn("CLAUDE.md is missing", o.detail)

    def test_a_dir_host_json_does_not_list_or_a_kit_error_is_named(self):
        self.separate()
        for err, status in ((claudehome.ClaudeHomeError(f"host.json does not list {CDIR} as a config dir"), "fail"),
                            (export.ExportError("claude-export tar config failed on the host, rc 1: x"), "fail"),
                            (export.KitUnavailable("kit command not available, host bridge reinstall needed"), "warn")):
            with self.subTest(err=type(err).__name__), mock.patch.object(claudehome, "place", side_effect=err):
                o = self.run_with_kit("claude_config")
                self.assertEqual(o.status, status)
                self.assertIn(str(err)[:30], o.detail)


class Logins(RootBase):
    def login(self, rc=0, doc=None, text=None, unfinished=False, place=None):
        self.start(profile=SEPARATE)
        out = text if text is not None else json.dumps(doc if doc is not None else
                                                       {"loggedIn": True, "authMethod": "claude.ai", "configDirectory": CDIR,
                                                        "subscriptionType": "team"})
        pl = place or claudehome.Place(ROOT, CDIR, "afclaude", 0)
        state = setupstate.empty("i", 1) if unfinished else None
        with mock.patch.object(claudehome, "place", return_value=pl), \
                mock.patch.object(hostcheck._BudgetKit, "auth_status", return_value=(rc, out)):
            if state is not None:
                with mock.patch.object(actions, "setup_state", lambda conn: state):
                    return self.run_with_kit("logged_in")
            return self.run_with_kit("logged_in")

    def test_separate_mode_reads_the_login_of_afclaudes_dir(self):
        o = self.login()
        self.assertEqual((o.status, "claude.ai, team" in o.detail), ("ok", True))

    def test_not_logged_in_is_the_blocking_fail_but_a_warn_before_the_setup_is_done(self):
        o = self.login(rc=1, doc={"loggedIn": False})
        self.assertEqual(o.status, "fail")
        self.assertIn(f"CLAUDE_CONFIG_DIR={CDIR} claude auth login", o.fix)
        self.assertEqual(self.login(rc=1, text="Not logged in", unfinished=True).status, "warn")
        self.assertTrue(o.blocking)

    def test_an_answer_for_another_dir_a_timeout_and_no_status_fail(self):
        for kw in ({"doc": {"loggedIn": True, "authMethod": "claude.ai", "configDirectory": "/home/x/.claude"}},
                   {"rc": 124, "text": ""}, {"rc": 2, "text": "boom"}):
            with self.subTest(kw=kw):
                self.assertEqual(self.login(**kw).status, "fail")

    def test_a_killed_auth_status_call_is_a_budget_fail_not_no_status(self):
        self.start(profile=SEPARATE)

        def killed(kit, config_id):
            kit.expired = True                  # what _BudgetKit._stop sets; the real call returns rc -9 and no text
            return -9, ""
        with mock.patch.object(claudehome, "place", return_value=claudehome.Place(ROOT, CDIR, "afclaude", 0)), \
                mock.patch.object(hostcheck._BudgetKit, "auth_status", killed):
            o = self.run_with_kit("logged_in")
        self.assertEqual(o.status, "fail")
        self.assertIn("no answer within 40 s", o.detail)

    def test_a_console_login_is_a_warn(self):
        o = self.login(doc={"loggedIn": True, "authMethod": "console", "configDirectory": CDIR})
        self.assertEqual(o.status, "warn")

    def test_kit_8_needs_the_reinstall_a_warn_never_the_blocking_fail(self):
        self.start(profile=SEPARATE, commands=KIT8)
        o = self.run_with_kit("logged_in")
        self.assertEqual(o.status, "warn")
        self.assertIn("needs the host bridge reinstall", o.detail)

    def test_shared_mode_still_reads_the_default_dir(self):
        self.start(claude_auth_status=done(0, json.dumps({"loggedIn": False})))
        self.assertEqual(self.run_with_kit("logged_in").status, "fail")

    def test_the_owner_login_is_a_warn_only_in_separate_mode_with_continuation_on(self):
        out = done(0, json.dumps({"loggedIn": False}))
        self.start(profile=SEPARATE, claude_auth_status=out)
        o = self.run_with_kit("owner_login")
        self.assertEqual(o.status, "warn")
        self.assertIn("approved stalled sessions", o.detail)
        self.start(profile={**SEPARATE, "owner_session_continuation": False}, claude_auth_status=out)
        self.assertEqual(self.run_with_kit("owner_login").status, "ok")
        self.start(profile=HEALTHY, claude_auth_status=out)
        self.assertEqual(self.run_with_kit("owner_login").status, "ok")      # shared: logged_in is this login
        self.start(profile=SEPARATE)
        self.assertEqual(self.run_with_kit("owner_login").status, "ok")
        self.assertEqual(self.run_one("owner_login").status, "skip")         # the claude check did not run

    def test_the_machine_check(self):
        self.start()
        self.assertEqual(self.run_one("machine").status, "ok")
        with mock.patch.object(identity, "machine_registered", lambda conn: False):
            o = self.run_one("machine")
        self.assertEqual(o.status, "warn")
        self.assertIn("machine register-host", o.fix)


class LiveInstallProfile(RootBase):
    """The install as it is today: kit 8, the legacy root (the one host.json lists), shared mode, no setup state, no machine
    user: every new check is ok or a warn, so neither `--blocking`, the deploy nor a fire is held."""

    def test_no_fail_anywhere(self):
        self.start(profile=LEGACY, commands=KIT8, conf={"roots": ["/mnt/ws"], "repo": "/mnt/ws/work/afc", "data": "/mnt/ws/work/afc/data"})
        with mock.patch.object(actions, "setup_state", lambda conn: setupstate.empty("i", 1)), \
                mock.patch.object(identity, "machine_registered", lambda conn: False), \
                mock.patch.object(hostcheck, "mcp_tools", lambda argv, timeout: ["a"]):
            results = {o.name: o for o in hostcheck.run_checks(self.conn)}
            blocking = hostcheck.run_checks(self.conn, blocking_only=True)
        self.assertNotIn("fail", {o.status for o in results.values() if o.name != "disk"}, {n: o.detail for n, o in results.items()})
        self.assertEqual({n: results[n].status for n in ("working_root", "claude_config", "owner_login", "machine", "logged_in")},
                         {"working_root": "warn", "claude_config": "ok", "owner_login": "ok", "machine": "warn", "logged_in": "ok"})
        self.assertIn("legacy", results["working_root"].detail)
        self.assertIn("host bridge reinstall", results["working_root"].detail)
        self.assertEqual({o.status for o in blocking}, {"ok"})


class Setup(unittest.TestCase):
    def test_the_installer_line_carries_the_claude_binary_host_json_names(self):
        conf = {"roots": ["/a"], "data": "/d", "claude": "/home/u/.local/bin/claude"}
        line = setup_steps.install_line("/b", "/b/.claude-afclaude", conf)
        self.assertEqual(line, "docker/install_host_bridge.sh --root /a --root /b --data /d --claude /home/u/.local/bin/claude "
                               "--claude-config-dir /b/.claude-afclaude")


if __name__ == "__main__":
    unittest.main()
