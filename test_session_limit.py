#!/usr/bin/env python3
"""The memory limit of tool commands and the line about what the guard ended (D-659, D-663, D-667):
docker/host-kit/session_limit.sh in real bash children, the two local hooks of docker/host-kit/afclaude_host.py, and
their entries in claude_home/settings.json. Nothing here signals a process or starts a session."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.join(HERE, "docker", "host-kit")
sys.path.insert(0, KIT)

import afclaude_host as w  # noqa: E402
import claudehome  # noqa: E402
import host_exec  # noqa: E402

SCRIPT = os.path.join(KIT, "session_limit.sh")
MARKS = {"CLAUDE_GUARD_DISABLE": "1", "CLAUDE_CONFIG_DIR": "/nowhere"}
SHOW = "grep -E 'data size|core file' /proc/self/limits; cat /proc/self/oom_score_adj"


def expected_kb() -> int:
    with open("/proc/meminfo") as fh:
        total = int(fh.readline().split()[1])
    return max(total // 4, 2 * 1024 * 1024) * 3 // 4


SOURCE = f"_AFCLAUDE_LIMIT_KB={expected_kb()}; . '{SCRIPT}'\n"


def bash(command: str, env: dict[str, str], prefix: str = SOURCE) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["bash", "-c", prefix + command], env={"PATH": os.environ["PATH"], **env},
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


def read_limits(out: str) -> tuple[list[str], list[str], int]:
    lines = out.split("\n")
    data = next(x for x in lines if x.startswith("Max data size")).split()[3:5]
    core = next(x for x in lines if x.startswith("Max core file size")).split()[4:6]
    return data, core, int(out.strip().split("\n")[-1])


class Script(unittest.TestCase):
    def assert_limited(self, out: str) -> None:
        data, core, score = read_limits(out)
        hard = subprocess.run(["bash", "-c", "ulimit -H -d"], capture_output=True, text=True).stdout.strip()
        want = expected_kb() if hard == "unlimited" else min(expected_kb(), int(hard))
        self.assertEqual(data[1], str(want * 1024))
        self.assertEqual(core, ["0", "0"])
        self.assertGreaterEqual(score, 900)

    def test_limits_the_shell_of_an_afclaude_session_silently(self) -> None:
        r = bash(SHOW, MARKS)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assert_limited(r.stdout)
        quiet = bash("true", MARKS)
        self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, "", ""))

    def test_works_under_nounset_and_errexit_and_leaves_no_function(self) -> None:
        r = bash("declare -F _afclaude_limit || echo gone", MARKS, "set -eu\n" + SOURCE)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "gone\n", ""))

    def test_inherited_after_setsid_and_a_cleared_environment(self) -> None:
        r = bash(f"env -i setsid -w /bin/bash -c \"{SHOW}\"", MARKS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_limited(r.stdout)

    def test_cannot_be_raised_again(self) -> None:
        for raising in ("ulimit -d unlimited", f"ulimit -H -d {expected_kb() + 1024}", "ulimit -c unlimited"):
            r = bash(f"bash -c '{raising}' && echo raised", MARKS)
            self.assertNotIn("raised", r.stdout, raising)

    def test_the_owners_own_session_is_untouched(self) -> None:
        plain = bash(SHOW, {}, "")
        for env in ({}, {"CLAUDE_GUARD_DISABLE": "1"}, {"CLAUDE_CONFIG_DIR": "/nowhere"},
                    {"CLAUDE_GUARD_DISABLE": "0", "CLAUDE_CONFIG_DIR": "/nowhere"}):
            r = bash(SHOW, env)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, plain.stdout, ""), env)

    def test_a_lower_hard_limit_already_there_counts(self) -> None:
        r = bash(SHOW, MARKS, "ulimit -d 1000000\n" + SOURCE)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(read_limits(r.stdout)[0][1], str(1000000 * 1024))

    def test_a_limit_that_cannot_be_set_stops_the_command_with_one_line(self) -> None:
        for flag, what in (("-d", "memory limit"), ("-c", "core dumps")):
            fake = f'ulimit() {{ case "$1" in {flag}) return 1;; esac; builtin ulimit "$@"; }}\n' + SOURCE
            if flag == "-d":
                fake = f'ulimit() {{ case "$*" in "-H -d") echo unlimited;; -d*) return 1;; *) builtin ulimit "$@";; esac; }}\n. \'{SCRIPT}\'\n'
            r = bash("echo ran", MARKS, fake)
            self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
            self.assertEqual(len(r.stderr.strip().split("\n")), 1, r.stderr)
            self.assertIn(what, r.stderr)

    def test_a_limit_that_is_no_sane_number_stops_the_command(self) -> None:
        for value in ("", "abc", "12x", "-5", "0600000", "1000", "1073741825", "99999999999999999999", "1 2", "$(echo 100000)"):
            r = bash("echo ran", MARKS, f"_AFCLAUDE_LIMIT_KB='{value}'; . '{SCRIPT}'\n")
            self.assertEqual((r.returncode, r.stdout), (1, ""), (value, r.stderr))
            self.assertEqual(len(r.stderr.strip().split("\n")), 1, r.stderr)
            self.assertIn("memory limit", r.stderr)
        r = bash("echo ${_AFCLAUDE_LIMIT_KB-unset}", MARKS)
        self.assertEqual(r.stdout, "unset\n", r.stderr)

    def test_the_env_line_runs_nothing_without_the_script(self) -> None:
        r = bash("echo ran", MARKS, w.env_line("/nowhere/it's/session_limit.sh", 100000) + "\n")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(len(r.stderr.strip().split("\n")), 1, r.stderr)
        self.assertIn("D-235", r.stderr)

    def test_costs_under_10_ms(self) -> None:
        def run(body: str) -> float:
            best = 1e9
            for _ in range(3):
                start = time.monotonic()
                r = bash(f"for ((i = 0; i < 200; i++)); do {body}; done", MARKS, "")
                best = min(best, time.monotonic() - start)
                self.assertEqual(r.returncode, 0, r.stderr)
            return best
        self.assertLess((run(SOURCE.strip()) - run(":")) / 200, 0.010)


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.config = os.path.join(self.tmp, "config")
        os.mkdir(self.config)
        self.env = {"CLAUDE_GUARD_DISABLE": "1", "CLAUDE_CONFIG_DIR": self.config}


class SessionLimitHook(Tmp):
    def setUp(self) -> None:
        super().setUp()
        self.kit = os.path.join(self.tmp, "share", "host-kit", "16")
        os.makedirs(self.kit)
        shutil.copy(SCRIPT, self.kit)
        self.data = os.path.join(self.tmp, "data")
        os.mkdir(self.data)
        with open(os.path.join(self.tmp, "share", "host.json"), "w") as fh:
            json.dump({"data": self.data}, fh)
        self.target = os.path.join(self.tmp, "envfile")
        self.limits = os.path.join(self.data, w.LIMITS_FILE)

    def hook(self, env: dict[str, str] | None = None) -> tuple[int, str]:
        with redirect_stderr(StringIO()) as err:
            code = w.session_limit({**self.env, "CLAUDE_ENV_FILE": self.target} if env is None else env, self.kit)
            return code, err.getvalue()

    def settings(self, text: str) -> None:
        with open(self.limits, "w") as fh:
            fh.write(text)

    def lines(self) -> list[str]:
        with open(self.target) as fh:
            return fh.read().splitlines()

    def run_command(self) -> "subprocess.CompletedProcess[str]":
        return bash("grep 'data size' /proc/self/limits", MARKS, f". '{self.target}'\n")

    def test_one_line_with_the_newest_value_after_what_is_there(self) -> None:
        with open(self.target, "w") as fh:
            fh.write("export A=1")
        script = os.path.join(self.kit, w.LIMIT_SCRIPT)
        self.assertEqual(self.hook(), (0, ""))
        self.assertEqual(self.hook(), (0, ""))
        tmux = os.path.join(self.tmp, "share", "tmux")
        self.assertEqual(self.lines(), ["export A=1", w.env_line(script, w.signed(expected_kb()), tmux)])
        self.assertEqual(os.stat(tmux).st_mode & 0o777, 0o700)
        self.settings('{"session_mb": 1000}')
        self.assertEqual(self.hook(), (0, ""))
        self.assertEqual(self.lines(), ["export A=1", w.env_line(script, w.signed(768000), tmux)])
        r = self.run_command()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn(str(w.signed(768000) * 1024), r.stdout)

    def test_the_limit_carries_the_mark_the_guard_looks_for(self) -> None:
        import memory_guard
        self.assertEqual(w.SIGNED, memory_guard.SIGNED)
        for kb in (49152, 768000, 768659, 768658, expected_kb()):
            self.assertEqual(w.signed(kb) % 1024, w.SIGNED)
            self.assertTrue(kb - 1024 < w.signed(kb) <= kb)
        self.settings('{"session_mb": 64}')                    # the least there is still runs
        self.assertEqual(self.hook(), (0, ""))
        self.assertEqual(self.run_command().returncode, 0)

    def test_no_file_or_no_session_mb_is_the_formula(self) -> None:
        self.settings('{"procs": 100}')
        self.assertEqual(self.hook(), (0, ""))
        self.assertIn(f"{w.LINE_START}{w.signed(expected_kb())};", self.lines()[0])

    def test_reads_and_checks_the_file_as_the_guard_does(self) -> None:
        import memory_guard
        ram_kb = 24 * 1024 * 1024
        for text in ('{}', '{"session_mb": 64}', '{"session_mb": 9000, "floor_mb": 12288}', '{"total_mb": 100}',
                     '{"session_mb": 63}', '{"session_mb": "6000"}', '{"session_mb": true}', '{"session_mb": 1.5}',
                     '{"sesion_mb": 6000}', '{"floor_mb": 12289}', '{"procs": 19}', '[]', '{', ''):
            self.settings(text)
            try:
                want: int | None = memory_guard.read_limits(self.limits, ram_kb * 1024).session // 1024 * 3 // 4
            except memory_guard.LimitsError:
                want = None
            try:
                got: int | None = w.limit_kb(self.limits, ram_kb)
            except ValueError:
                got = None
            self.assertEqual(got, want, text)

    def test_a_bad_settings_file_is_told_and_no_command_runs(self) -> None:
        self.assertEqual(self.hook(), (0, ""))
        for text in ('{"session_mb": "it\'s a lot"}', "{\n"):
            self.settings(text)
            code, err = self.hook()
            self.assertEqual(code, 2)
            self.assertIn(w.LIMITS_FILE, err)
            self.assertEqual(len(self.lines()), 1)
            r = self.run_command()
            self.assertEqual((r.returncode, r.stdout), (1, ""))
            self.assertEqual(len(r.stderr.strip().split("\n")), 1, r.stderr)
            self.assertIn("D-235", r.stderr)

    def test_an_owner_session_gets_nothing(self) -> None:
        self.assertEqual(self.hook({"CLAUDE_ENV_FILE": self.target}), (0, ""))
        self.assertFalse(os.path.exists(self.target))

    def test_a_failure_is_told(self) -> None:
        code, err = self.hook(self.env)
        self.assertEqual(code, 2)
        self.assertIn("CLAUDE_ENV_FILE", err)
        os.remove(os.path.join(self.kit, w.LIMIT_SCRIPT))
        code, err = self.hook()
        self.assertEqual(code, 2)
        self.assertIn("missing", err)
        self.assertEqual(self.run_command().returncode, 1)

    def test_old_reading_positions_are_removed(self) -> None:
        folder = os.path.join(self.config, w.SEEN_DIR)
        os.mkdir(folder)
        for name, age in (("old", w.SEEN_AGE + 60), ("new", 0)):
            path = os.path.join(folder, name)
            open(path, "w").close()
            os.utime(path, (time.time() - age,) * 2)
        self.hook()
        self.assertEqual(os.listdir(folder), ["new"])


class MemoryReportHook(Tmp):
    def setUp(self) -> None:
        super().setUp()
        self.kit = os.path.join(self.tmp, "share", "host-kit", "16")
        os.makedirs(self.kit)
        self.data = os.path.join(self.tmp, "data")
        os.mkdir(self.data)
        with open(os.path.join(self.tmp, "share", "host.json"), "w") as fh:
            json.dump({"data": self.data}, fh)
        self.events = os.path.join(self.data, w.EVENTS_FILE)

    def event(self, path: str = "", end: str = "\n", age: int = 0, **more: object) -> None:
        at = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        line = {"id": "1-1", "at": at, "kind": "ended", "limit": "session", "allowed_mb": 6000, "measured_mb": 6100,
                "session_pid": 4242, "program": "node", "args": "node secret.js --token x", "size_mb": 5900, **more}
        with open(path or self.events, "a") as fh:
            fh.write(json.dumps(line) + end)

    def report(self, agent: str = "", kind: str = "PostToolUse", env: dict[str, str] | None = None) -> str:
        hook = {"session_id": "s-1", "hook_event_name": kind, **({"agent_id": agent} if agent else {})}
        answer, self.broken = w.memory_report(self.env if env is None else env, self.kit, json.dumps(hook), {4242, 7})
        if not answer:
            return ""
        out = json.loads(answer)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], kind)
        return str(out["additionalContext"])

    def test_one_line_with_program_size_and_limit_and_no_command_line(self) -> None:
        self.event()
        text = self.report(kind="PostToolUseFailure")
        for part in ("`node`, 5900 MB", "one session's commands (6000 MB)", "Don't just run it again; find the growth."):
            self.assertIn(part, text)
        self.assertNotIn("secret", text)
        self.assertNotIn("\n", text)
        self.assertEqual(self.report(), "")                  # only new lines

    def test_each_agent_is_told_once(self) -> None:
        self.event()
        self.assertTrue(self.report())
        self.assertTrue(self.report(agent="a1"))
        self.assertEqual(self.report(agent="a1"), "")

    def test_only_this_sessions_recent_ended_events(self) -> None:
        self.event(session_pid=5)
        self.event(kind="would_end")
        self.event(kind="started")
        self.event(age=w.REPORT_AGE + 60)
        self.assertEqual(self.report(), "")

    def test_a_half_written_line_and_the_moved_file(self) -> None:
        self.event(program="first")
        self.assertIn("first", self.report())
        self.event(program="second", end="")
        self.assertEqual(self.report(), "")
        with open(self.events, "a") as fh:
            fh.write("\n")
        os.replace(self.events, self.events + ".1")
        self.event(program="third")
        text = self.report()
        self.assertIn("`second`", text)
        self.assertIn("`third`", text)
        self.assertNotIn("first", text)

    def test_many_are_counted_and_the_other_limits_named(self) -> None:
        for limit, extra in (("total", {}), ("floor", {}), ("procs", {"allowed": 500}), ("session", {}), ("total", {})):
            self.event(limit=limit, program="a b\n`x`", **extra)
        text = self.report()
        self.assertIn("(and 2 more)", text)
        self.assertIn("500 processes", text)
        self.assertIn("`a?b??x?`", text)

    def test_nothing_without_marks_events_or_host_json(self) -> None:
        self.assertEqual(self.report(), "")
        self.event()
        self.assertEqual(self.report(env={}), "")
        os.remove(os.path.join(self.tmp, "share", "host.json"))
        self.assertEqual(self.report(), "")

    def test_a_broken_line_is_told_once_and_hides_nothing(self) -> None:
        with open(self.events, "w") as fh:
            fh.write("{\n")
        self.assertEqual(self.report(), "")
        self.assertIn("not readable", self.broken)
        self.assertEqual((self.report(), self.broken), ("", ""))
        self.event(program="later")
        self.assertIn("`later`", self.report())

    def test_readable_events_beside_a_broken_line_are_told_with_it(self) -> None:
        self.event(program="before")
        with open(self.events, "a") as fh:
            fh.write('[1]\n')
        self.event(program="after")
        answer, broken = w.memory_report(self.env, self.kit, '{"session_id": "s-2"}', {4242})
        out = json.loads(answer)
        for name in ("before", "after"):
            self.assertIn(f"`{name}`", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("not readable", broken)
        self.assertEqual(out["systemMessage"], broken)

    def test_the_exit_code_of_the_wrapper(self) -> None:
        for answer, broken, code, out, err in (("", "", 0, "", ""), ("", "bad", 1, "", "bad\n"), ("{}", "bad", 0, "{}\n", "")):
            with mock.patch.object(w, "memory_report", return_value=(answer, broken)), mock.patch.object(sys, "stdin", StringIO()), \
                    redirect_stdout(StringIO()) as o, redirect_stderr(StringIO()) as e:
                self.assertEqual((w.local_hook("memory-report"), o.getvalue(), e.getvalue()), (code, out, err))

    def test_ancestors_go_from_the_process_up(self) -> None:
        inner = "import os, sys; sys.path.insert(0, sys.argv[1]); import afclaude_host as w; " \
                "found = w.ancestors(os.getpid()); print(os.getpid() in found, os.getppid() in found, 1 in found)"
        # two shells between: the test itself is pid 1 in its private namespace
        r = bash(f"bash -c '\"$PY\" -c \"$CODE\" \"$KIT\"; true'; true",
                 {"PY": sys.executable, "CODE": inner, "KIT": KIT}, "")
        self.assertEqual(r.stdout, "True True False\n", r.stderr)

    def test_the_wrapper_answers_without_docker(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_GUARD_DISABLE": "0"}), mock.patch.object(w.shutil, "which") as which, \
                redirect_stdout(StringIO()) as out, mock.patch.object(sys, "stdin", StringIO("{}")):
            self.assertEqual(w.main(["hook", "session-limit"]), 0)
            self.assertEqual(w.main(["hook", "memory-report"]), 0)
        which.assert_not_called()
        self.assertEqual(out.getvalue(), "")


class Settings(Tmp):
    """The settings entries run as Claude Code runs them (sh -c) against an old kit, a new one and none."""

    def commands(self) -> list[tuple[str, str]]:
        with open(os.path.join(HERE, "claude_home", "settings.json")) as fh:
            hooks = json.load(fh)["hooks"]
        return [(event, h["command"]) for event in ("SessionStart", "PostToolUse", "PostToolUseFailure")
                for g in hooks[event] for h in g["hooks"]]

    def run_all(self, path: str, env: dict[str, str]) -> list[tuple[int, str, str]]:
        out = []
        for _event, command in self.commands():
            r = subprocess.run(["/bin/sh", "-c", command], env={"PATH": path + ":/usr/bin:/bin", **env},
                               capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            out.append((r.returncode, r.stdout, r.stderr))
        return out

    def kit(self, new: bool) -> str:
        """A bin dir with `afclaude` linked into a kit dir, as the install does it."""
        base = tempfile.mkdtemp(dir=self.tmp)
        kit, bindir = os.path.join(base, "kit"), os.path.join(base, "bin")
        os.mkdir(kit)
        os.mkdir(bindir)
        with open(os.path.join(kit, "afclaude"), "w") as fh:
            fh.write('#!/bin/sh\necho "$@"\n')
        os.chmod(os.path.join(kit, "afclaude"), 0o755)
        if new:
            open(os.path.join(kit, "session_limit.sh"), "w").close()
        os.symlink(os.path.join(kit, "afclaude"), os.path.join(bindir, "afclaude"))
        return bindir

    def test_a_new_kit_is_asked(self) -> None:
        self.assertEqual([o for _, o, _ in self.run_all(self.kit(True), self.env)],
                         ["hook session-limit\n", "hook memory-report\n", "hook memory-report\n"])

    def test_old_kit_no_kit_and_owner_session_do_nothing(self) -> None:
        for path, env in ((self.kit(False), self.env), (self.tmp, self.env), (self.kit(True), {})):
            self.assertEqual(self.run_all(path, env), [(0, "", "")] * 3)

    def test_rendered_only_for_a_kit_that_takes_them_and_beside_the_guard_hooks(self) -> None:
        tpl = claudehome.load_templates()
        hook = claudehome.GuardHook("g.sh", "/x/g.sh", "0" * 64, "PreToolUse", "Bash", "bash", 5, None)
        old = json.loads(claudehome.render_settings(tpl, 90, [hook]))["hooks"]
        self.assertEqual(set(old), {"UserPromptSubmit", "PreToolUse"})
        new = claudehome.render_settings(tpl, 90, [hook], memory_hooks=True)
        self.assertEqual(set(json.loads(new)["hooks"]),
                         {"SessionStart", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit", "PreToolUse"})
        host_exec.check_settings(new, {"g.sh": ("bash", {"Bash"})})     # the kit takes exactly this

    def test_the_kit_takes_no_other_line_under_the_new_events(self) -> None:
        for command in ("afclaude hook memory-report", host_exec.MEMORY_COMMAND % "session-limit",
                        host_exec.MEMORY_COMMAND % "memory-report" + "; true"):
            text = json.dumps({"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": command}]}]}})
            with self.assertRaises(SystemExit, msg=command), redirect_stderr(StringIO()), mock.patch.object(host_exec, "log"):
                host_exec.check_settings(text, {})


if __name__ == "__main__":
    unittest.main()
