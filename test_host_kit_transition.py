#!/usr/bin/env python3
"""New container code with the old installed host kit, and the other way round (phase 5e E3, the pattern of D-341): until the
owner has installed the current kit, every start goes through the older one (host.OLD_KITS). The old kit here is the real
one, taken from git; a fake `ssh` runs the kit's host_exec.py as sshd would, and ka_resume.sh is a stub that records its
arguments, so nothing real starts. Run: python3 -m unittest test_host_kit_transition"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import mock

import testenv  # noqa: F401  (must be first: temp dirs + temp DB)

import claudehome
import export
import host
import hostcheck
import keepalive
import models
import restore_claude
import store
import test_host_kit as thk
import validate_restore
from test_host_kit import HERE, SID, write_json
from tools import deploy

OLD_COMMITS = {"8": "8a0ecca", "14": "6e2ae10", "15": "3f293a7", "16": "8a4807d", "18": "8fbe2036"}       # the kit versions of host.OLD_KITS as installed
OLD_SOURCES = {"host_exec.py": "docker/host-kit/host_exec.py", "ka_resume.sh": "ka_resume.sh",
               "afclaude": "docker/host-kit/afclaude_host.py"}
NEW_SOURCES = {n: os.path.join(HERE, p) for n, p in host.KIT_FILES}
STUB = """#!%s
import json, os, sys
with open(%r, "w") as fh:
    json.dump(sys.argv[1:], fh)
print("started")
"""


def old_file(name, version="8"):
    r = subprocess.run(["git", "-C", HERE, "show", f"{OLD_COMMITS[version]}:{OLD_SOURCES[name]}"], capture_output=True, timeout=60)
    return r.stdout if r.returncode == 0 else None


HAVE_OLD = old_file("host_exec.py") is not None         # a shallow clone or the image has no history


class Bridge(thk.TempDir):
    """self.kit("8"|"14"|"16") puts that kit behind the fake ssh; self.on() is the container's environment."""

    def setUp(self):
        super().setUp()
        self.args_file = os.path.join(self.tmp, "args.json")
        self.bin = os.path.join(self.tmp, "bin")
        self.dir = os.path.join(self.tmp, "kit")
        os.mkdir(self.bin)

    def config(self, **kw):
        return super().config(repo=self.root, **kw)

    def kit(self, version, genuine=False):
        shutil.rmtree(self.dir, True)
        os.mkdir(self.dir)
        for name in (OLD_SOURCES if version == "8" or genuine else NEW_SOURCES):
            if version == "8" or genuine:
                body = old_file(name, version)
            else:
                with open(NEW_SOURCES[name], "rb") as fh:
                    body = fh.read()
            with open(os.path.join(self.dir, name), "wb") as fh:
                fh.write(body)
        if not genuine:
            write_json(os.path.join(self.dir, "ka_resume.sh"), STUB % (sys.executable, self.args_file), 0o755)
        write_json(os.path.join(self.bin, "ssh"),
                   "#!/bin/sh\nfor last; do :; done\nunset SSH_ORIGINAL_COMMAND\n"
                   f"AFCLAUDE_HOST_JSON={self.hj} AFCLAUDE_HOST_EXEC_LOG=/dev/null exec {sys.executable} "
                   f"{self.dir}/host_exec.py --run \"$last\"\n", 0o755)

    def on(self):
        return mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": self.root,
                                            "PATH": self.bin + ":" + os.environ["PATH"]})

    def launch(self, *extra):
        """The argv keepalive.fire builds: launch_for's options. -> (result, what ka_resume.sh got, stderr)"""
        opts = keepalive.launch_for(SID, name="a title")
        argv = [os.path.join(self.root, "ka_resume.sh"), "--session", SID, "--tmux", "afc-abcdef01", "--message",
                "--opus-model", "--cwd", self.root, *extra]
        for k, v in opts.items():
            argv += [f"--{k}", v]
        if os.path.exists(self.args_file):
            os.remove(self.args_file)
        with self.on(), redirect_stderr(StringIO()) as err:
            r = host.run_on_host(argv, timeout=60)
        got = None
        if os.path.exists(self.args_file):
            with open(self.args_file) as fh:
                got = json.load(fh)
        return r, got, err.getvalue()


@unittest.skipUnless(HAVE_OLD, "the old kit's commit is not in this checkout")
class OldKitNewCode(Bridge):
    def test_the_pinned_files_are_that_kit(self):
        self.kit("8", genuine=True)
        self.assertEqual(json.loads(thk.subprocess.run(
            [os.path.join(self.bin, "ssh"), "kit-version"], capture_output=True, timeout=60).stdout)["files"], host.OLD_KITS["8"])

    def test_a_start_goes_through_without_what_the_old_kit_does_not_know(self):
        self.kit("8")
        r, got, err = self.launch("--new", "--no-remote-control")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(got[got.index("--message") + 1], "--opus-model")          # a text, not an option
        self.assertEqual(got.count("--opus-model"), 1)
        self.assertNotIn("--sonnet-model", got)
        for opt, val in (("--session", SID), ("--cwd", self.root), ("--name", "a title"), ("--effort", "high")):
            self.assertEqual(got[got.index(opt) + 1], val)
        self.assertRegex(got[got.index("--model") + 1], r"^claude-opus-")
        self.assertTrue({"--new", "--no-remote-control"} <= set(got))
        self.assertIn("subagent models are not set", err)                          # said, not silent (D-235)

    def test_the_old_ka_resume_starts_with_these_arguments(self):
        """The old kit's real ka_resume.sh, a stub tmux: the arguments it is handed make a launch script."""
        self.kit("8")
        _, got, _ = self.launch("--new")
        script = os.path.join(self.tmp, "ka", "ka_resume.sh")
        os.mkdir(os.path.dirname(script))
        with open(script, "wb") as fh:
            fh.write(old_file("ka_resume.sh"))
        write_json(os.path.join(self.bin, "tmux"), '#!/bin/sh\ncase "$1" in has-session) exit 1;; esac\nexit 0\n', 0o755)
        write_json(os.path.join(self.tmp, ".claude.json"), {"projects": {}})
        env = dict(os.environ, PATH=self.bin + ":" + os.environ["PATH"], HOME=self.tmp, KA_TRUST_ROOT=self.root)
        r = subprocess.run(["bash", script, *got], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_other_commands_with_a_checkout(self):
        self.kit("8")
        with self.on():
            host.append_note(os.path.join(self.root, "PROGRESS.md"), "- a line\n")
            self.assertEqual(host.run_on_host(["df"], timeout=60).returncode, 0)
        with open(os.path.join(self.root, "PROGRESS.md")) as fh:
            self.assertEqual(fh.read(), "- a line\n")

    def test_the_model_check_is_blocked_not_an_answer(self):
        self.kit("8")
        with self.on():
            self.assertEqual(models.probe("claude-opus-5-6", 60)[0], models.BLOCKED)

    def test_the_host_check_warns_and_does_not_fail(self):
        self.kit("8", genuine=True)
        with self.on():
            self.assertTrue(host.is_old_kit(host.check_host()))
            r = hostcheck.check_kit(hostcheck.Ctx(None))
            self.assertEqual((r.status, r.kit_version, r.fix), ("warn", "8", hostcheck.KIT_FIX))
            self.assertIn("the memory protection waits for the kit install", r.detail)
            with self.assertRaises(host.HostKitError):         # what needs the new commands still says so
                host.check_kit()
        write_json(self.hj, dict(self.config(), repo=self.tmp))
        with self.on(), self.assertRaises(host.HostKitError):  # the other checkout is still refused
            host.check_host()

    def test_only_exactly_that_kit_passes(self):
        self.kit("8")                                          # version 8 with another ka_resume.sh
        with self.on(), self.assertRaises(host.HostKitError):
            host.check_host()
        for version, files in (("8", None), ("8", {}), ("9", host.OLD_KITS["8"]), ("99", None)):
            self.assertFalse(host.is_old_kit({"kit_version": version, "commands": [], "files": files}))
        self.assertFalse(host.is_old_kit(None))

    def test_a_deploy_passes_a_cut_over_does_not(self):
        self.kit("8", genuine=True)

        def answer():
            with self.on():
                return host.kit_info()
        with mock.patch.object(deploy, "kit_mode", return_value=True), redirect_stdout(StringIO()) as out:
            self.assertTrue(deploy.check_host_kit("services", answer, old_ok=True))
            self.assertIn("install_host_bridge.sh", out.getvalue())
            self.assertFalse(deploy.check_host_kit("services", answer))
        self.kit("8")
        with mock.patch.object(deploy, "kit_mode", return_value=True), redirect_stdout(StringIO()):
            self.assertFalse(deploy.check_host_kit("services", answer, old_ok=True))


class Kit14(Bridge):
    """The owner installed kit 14 for the move (D-406): the move, the export, the restore and their checks run with it."""
    CHECKS = (export.BridgeKit, claudehome.BridgeConfigKit, restore_claude.BridgeRestoreKit, validate_restore.BridgeVerifyKit)

    def test_the_real_kit_14_passes_every_check_of_the_move(self):
        self.kit("14", genuine=True)
        with self.on():
            self.assertEqual(host.check_kit(old_ok=True, oldest=host.NEW_ARGS_KIT)["kit_version"], "14")
            self.assertEqual(hostcheck.check_kit(hostcheck.Ctx(None)).status, "warn")
            for kit in self.CHECKS:
                kit().check()

    def test_an_older_kit_does_not(self):
        self.kit("8", genuine=True)
        with self.on():
            for kit in self.CHECKS:
                with self.assertRaisesRegex(RuntimeError, "host kit version '8'", msg=str(kit)):
                    kit().check()

    def test_the_last_kit_s_checksums_are_the_ones_of_its_commit(self):
        for name, rel in host.KIT_FILES:
            if name == "kit_renew.py":                     # newer than kit 16
                continue
            r = subprocess.run(["git", "-C", HERE, "show", f"{OLD_COMMITS['16']}:{rel}"], capture_output=True, timeout=60)
            if r.returncode:
                self.skipTest("no history here")
            self.assertEqual(hashlib.sha256(r.stdout).hexdigest(), host.OLD_KITS["16"][name], name)
        self.assertEqual(set(host.OLD_KITS["16"]), {n for n, _ in host.KIT_FILES} - {"kit_renew.py"})
        self.assertTrue(host.is_old_kit({"kit_version": "16", "commands": [], "files": host.OLD_KITS["16"]}, host.NEW_ARGS_KIT))

    def test_kit_18_is_accepted_and_refuses_kit_renew(self):
        """The release before `kit-renew`: the new code runs with it, and asking it to renew is denied, nothing more."""
        files, sources = {}, dict(host.KIT_FILES)
        for name in host.OLD_KITS["18"]:
            r = subprocess.run(["git", "-C", HERE, "show", f"{OLD_COMMITS['18']}:{sources[name]}"], capture_output=True, timeout=60)
            if r.returncode:
                self.skipTest("no history here")
            files[name] = r.stdout
            self.assertEqual(hashlib.sha256(r.stdout).hexdigest(), host.OLD_KITS["18"][name], name)
        self.assertEqual(set(files), set(sources) - {"kit_renew.py"})
        self.assertTrue(host.is_old_kit({"kit_version": "18", "commands": [], "files": host.OLD_KITS["18"]}, host.NEW_ARGS_KIT))
        kit = os.path.join(self.tmp, "kit18", "host-kit", "18")
        os.makedirs(kit)
        for name, content in files.items():
            with open(os.path.join(kit, name), "wb") as fh:
                fh.write(content)
        env = {"PATH": os.environ["PATH"], "HOME": self.tmp, "AFCLAUDE_HOST_JSON": self.hj}
        r = subprocess.run([sys.executable, "-B", os.path.join(kit, "host_exec.py"), "--run", f"kit-renew 19 {'0' * 64}"],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 126, r.stdout + r.stderr)
        self.assertIn("denied (not whitelisted", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_from_kit_14_on(self):
        files = {"host_exec.py": "a"}
        mine = {"kit_version": host.HOST_KIT_VERSION, "files": host.kit_source_hashes()}
        cases = [({"kit_version": "13", "files": files}, False), ({"kit_version": "14", "files": files}, False),
                 ({"kit_version": "14", "files": host.OLD_KITS["14"]}, True), (mine, True)]
        with mock.patch.dict(host.OLD_KITS, {"13": files}), mock.patch.object(deploy, "kit_mode", return_value=True):
            for info, good in cases:
                with redirect_stdout(StringIO()) as out:
                    self.assertIs(deploy.check_host_kit("services", lambda: info, old_ok=True, oldest=host.NEW_ARGS_KIT), good, info)
                self.assertEqual("note:" in out.getvalue(), good and info is not mine)
            with redirect_stdout(StringIO()):              # a normal deploy takes any kit of OLD_KITS
                self.assertTrue(deploy.check_host_kit("services", lambda: cases[0][0], old_ok=True))


class NewKit(Bridge):
    def test_new_code_names_the_checkout_and_the_models(self):
        self.kit("16")
        r, got, err = self.launch("--new")
        self.assertEqual((r.returncode, err), (0, ""), r.stderr)
        conn = store.connect()
        self.addCleanup(conn.close)
        for family in ("opus", "sonnet"):
            i = len(got) - 1 - got[::-1].index(f"--{family}-model")
            self.assertEqual(got[i + 1], models.newest(conn, family))
        with self.on():
            host.append_note(os.path.join(self.root, "PROGRESS.md"), "- a line\n")
            self.assertEqual(host.run_on_host(["df"], timeout=60).returncode, 0)

    def test_old_code_goes_through(self):
        """What the code before E3 sends (no `--repo`, no model options): the owner installs before or after the deploy."""
        self.kit("14")
        old = f"ka_resume.sh --session {SID} --tmux afc-abcdef01 --message go --cwd {self.root} --model claude-opus-5-5 --effort high --new"
        for command in (old, "append-note PROGRESS.md", "df", thk.shlex.join(keepalive.POKE_ARGV)):
            r = subprocess.run([os.path.join(self.bin, "ssh"), command], input=b"- x\n", capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, (command, r.stderr))
        with open(self.args_file) as fh:
            self.assertNotIn("--opus-model", json.load(fh))

    def test_the_version_question_shares_the_callers_time(self):
        seen = []

        def run(argv, **kw):
            seen.append((argv[-1].split()[0], kw["timeout"]))
            return subprocess.CompletedProcess(argv, 0, json.dumps({"kit_version": "14", "commands": []}), "")
        with self.on(), mock.patch.object(host.subprocess, "run", run), \
                mock.patch.object(host.time, "monotonic", side_effect=[100.0, 112.0]):
            host.run_on_host(["df"], timeout=60)
        self.assertEqual(seen, [("kit-version", 30), ("--repo", 48.0)])

    def test_a_bridge_that_is_down_is_the_calls_own_failure(self):
        down = subprocess.CompletedProcess([], 255, "", "ssh: refused")
        with self.on(), mock.patch.object(host.subprocess, "run", return_value=down) as run:
            r = host.run_on_host(["df"], timeout=60)
        self.assertEqual((r.returncode, r.stderr, run.call_count), (255, "ssh: refused", 1))


class ModelProbe(thk.TempDir):
    """The tool-less model check (D-408): one exact shape, a full id of one of the three classes."""
    ARGS = keepalive.POKE_ARGV[4:]

    def test_the_probes_own_call_is_accepted_for_the_three_classes(self):
        for model in ("claude-opus-5-6", "claude-sonnet-5-5", "claude-haiku-6", "claude-opus-10-12"):
            argv = [model if a == "haiku" else a for a in keepalive.POKE_ARGV]
            r = thk.run_exec(thk.shlex.join(host.bridge_argv(argv)), self.hj)
            self.assertEqual(r.returncode, 0, (model, r.stderr))

    def test_everything_else_is_denied(self):
        he = thk.load_he(self.hj)
        legacy = thk.importlib.util.spec_from_file_location("host_exec_legacy_probe", thk.LEGACY_EXEC)
        lm = thk.importlib.util.module_from_spec(legacy)
        with mock.patch.dict(os.environ, {"AFCLAUDE_HOST_EXEC_LOG": os.devnull}):
            legacy.loader.exec_module(lm)
        self.assertEqual((he.MODEL_ID.pattern, he.PROBE_ARGS), (lm.MODEL_ID.pattern, lm.PROBE_ARGS))
        good = ["-p", "--model", "claude-opus-5-6", *self.ARGS]
        self.assertTrue(he.probe_shape_ok(good) and lm.probe_shape_ok(good))
        bad = [["-p", "--model", m, *self.ARGS] for m in (
            "opus", "sonnet", "opusplan", "default", "claude-opus", "claude-opus-5-20260101", "claude-opus-5-5-20260101",
            "claude-opus-5-6[1m]", "claude-opus-5-6\n", " claude-opus-5-6", "claude-opus-5-", "claude-opus-123", "claude-fable-5",
            "claude-Opus-5-6", "claude-opus-٥", "x-claude-opus-5-6", "claude-3-opus", "")]
        bad += [good + ["--dangerously-skip-permissions"], good + ["a prompt"], good[:-1], good[3:], ["-p"], ["-p", "--model"],
                [*good[:3], *reversed(self.ARGS)], [a if a != "--tools=" else "--tools=Bash" for a in good],
                [a for a in good if a != "--tools="], [a if a != "dontAsk" else "bypassPermissions" for a in good],
                ["--model", "claude-opus-5-6", "-p", *self.ARGS], good + good[1:3], good[:3] + ["--no-session-persistence"]]
        for args in bad:
            self.assertFalse(he.probe_shape_ok(args), args)
            self.assertFalse(lm.probe_shape_ok(args), args)
            r = thk.run_exec(thk.shlex.join(["claude", *args]), self.hj)
            self.assertEqual(r.returncode, 126, args)


class SubagentModels(Bridge):
    """ka_resume.sh --opus-model / --sonnet-model, in the kit and in the script itself."""
    BASE = ["--session", SID, "--tmux", "afc-abcdef01", "--message", "go", "--new"]
    BAD = (("--opus-model", "claude-sonnet-5-5"), ("--sonnet-model", "claude-opus-5-6"), ("--opus-model", "opus"),
           ("--opus-model", "claude-opus-5-6[1m]"), ("--opus-model", "claude-opus-5-20260101"), ("--opus-model", "claude-haiku-5"),
           ("--opus-model", 'claude-opus-5-6","X":"y'), ("--sonnet-model", "claude-sonnet-5-5\n"), ("--opus-model", "claude-opus-5-6 "))

    def run_ka(self, *extra):
        d = os.path.join(self.tmp, "ka")
        os.makedirs(d, exist_ok=True)
        shutil.copy(os.path.join(HERE, "ka_resume.sh"), d)
        write_json(os.path.join(self.bin, "tmux"), '#!/bin/sh\ncase "$1" in has-session) exit 1;; esac\nexit 0\n', 0o755)
        write_json(os.path.join(self.tmp, ".claude.json"), {"projects": {}})
        env = dict(os.environ, PATH=self.bin + ":" + os.environ["PATH"], HOME=self.tmp, KA_TRUST_ROOT=self.root)
        r = subprocess.run(["bash", os.path.join(d, "ka_resume.sh"), *self.BASE, "--cwd", self.root, *extra], env=env,
                           capture_output=True, text=True, timeout=60)
        run = os.path.join(d, "run", "afc-abcdef01.sh")
        line = ""
        if r.returncode == 0:
            with open(run) as fh:
                line = [ln for ln in fh.read().splitlines() if "env -i" in ln][0]
        return r, line

    def settings(self, line):
        """The --settings value as the shell hands it to claude."""
        words = thk.shlex.split(line)
        self.assertEqual(words.count("--settings"), 1)
        return json.loads(words[words.index("--settings") + 1])

    def test_the_ids_go_into_one_settings_env(self):
        o, s = ("--opus-model", "claude-opus-5-6"), ("--sonnet-model", "claude-sonnet-6")
        eo, es = {"ANTHROPIC_DEFAULT_OPUS_MODEL": o[1]}, {"ANTHROPIC_DEFAULT_SONNET_MODEL": s[1]}
        for opts, want in ((o + s, {**eo, **es}), (o, eo), (s, es)):
            r, line = self.run_ka("--model", "claude-opus-5-6", *opts)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.settings(line)["env"], want)
            self.assert_hooks(self.settings(line), os.path.join(self.tmp, "ka"))

    def assert_hooks(self, settings, repo):
        """The refusing hooks (D-424) run `repo`'s permission_prompt.py; one that can't run refuses too."""
        hooks = settings["hooks"]
        self.assertEqual(set(hooks), {"PermissionRequest", "Elicitation"})
        for event, rc, more in (("PermissionRequest", 1, {"onFailure": "block"}), ("Elicitation", 2, {})):
            command = f"python3 {thk.shlex.quote(repo + '/permission_prompt.py')} || exit {rc}"
            self.assertEqual(hooks[event], [{"hooks": [{"type": "command", "command": command, "timeout": 30, **more}]}])

    def test_without_them_only_the_hooks(self):
        for repo in (None, os.path.join(self.tmp, "a checkout")):
            with mock.patch.dict(os.environ, {"KA_REPO": repo} if repo else {}):
                r, line = self.run_ka("--model", "haiku")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(set(self.settings(line)), {"hooks"})
            self.assert_hooks(self.settings(line), repo or os.path.join(self.tmp, "ka"))

    def test_a_hook_that_cannot_run_ends_as_a_refusal(self):
        r, line = self.run_ka("--model", "haiku")
        hooks = self.settings(line)["hooks"]
        for event, rc in (("PermissionRequest", 1), ("Elicitation", 2)):     # no permission_prompt.py in this folder
            got = subprocess.run(["bash", "-c", hooks[event][0]["hooks"][0]["command"]], input=b"{}", capture_output=True, timeout=60)
            self.assertEqual(got.returncode, rc)

    def test_bad_ids_and_no_model_are_refused_by_the_script_and_the_kit(self):
        he = thk.load_he(self.hj)
        base = [*self.BASE, "--cwd", self.root]
        he.check_ka_resume([*base, "--model", "opus", "--opus-model", "claude-opus-6", "--sonnet-model", "claude-sonnet-5-6"])
        for extra in ([], *(["--model", "haiku", *b] for b in self.BAD)):
            r, _ = self.run_ka(*extra)
            self.assertEqual(r.returncode, 2, (extra, r.stdout, r.stderr))
            with self.assertRaises(SystemExit, msg=extra), mock.patch.object(he, "log"), redirect_stderr(StringIO()):
                he.check_ka_resume([*base, *extra])

    def test_no_model_version_is_written_down_in_the_kit(self):
        for path in (*NEW_SOURCES.values(), thk.LEGACY_EXEC):
            with open(path) as fh:
                self.assertIsNone(re.search(r"claude-(opus|sonnet|haiku)-[1-9]", fh.read()), path)


if __name__ == "__main__":
    unittest.main()
