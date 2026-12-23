#!/usr/bin/env python3
"""Offline tests for permission_prompt.py (D-423): the PermissionRequest hook in a run, outside one, in a subagent
and when its check fails; the settings that wire it; the watch's notice about a call nobody answers. No claude call."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from datetime import timedelta
from unittest import mock

import testenv
import keepalive as ka
import permission_log
import permission_prompt as pp
import store
from test_compaction import SID, Env, assistant, entry, keepalive_msg, owner

HERE = os.path.dirname(os.path.abspath(__file__))
STRANGER = "99999999-0000-4000-8000-000000000009"


def call(ts, uid, tool="Read"):
    return assistant(ts, stop="tool_use", content=[{"type": "tool_use", "id": uid, "name": tool, "input": {}}])


def result(ts, uid):
    return entry("user", ts, message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": uid,
                                                                   "content": "ok"}]})


class Base(Env):
    def ago(self, minutes):
        return self.now - timedelta(minutes=minutes)

    def fired(self, minutes, **kw):
        """A run on record, begun `minutes` ago."""
        st = ka.load_state()
        st.setdefault("handled", {})["w1"] = {"at": self.ago(minutes).isoformat(), "result": "continued-in-place",
                                              "session": SID, **kw}
        ka.save_state(st)

    def talk(self, *more):
        self.write([owner(self.ago(50)), assistant(self.ago(49)), *more])


class Hook(Base):
    def ask(self, raw=None, **kw):
        """One hook call through main() -> (exit code, the decision or None, stderr)."""
        payload = {"session_id": SID, "hook_event_name": "PermissionRequest", "permission_mode": "auto",
                   "tool_name": "Read", "tool_input": {"file_path": "/elsewhere/x.png"}, **kw}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(raw if raw is not None else json.dumps(payload))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pp.main()
        if not out.getvalue():
            return rc, None, err.getvalue()
        got = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(got["hookEventName"], "PermissionRequest")
        self.assertEqual(set(got["decision"]), {"behavior", "message"})      # no interrupt: the turn goes on
        return rc, got["decision"], err.getvalue()

    def test_in_a_run_the_prompt_is_denied(self):
        self.talk(call(self.ago(0), "u1"))
        for kind in ({}, {"kind": "chat"}):                                  # D-417: fired or started in chat, alike
            self.fired(40, **kind)
            rc, d, _ = self.ask()
            self.assertEqual((rc, d), (0, {"behavior": "deny", "message": pp.MESSAGE}), kind)
        self.assertEqual(self.alerts, [])

    def test_a_subagents_prompt_is_denied_too(self):
        """Its payload names the parent session (seen with 2.1.312 and 2.1.356)."""
        self.talk()
        self.fired(40)
        self.assertEqual(self.ask(agent_id="a1b2", agent_type="afclaude-worker")[1]["behavior"], "deny")

    def test_every_refusal_is_logged_and_a_failing_log_changes_nothing(self):
        """D-425: the denial is out before the log is touched."""
        self.talk()
        self.fired(40)
        with mock.patch.object(permission_log, "record") as rec:
            self.ask()
            self.assertEqual(rec.call_args.args[0]["tool_name"], "Read")
            rec.side_effect = OSError("disk full")
            self.assertEqual(self.ask()[:2], (0, {"behavior": "deny", "message": pp.MESSAGE}))
        self.assertEqual(self.alerts, ["a refused permission prompt could not be logged"])

    def test_a_tool_servers_form_is_declined(self):
        self.talk()
        form = json.dumps({"session_id": SID, "hook_event_name": "Elicitation", "mcp_server_name": "x", "message": "Name?"})

        def ask(raw):
            out = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(raw)), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pp.main(), 0)
            return out.getvalue() and json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(ask(form), "")                                      # no run: the owner fills it in
        self.fired(40)
        self.assertEqual(ask(form), {"hookEventName": "Elicitation", "action": "decline"})
        with mock.patch.object(ka, "run_active", side_effect=OSError("x")):
            self.assertEqual(ask(form)["action"], "decline")

    def test_outside_a_run_the_owner_gets_the_prompt(self):
        self.talk(call(self.ago(0), "u1"))
        self.assertEqual(self.ask()[:2], (0, None))                          # a chat
        self.assertEqual(self.ask(session_id=STRANGER)[:2], (0, None))       # another session, no transcript
        self.fired(40)
        self.assertEqual(self.ask(session_id=STRANGER)[:2], (0, None))
        ka.mark_run_stopped(SID, self.ago(5))                                # the run is over
        self.assertEqual(self.ask()[:2], (0, None))
        self.assertEqual(self.alerts, [])

    def test_a_turn_afclaude_started_is_denied_before_its_run_is_on_record(self):
        self.talk(keepalive_msg(self.ago(1)), call(self.ago(0), "u1"))
        self.assertIsNone(ka.run_active(SID, self.now))
        self.assertEqual(self.ask()[1]["behavior"], "deny")
        self.talk(keepalive_msg(self.ago(3)), owner(self.ago(1)), call(self.ago(0), "u1"))   # the owner took over
        self.assertIsNone(self.ask()[1])

    def test_a_failing_check_denies_shows_and_alerts(self):
        self.talk()
        import runner_state
        fails = (mock.patch.object(ka, "run_active", side_effect=store.DBError("the database is locked")),
                 mock.patch.object(runner_state, "load_failed", lambda c=None: "the database is locked"))
        for p in fails:
            self.alerts.clear()
            with p:
                rc, d, err = self.ask()
            self.assertEqual((rc, d["behavior"]), (0, "deny"))
            self.assertIn("the database is locked", d["message"])
            self.assertIn("the database is locked", err)
            self.assertEqual(self.alerts, ["the check for permission prompts failed"])
        for raw in ("not json", "[]", "{}", '{"session_id": "a b"}'):
            self.assertEqual(self.ask(raw=raw)[1]["behavior"], "deny", raw)

    def test_a_log_line_never_reaches_the_answer(self):
        self.talk()
        self.fired(40)
        real = ka.run_active
        with mock.patch.object(ka, "run_active", lambda *a: print("a log line") or real(*a)):
            self.assertEqual(self.ask()[1]["behavior"], "deny")              # the output is still JSON

    def test_it_can_only_deny(self):
        with open(pp.__file__) as fh:
            src = fh.read()
        self.assertEqual(re.findall(r'"behavior": *("?\w+"?)', src), ['"deny"'])
        for word in ("updatedPermissions", "updatedInput", '"allow"'):
            self.assertNotIn(word, src)


class Settings(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, ".claude", "settings.json")) as fh:
            self.group, = json.load(fh)["hooks"]["PermissionRequest"]
        self.hook, = self.group["hooks"]

    def test_every_tool_and_a_failed_hook_blocks(self):
        self.assertNotIn("matcher", self.group)                              # every tool
        self.assertEqual((self.hook["type"], self.hook["onFailure"]), ("command", "block"))
        self.assertGreaterEqual(self.hook["timeout"], 30)

    def test_a_missing_script_counts_as_a_failure(self):
        """python3 exits 2 for a missing script; on this event only another code is a failure (onFailure)."""
        env = dict(os.environ, CLAUDE_PROJECT_DIR="/nonexistent")
        r = subprocess.run(["sh", "-c", self.hook["command"]], env=env, input="{}", capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (1, ""))


class Notices(Base):
    def notices(self):
        conn = store.connect()
        try:
            return [n for n in store.list_notices(conn) if str(n["source"]).startswith(pp.SOURCE)]
        finally:
            conn.close()

    def setUp(self):
        super().setUp()
        conn = store.connect()
        try:
            conn.execute("DELETE FROM notices")
            conn.execute("DELETE FROM agent_runs")
            conn.commit()
        finally:
            conn.close()


class OpenCalls(Notices):
    def look(self):
        return pp.watch_open_calls(SID, self.now)

    def test_the_call_of_23_12_becomes_one_notice(self):
        """Two calls in one message, the first waits for an answer; a worker's report is queued meanwhile."""
        self.talk(call(self.ago(20), "u1"), call(self.ago(20), "u2", "Bash"),
                  entry("queue-operation", self.ago(1), operation="enqueue", content="a report"))
        self.assertEqual((self.look(), self.look()), (1, 0))
        n, = self.notices()
        self.assertEqual(n["source"], "open-call:u1")
        self.assertIn("do several things at once", n["text"])
        self.assertEqual(len(self.alerts), 1)                                # the push, once

    def test_no_notice_for_ordinary_waits(self):
        for name, more in {
                "a 10 min command": [call(self.ago(12), "u1", "Bash")],
                "an answered call": [call(self.ago(30), "u1"), result(self.ago(29), "u1")],
                "background work, the turn is over": [call(self.ago(30), "u1", "Bash"), result(self.ago(30), "u1"),
                                                      assistant(self.ago(29))],
                "a foreground subagent": [call(self.ago(40), "u1", "Agent")],
                "a call cut off by a restart": [call(self.ago(40), "u1"), owner(self.ago(30)), assistant(self.ago(29))],
                "the second of two still going": [call(self.ago(20), "u1", "Bash"), call(self.ago(20), "u2", "Bash"),
                                                  result(self.ago(10), "u1")]}.items():
            self.talk(*more)
            self.assertEqual(self.look(), 0, name)

    def test_a_subagents_call_only_while_its_run_is_open(self):
        self.talk()
        d = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "agent-a1b2.jsonl"), "w") as fh:
            fh.write(json.dumps(dict(call(self.ago(20), "s1", "Bash"), isSidechain=True)) + "\n")
        self.assertEqual(self.look(), 0)                                     # stopped long ago: no open run
        conn = store.connect()
        try:
            pid = store.session_project(conn, SID)["id"]
            conn.execute("INSERT INTO agent_runs(project_id, session_id, agent_id, kind, started_at) VALUES(?,?,?,?,?)",
                         (pid, SID, "a1b2", "subagent", self.ago(30).isoformat()))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self.look(), 1)
        self.assertIn("It wanted to run a command", self.notices()[0]["text"])
        self.assertIn("A helper of the Claude session", self.notices()[0]["text"])

    def test_a_subagent_over_a_clear_is_read_as_one_transcript(self):
        """23.12.: the file under the old session ends in a call whose answer is in the new session's file."""
        old = "88888888-0000-4000-8000-000000000008"
        ka.store_clear_link(old, SID, self.ago(18))
        self.talk()
        conn = store.connect()
        try:
            conn.execute("INSERT INTO agent_runs(project_id, session_id, agent_id, kind, started_at) VALUES(?,?,?,?,?)",
                         (store.session_project(conn, SID)["id"], SID, "a1b2", "subagent", self.ago(30).isoformat()))
            conn.commit()
        finally:
            conn.close()

        def part(sid, *entries):
            main = os.path.join(os.path.dirname(self.path), sid + ".jsonl")
            if sid != SID:
                open(main, "a").close()
            d = os.path.join(main[:-len(".jsonl")], "subagents")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "agent-a1b2.jsonl"), "w") as fh:
                fh.writelines(json.dumps(dict(e, isSidechain=True)) + "\n" for e in entries)

        cut = call(self.ago(20), "s1", "Bash")
        both = [call(self.ago(20), "s1", "Bash"), call(self.ago(20), "s2", "Bash")]
        for name, before, after, hangs in (
                ("goes on", [cut], [result(self.ago(17), "s1"), assistant(self.ago(16))], None),
                ("hangs in a later call", [cut], [result(self.ago(17), "s1"), call(self.ago(16), "s3")], "s3"),
                ("hangs in a call made before the clear", both, [result(self.ago(17), "s1")], "s2"),
                ("a carried copy", [result(self.ago(25), "s0")],
                 [result(self.ago(25), "s0"), call(self.ago(16), "s4")], "s4"),
                ("nothing written since the clear", [call(self.ago(20), "s5", "Bash")], None, "s5")):
            conn = store.connect()
            try:
                conn.execute("DELETE FROM notices")
                conn.commit()
            finally:
                conn.close()
            part(old, *before)
            if after is None:
                os.remove(os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-a1b2.jsonl"))
            else:
                part(SID, *after)
            self.look()
            self.assertEqual([n["source"] for n in self.notices()], [pp.SOURCE + hangs] if hangs else [], name)

    def test_the_notice_is_plain_words_for_any_project_name(self):
        import actions
        for name in ("Finances", "my_project_x"):
            for tool in (*pp.WANTED, "mcp__x__y"):
                title, text = pp.notice(pp.OpenCall("u1", tool, self.now), name, False)
                self.assertEqual(actions.notice_unreadable(title, text), [], (name, tool))

    def test_the_watch_job_looks_and_a_failure_stops_loudly(self):
        self.talk(call(self.ago(20), "u1"))
        testenv.runner_pass(ka, "prompt_watch", now=self.now, session=SID)
        self.assertEqual(len(self.notices()), 1)
        with mock.patch.object(pp, "watch_open_calls", side_effect=ValueError("boom")), \
                mock.patch.object(ka, "fail_stop") as stop:
            testenv.runner_pass(ka, "prompt_watch", now=self.now, session=SID)
        self.assertIn("open-call check failed", " ".join(str(c) for c in stop.call_args_list))


ASKS = "\x1b[1m● Read(/x/a.png)\x1b[0m\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel · Tab to amend\n"
SERVER = " New MCP server found in .mcp.json: x\n ❯ 1. Use this MCP server\n   2. Continue without\n\n Enter to confirm · Esc to reject\n"
MENU = " Which one?\n ❯ 1. This\n   2. That\n\n Enter to select · ↑/↓ to navigate · Esc to cancel\n"
RULE = "─" * 40
BOX = f"● done\n{RULE}\n❯ \n{RULE}\n  ? for shortcuts\n"


class Terminal(Notices):
    """D-424: the look at the terminal: one Escape, then the message to go on; never outside a run."""

    def setUp(self):
        super().setUp()
        self.answered = BOX                                    # what the terminal shows after the Escape
        self.pane, self.kit, self.sent, self.calls, self.slept = ASKS, {"refused": "permission", "why": ""}, [], [], []
        self.waits, self.after = [], entry("user", self.now, message={"role": "user", "content": pp.INTERRUPTED + " for tool use]"})
        self.logged = []

        def host_call(argv, **kw):
            self.calls.append(argv[0] if argv[0] == "tmux-refuse" else argv[1])
            out = self.pane.pop(0) if isinstance(self.pane, list) else self.pane
            if argv[0] == "tmux-refuse":
                if isinstance(self.kit, Exception):
                    raise self.kit
                self.write_more(self.after)
                if self.kit["refused"]:
                    self.pane = self.answered
                return subprocess.CompletedProcess(argv, 0, json.dumps(self.kit), "")
            return subprocess.CompletedProcess(argv, 0 if out is not None else 1, out or "", "")

        def idle(sid, now, send):
            if self.waits:
                return self.waits.pop(0), now
            return None, send("send-keys", lambda again=False: None)
        for target, name, new in ((ka.host, "run_on_host", host_call), (ka, "send_to_idle", idle), (ka, "tmux_name", lambda s: "afc-x"),
                                  (ka, "launch_cwd", lambda *a: "/p"), (pp.time, "sleep", self.slept.append),
                                  (permission_log, "record", lambda payload, now: self.logged.append(payload))):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        # no patch: its cleanup runs after Env's tearDown and would put Env's fake back for every later module
        ka.fire = lambda sid, cwd, text, plan, **kw: self.sent.append((plan, kw["prompt"], text)) or (0, "", "")
        self.fired(30)
        self.asked = [call(self.ago(2), "u1"), call(self.ago(2), "u2", "Bash")]
        self.talk(*self.asked)
        self.silent()

    def silent(self, seconds=120):
        t = self.now.timestamp() - seconds
        os.utime(self.path, (t, t))

    def write_more(self, *more):
        with open(self.path, "a") as fh:
            fh.write("".join(json.dumps(e) + "\n" for e in more))

    def look(self):
        return pp.watch_pane(SID, self.now)

    def test_the_prompt_is_refused_and_the_session_told_to_go_on(self):
        self.waits = ["a turn is running"]
        self.assertEqual(self.look(), "refused a permission prompt")
        self.assertEqual(self.calls, ["capture-pane", "capture-pane", "tmux-refuse", "capture-pane"])
        self.assertEqual([s[:2] for s in self.sent], [("send-keys", "prompt_refused")])
        n, = self.notices()
        self.assertIn("said no and the work goes on", n["text"])
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual([(p["tool_name"], p["session_id"]) for p in self.logged], [("Read", SID)])

    def test_a_session_that_goes_on_by_itself_gets_no_message(self):
        self.after = assistant(self.now)
        self.assertEqual(self.look(), "refused a permission prompt")
        self.assertEqual(self.sent, [])

    def test_nothing_is_done_when(self):
        def case(name, **kw):
            with self.subTest(name):
                self.calls.clear()
                for k, v in kw.items():
                    setattr(self, k, v)
                self.assertEqual(self.look(), "")
                self.assertEqual((self.sent, self.notices(), self.alerts), ([], [], []))
        case("the box is there", pane=BOX)
        case("tmux session gone", pane=None)
        case("somebody chooses", pane=[ASKS, ASKS.replace("❯ 1. Yes", "  1. Yes").replace("  2. No", "❯ 2. No")])
        self.assertNotIn("tmux-refuse", self.calls)
        case("the owner is at the terminal", pane=ASKS, kit={"refused": None, "why": "in use"})
        self.silent(5)
        case("the session just wrote")
        self.assertEqual(self.calls, [])
        self.silent()
        with mock.patch.object(pp, "unattended", return_value=False):
            case("no run")
        self.assertEqual(self.calls, [])

    def test_an_older_kit_or_another_menu_gets_a_notice_after_three_minutes(self):
        for n, (pane, kit) in enumerate(((ASKS, ka.host.HostKitError("no such command")), (MENU, None))):
            self.pane, self.kit = pane, kit
            self.talk(*self.asked)
            self.silent()
            self.assertEqual((self.look(), len(self.notices())), ("", n))    # two minutes
            self.talk(call(self.ago(4), "u" + str(len(pane))))
            self.silent()
            self.assertIn("got a notice", self.look())
        self.assertEqual((len(self.notices()), len(self.alerts), self.sent), (2, 2, []))

    def test_the_question_about_a_tool_server_at_a_start(self):
        os.remove(self.path)
        self.pane, self.kit = SERVER, {"refused": "server", "why": ""}
        with mock.patch.object(self, "write_more"):
            self.assertEqual(self.look(), "refused a server prompt")
            self.pane = SERVER                                 # the session started again a minute later
            self.now += timedelta(minutes=1)
            self.assertEqual(self.look(), "refused a server prompt")
            self.assertEqual((len(self.notices()), len(self.alerts)), (1, 1))
            self.pane = SERVER
            self.kit = ka.host.HostKitError("no such command")
            self.assertIn("the owner got a notice", self.look())
            self.look()
        self.assertEqual((len(self.notices()), self.sent), (2, []))

    def test_a_prompt_that_stays_open_gets_one_escape_and_an_honest_notice(self):
        self.after, self.answered = {"type": "system"}, ASKS
        self.assertIn("still open after the Escape", self.look())
        n, = self.notices()
        self.assertIn("the question is still open", n["text"])
        self.calls.clear()
        self.now += timedelta(minutes=1)
        self.assertEqual(self.look(), "")
        self.assertNotIn("tmux-refuse", self.calls)
        self.assertEqual((len(self.notices()), len(self.alerts), self.sent, self.logged), (1, 1, [], []))

    def test_the_answer_is_told_after_an_earlier_notice_too(self):
        pp.watch_open_calls(SID, self.now, timedelta(0))
        self.look()
        self.assertEqual([("goes on" in n["text"]) for n in self.notices()], [False, True])

    def test_a_session_left_standing_is_said_loudly(self):
        with mock.patch.object(ka, "fire", return_value=(1, "", "no such session")), mock.patch.object(ka, "fail_stop") as stop:
            testenv.runner_pass(ka, "prompt_watch", now=self.now, session=SID)
        self.assertIn("could not tell the session to go on", self.notices()[0]["text"])
        self.assertIn("look for an open prompt failed", str(stop.call_args_list))

    def test_a_session_somebody_keeps_busy_is_given_up(self):
        self.waits = ["the owner types"]
        with mock.patch.object(pp, "GO_ON_WITHIN", -1.0):
            self.assertIn("not told to go on: the owner types", self.look())
        self.assertIn("could not tell", self.notices()[0]["text"])

    def test_the_notices_are_plain_words(self):
        import actions
        for name in ("Finances", "my_project_x"):
            for goes_on in (True, False):
                for tool in (*pp.WANTED, None):
                    got = pp.refused_notice(tool if tool is None else pp.OpenCall("u", tool, self.now), name, False, goes_on)
                    self.assertEqual(actions.notice_unreadable(*got), [], (name, tool))
            self.assertEqual(actions.notice_unreadable(*pp.server_open_notice(name)), [])
            for subagent in (True, False):
                self.assertEqual(actions.notice_unreadable(*pp.still_open_notice(name, subagent)), [])


class Dialog(unittest.TestCase):
    """The pane check before the one Escape (D-424); its cases are in test_host_kit.py (tmux_refuse)."""

    def test_the_kit_has_the_same_check(self):
        import ast
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        found = []
        for path in ("permission_prompt.py", os.path.join("docker", "host-kit", "host_exec.py")):
            with open(os.path.join(here, path)) as fh:
                fn = next(n for n in ast.parse(fh.read()).body if isinstance(n, ast.FunctionDef) and n.name == "refusable_dialog")
            found.append([ast.dump(n) for n in fn.body[1:]])          # without the docstring
        self.assertEqual(found[0], found[1])


if __name__ == "__main__":
    unittest.main()
