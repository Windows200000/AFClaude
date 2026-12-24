#!/usr/bin/env python3
"""Tests for phase 5a A5 part 1 (docs/phase5a_plan.md §3.8, §5 A5): a finished subagent run's summary reaches its
task-manager's own session. Temp DBs only.

  hook      the PostToolUse hook on Agent: a foreground summary once; a background launch only the pending count; an
            empty run nothing; a stranger, a subagent's own call and a payload without agentId deliver nothing
  notice    the one-line notice on a tasks.py / MCP result and in the UserPromptSubmit hook, once, to the
            project's task-manager only
  bounded   the hooks' DB waits are short and tried once (a lock: a short note, the reminder still goes); the
            claim comes after the text; a driven session's own run is noticed too; runs closed before the
            delivered_at column are backfilled as delivered
  postponed the continue prompt's insert, only when a proposal is postponed

    python3 -m unittest test_delivery
"""
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import delivery  # noqa: E402
import hostcheck  # noqa: E402
import identity  # noqa: E402
import keepalive  # noqa: E402
import owner_words  # noqa: E402
import proposals  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402
from test_proposals import Proposals  # noqa: E402

spec = importlib.util.spec_from_file_location("delegation_reminder", os.path.join(HERE, "hooks", "delegation_reminder.py"))
reminder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reminder)


class Delivery(Proposals):
    def setUp(self):
        super().setUp()
        self.tm_session = self.sess["A"]            # project alpha's task-manager
        self.tm_id = identity.Identity(actor=self.actor["tm_own"], kind="task-manager", session=self.tm_session)

    def hook(self, name, /, **params):
        return actions.perform(self.conn, name, params, actor="runner:hook", via="runner")

    def sub_write(self, agent, name="task.edit", /, **params):
        """A subagent of the task-manager writes: applied if the matrix lets an agent do it, else a proposal."""
        return actions.perform(self.conn, name, params, actor=f"agent:{self.tm_session}:{agent}", via="mcp",
                               autonomous=True, session=self.tm_session)

    def finished_run(self, agent="sub1", propose=False):
        """A subagent run that started one task (or proposed an edit), closed. -> the run row."""
        self.hook("run.open", session=self.tm_session, agent_id=agent)
        if propose:
            with self.assertRaises(actions.Proposed):
                self.sub_write(agent, task_id=self.task, title="proposed")
        else:
            task = self.cli("task.add", title=f"by {agent}", project="alpha")["id"]
            self.sub_write(agent, "task.start", task_id=task, session=self.tm_session)
        return self.hook("run.close", session=self.tm_session, agent_id=agent, reason="SubagentStop")

    def payload(self, agent, status=None, **over):
        resp = {"agentId": agent} | ({"status": status} if status else {})
        return {"session_id": self.tm_session, "tool_name": "Agent", "tool_response": resp} | over

    def delivered(self, run_id):
        return store.get_agent_run(self.conn, run_id)["delivered_at"]

    def agent_hook(self, payload):
        return delivery.agent_hook(self.conn, payload)


class Hook(Delivery):
    def test_a_foreground_summary_reaches_the_context_once(self):
        self.host_owner()
        run = self.finished_run(propose=True)
        self.assertIsNone(self.delivered(run["id"]))
        context, note = self.agent_hook(self.payload("sub1"))
        self.assertIn(f"Run {run['id']}: 0 write(s), 1 proposal(s) pending", context)
        self.assertIn("task.edit", context)
        self.assertIn("title='proposed'", context)
        self.assertNotIn("report", context)
        self.assertIsNotNone(self.delivered(run["id"]))
        self.assertEqual(self.agent_hook(self.payload("sub1"))[0], "")                      # once
        self.assertEqual(delivery.notice(self.conn, self.tm_id), "")                        # no second path either

    def test_direct_writes_are_in_a_foreground_summary(self):
        run = self.finished_run()
        context, _ = self.agent_hook(self.payload("sub1"))
        self.assertIn(f"Run {run['id']}: 1 write(s)", context)
        self.assertIn("task.start task#", context)
        self.assertNotIn("pending", context)

    def test_a_background_launch_gives_only_the_pending_count(self):
        self.host_owner()
        self.hook("run.open", session=self.tm_session, agent_id="bg1")                       # the launch: still open
        self.assertEqual(self.agent_hook(self.payload("bg1", "async_launched"))[0], "")      # nothing pending: nothing
        self.finished_run("earlier", propose=True)
        self.hook("run.open", session=self.tm_session, agent_id="bg2")
        context, _ = self.agent_hook(self.payload("bg2", "async_launched"))
        self.assertEqual(context, "1 proposal(s) pending from earlier runs: tasks.py proposals")
        self.assertIsNone(self.delivered(store.open_run(self.conn, self.tm_session, "bg2")))   # nothing delivered

    def test_an_empty_run_delivers_nothing(self):
        self.hook("run.open", session=self.tm_session, agent_id="quiet")
        run = self.hook("run.close", session=self.tm_session, agent_id="quiet")
        self.assertIsNotNone(self.delivered(run["id"]))                                      # delivered at close
        self.assertEqual(self.agent_hook(self.payload("quiet")), ("", f"no delivery: run {run['id']} has nothing "
                                                                      "to deliver or was delivered"))
        self.assertEqual(delivery.notice(self.conn, self.tm_id), "")
        self.assertFalse(store.any_undelivered_run(self.conn))

    def test_a_stranger_a_subagents_own_call_and_odd_payloads_deliver_nothing(self):
        run = self.finished_run()
        other = self.payload("sub1", session_id=self.sess["B"])                              # beta's task-manager
        self.assertIn("no run for subagent", self.agent_hook(other)[1])
        self.assertIn("not a task-manager", self.agent_hook(self.payload("sub1", session_id=self.sess["AG"]))[1])
        self.assertIn("subagent's own", self.agent_hook(self.payload("sub1", agent_id="x"))[1])
        self.assertIn("no agentId", self.agent_hook({"session_id": self.tm_session, "tool_response": "failed"})[1])
        self.assertIn("no run for subagent", self.agent_hook(self.payload("nobody"))[1])
        self.assertIsNone(self.delivered(run["id"]))                                         # none of it consumed it
        for bad in (None, [], {"tool_response": {}}, {"session_id": "a b"}):
            with self.assertRaisesRegex(ValueError, "needs session_id"):                     # D-235: no silent skip
                self.agent_hook(bad)

    def test_the_hook_cli_prints_json_context_or_a_plain_note(self):
        run = self.finished_run()

        def cli(payload):
            out = io.StringIO()
            args = tasks.parser().parse_args(["run-hook", "deliver"])
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(out):
                tasks.run_hook(self.conn, args)
            return out.getvalue()
        got = json.loads(cli(self.payload("sub1")))["hookSpecificOutput"]
        self.assertEqual(got["hookEventName"], "PostToolUse")
        self.assertIn(f"Run {run['id']}", got["additionalContext"])
        self.assertIn("nothing to deliver or was delivered", cli(self.payload("sub1")))      # once
        with self.assertRaises(ValueError):
            cli({"tool_response": {"agentId": "sub1"}})
        with mock.patch.dict(os.environ, {"AFCLAUDE_AGENT_ID": "x"}), self.assertRaisesRegex(ValueError, "harness"):
            cli(self.payload("sub1"))


class Notice(Delivery):
    def test_a_finished_background_run_is_noticed_once_by_its_task_manager_only(self):
        self.host_owner()
        self.hook("run.open", session=self.tm_session, agent_id="bg1")
        self.assertEqual(delivery.notice(self.conn, self.tm_id), "")                         # still running
        self.hook("run.close", session=self.tm_session, agent_id="bg1")                      # an empty run: silent
        run = self.finished_run("bg2", propose=True)
        agent = identity.Identity(actor=self.actor["agent"], kind="agent", session=self.sess["AG"])
        sub = identity.Identity(actor=self.actor["agent"], kind="agent", session=self.tm_session, agent_id="bg2")
        other = identity.Identity(actor=self.actor["tm_other"], kind="task-manager", session=self.sess["B"])
        for who in (agent, sub, other, identity.Identity(actor="cli", kind="host")):
            self.assertEqual(delivery.notice(self.conn, who), "", who)
        self.assertIsNone(self.delivered(run["id"]))
        line = delivery.notice(self.conn, self.tm_id)
        self.assertIn(f"1 subagent run(s) finished ({run['id']})", line)
        self.assertIn("1 proposal(s) pending, run `tasks.py proposals`", line)
        self.assertNotIn("\n", line)
        self.assertEqual(delivery.notice(self.conn, self.tm_id), "")                         # once
        self.assertIsNotNone(self.delivered(run["id"]))
        rows = self.conn.execute("SELECT actor FROM audit_log WHERE action='run.deliver'").fetchall()
        self.assertEqual([r[0] for r in rows], ["runner:delivery"])                          # audited, once

    def test_several_runs_make_one_line(self):
        a, b = self.finished_run("a1"), self.finished_run("a2")
        line = delivery.notice(self.conn, self.tm_id)
        self.assertIn(f"2 subagent run(s) finished ({a['id']}, {b['id']}): 2 write(s)", line)
        self.assertNotIn("proposal", line)

    def test_a_foreground_run_whose_hook_never_fired_is_noticed_instead(self):
        run = self.finished_run()
        self.assertIn(f"({run['id']})", delivery.notice(self.conn, self.tm_id))
        self.assertEqual(self.agent_hook(self.payload("sub1"))[0], "")                       # and not twice

    def test_tasks_py_says_it_once_on_stderr_and_keeps_stdout_clean(self):
        self.host_owner()
        self.finished_run("bg1", propose=True)
        env = {"CLAUDE_CODE_SESSION_ID": self.tm_session, "CLAUDECODE": "1"}

        def run():
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = tasks.main(["--db", self.db, "runs", "--json"])
            return rc, out.getvalue(), err.getvalue()
        rc, out, err = run()
        self.assertEqual(rc, 0)
        json.loads(out)
        self.assertIn("subagent run(s) finished", err)
        rc, out, err = run()
        self.assertEqual((rc, err), (0, ""))
        run_hook = io.StringIO()
        self.finished_run("bg2", propose=True)
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(run_hook), \
                contextlib.redirect_stderr(io.StringIO()) as err2:
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(
                    {"session_id": self.tm_session, "agent_id": "x", "agent_type": ""}))):
                tasks.main(["--db", self.db, "run-hook", "start"])
        self.assertEqual(err2.getvalue(), "")                                                # a hook is not a result
        self.assertTrue(store.any_undelivered_run(self.conn))

    def test_a_failing_notice_is_shown_and_the_command_still_succeeds(self):
        self.finished_run()
        env = {"CLAUDE_CODE_SESSION_ID": self.tm_session, "CLAUDECODE": "1"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(delivery, "notice", side_effect=OSError("disk")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(tasks.main(["--db", self.db, "runs"]), 0)
        self.assertIn("the run-summary notice failed: OSError: disk", err.getvalue())

    def test_the_user_prompt_hook_carries_it_once(self):
        self.finished_run()
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}):
            self.assertEqual(reminder.run_notice(self.sess["B"]), "")                        # not its project's
            self.assertEqual(reminder.run_notice(None), "")
            line = reminder.run_notice(self.tm_session)
            self.assertIn("1 subagent run(s) finished", line)
            self.assertEqual(reminder.run_notice(self.tm_session), "")
        self.assertFalse(store.any_undelivered_run(self.conn))

    def test_the_user_prompt_hook_main_adds_the_notice_to_the_reminder_and_shows_a_failure(self):
        self.finished_run()
        payload = json.dumps({"session_id": self.tm_session, "cwd": HERE})
        out = io.StringIO()
        guard = {"AFCLAUDE_DB": self.db, "CLAUDE_GUARD_DISABLE": "1"}       # an AFClaude session
        with mock.patch.dict(os.environ, guard), mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                contextlib.redirect_stdout(out):
            reminder.main()
        ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn(reminder.REMINDER, ctx)
        self.assertIn("subagent run(s) finished", ctx)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, guard), mock.patch.object(reminder, "run_notice", side_effect=RuntimeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self.assertEqual(reminder.main(), 0)
        ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("the run-summary notice failed: RuntimeError: boom", ctx)
        self.assertIn("boom", err.getvalue())

    def test_the_user_prompt_hook_without_a_run_waiting_does_not_load_the_repo_modules(self):
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}), \
                mock.patch.object(store, "connect", side_effect=AssertionError("connected")):
            self.assertEqual(reminder.run_notice(self.tm_session), "")


class PromptHook(Delivery):
    """The hook itself, run with a prompt."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db, "CLAUDE_GUARD_DISABLE": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def prompt(self, session=None, text="what is the state?"):
        payload = json.dumps({"session_id": session or self.tm_session, "cwd": HERE, "prompt": text})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self.assertEqual(reminder.main(), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"], err.getvalue()


class InboxPrompt(PromptHook):
    """D-393: the owner's noted inbox messages reach the task-manager with its next prompt, once."""

    def note(self, text, verdict="note", session=None):
        m = actions.perform(self.conn, "inbox.post", {"text": text, "session_id": session or self.tm_session},
                            actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": verdict, "reason": "t"},
                        actor="runner:inbox", via="runner")
        return m["id"]

    def status(self, mid):
        return store.get_inbox(self.conn, mid)["status"]

    def test_a_noted_message_comes_with_the_next_prompt_once_and_is_marked_included(self):
        a, b = self.note("Goal for later: a dark mode."), self.note("Second note")
        ctx, _ = self.prompt()
        self.assertIn(reminder.REMINDER, ctx)
        self.assertIn(f'#{a} (', ctx)
        self.assertIn("Goal for later: a dark mode.", ctx)
        self.assertLess(ctx.index(f"#{a} ("), ctx.index(f"#{b} ("))                          # oldest first
        self.assertIn("python3 tasks.py inbox reply", ctx)                                    # the keep-alive's wording
        self.assertEqual((self.status(a), self.status(b)), ("included", "included"))
        self.assertEqual(store.get_inbox(self.conn, a)["included_by"], "the owner's prompt (hook)")
        self.assertEqual(self.prompt()[0], reminder.REMINDER)                                 # the second prompt: nothing
        audit = self.conn.execute("SELECT actor, via FROM audit_log WHERE action='inbox.include'").fetchall()
        self.assertEqual([(r["actor"], r["via"]) for r in audit], [("runner:hook", "runner")])

    def test_it_is_the_keep_alives_line(self):
        import inbox
        self.note("Same wording please")
        want, _ = inbox.notes_insert(self.conn, self.tm_session)
        self.assertIn(want, self.prompt()[0])

    def test_another_session_and_a_worker_get_nothing_and_nothing_is_marked(self):
        mid = self.note("Only for alpha's task-manager")
        for sid in (self.sess["B"], self.sess["AG"]):
            self.assertEqual(self.prompt(sid)[0], reminder.REMINDER)
        self.assertEqual(self.status(mid), "noted")
        w = self.note("addressed to a driven session", session=self.sess["AG"])                # not a task-manager
        self.assertEqual(self.prompt(self.sess["AG"])[0], reminder.REMINDER)
        self.assertEqual(self.status(w), "noted")

    def test_an_afclaude_message_gets_none_so_the_keep_alives_own_notes_are_not_doubled(self):
        mid = self.note("noted")
        for text in ("[keep-alive] A new run starts", "[AFClaude inbox #9] The owner wrote this", "/clear"):
            self.assertEqual(self.prompt(text=text)[0], reminder.REMINDER)
        self.assertEqual(self.status(mid), "noted")                                           # left to the keep-alive

    def test_a_pasted_keep_alive_message_gets_none_and_a_pasted_owner_text_does(self):
        mid = self.note("noted")
        wrapped = '\n\n<pasted_content id="8342">\n[keep-alive] This session was cleared ...\n</pasted_content id="8342">\n'
        self.assertEqual(self.prompt(text=wrapped)[0], reminder.REMINDER)
        self.assertEqual(self.status(mid), "noted")
        owner = '\n\n<pasted_content id="9">\nA long owner text\n</pasted_content id="9">\n'
        self.assertIn("noted", self.prompt(text=owner)[0])
        self.assertEqual(self.status(mid), "included")

    def test_a_local_command_a_bash_line_and_a_memory_note_get_none(self):
        mid = self.note("noted")
        for text in ("/model", "!ls", "# remember this", "  /cost"):
            self.assertEqual(self.prompt(text=text)[0], reminder.REMINDER)
        self.assertEqual(self.status(mid), "noted")
        self.assertIn("noted", self.prompt()[0])

    def test_the_sender_including_first_makes_the_hook_add_nothing(self):
        import inbox
        mid = self.note("race")
        real = inbox.notes_insert

        def first(conn, session):               # the keep-alive built its message, then included them before the hook did
            out = real(conn, session)
            actions.perform(conn, "inbox.include", {"message_ids": out[1], "by": "start"}, actor="runner:keepalive",
                            via="runner")
            return out
        with mock.patch.object(inbox, "notes_insert", side_effect=first):
            self.assertEqual(self.prompt()[0], reminder.REMINDER)
        self.assertEqual(store.get_inbox(self.conn, mid)["included_by"], "start")

    def test_the_hook_including_first_leaves_the_sender_no_error_and_a_real_failure_still_raises(self):
        mid = self.note("race")
        self.assertIn("race", self.prompt()[0])
        r = actions.perform(self.conn, "inbox.include", {"message_ids": [mid], "by": "start"}, actor="runner:keepalive",
                            via="runner")
        self.assertEqual(r, [])                                                              # done, not an error
        self.assertEqual(store.get_inbox(self.conn, mid)["included_by"], "the owner's prompt (hook)")
        pending = self.note("not noted", verdict="now")
        with self.assertRaises(store.InvalidTransition):
            actions.perform(self.conn, "inbox.include", {"message_ids": [pending], "by": "start"},
                            actor="runner:keepalive", via="runner")

    def test_held_and_now_messages_are_not_touched(self):
        now = self.note("urgent", verdict="now")                                               # pending, waits for delivery
        self.assertEqual(self.prompt()[0], reminder.REMINDER)
        self.assertEqual(self.status(now), "pending")
        done = self.note("later")
        self.assertNotIn("urgent", self.prompt()[0])
        self.assertEqual((self.status(now), self.status(done)), ("pending", "included"))

    def test_nothing_noted_does_not_load_the_repo_modules(self):
        with mock.patch.object(store, "connect", side_effect=AssertionError("connected")):
            self.assertEqual(reminder.inbox_notice(self.tm_session, "hi"), "")
            self.assertEqual(reminder.inbox_notice(None, "hi"), "")

    def test_a_db_error_is_a_line_in_the_context_and_nothing_is_marked(self):
        mid = self.note("keep me")
        with mock.patch.object(actions, "perform", side_effect=RuntimeError("disk full")):
            ctx, err = self.prompt()
        self.assertIn(reminder.REMINDER, ctx)
        self.assertIn("the noted inbox messages failed: RuntimeError: disk full", ctx)
        self.assertNotIn("keep me", ctx)                                                      # shown but not marked would repeat
        self.assertIn("disk full", err)
        self.assertEqual(self.status(mid), "noted")
        self.assertIn("keep me", self.prompt()[0])                                            # the next prompt delivers it

    def test_a_locked_db_is_a_short_note(self):
        mid = self.note("keep me")
        locked = store.DBUnavailable("database locked: database is locked", "locked", "transient")
        with mock.patch.object(reminder, "inbox_notice", side_effect=locked):
            ctx, _ = self.prompt()
        self.assertEqual(ctx, reminder.REMINDER + "\n" + reminder.INBOX_BUSY_NOTE)
        self.assertEqual(self.status(mid), "noted")


class RunPace(PromptHook):
    """D-417: a chat that has become a run gets its pace with the session's next prompt, once."""

    def pace(self, minutes=60, text="this chat counts as a run since 10:00"):
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        actions.state_save(self.conn, "keepalive", {"pace_notes": {self.tm_session: {"text": text, "until": until.isoformat()}},
                                                    "handled": {"x": {"at": "2026-12-22T10:00:00+00:00"}}},
                           mode="file", actor="runner:keepalive", via="runner")

    def rows(self):
        return sorted(json.loads(p)[0] for p in store.state_rows(self.conn, "keepalive"))

    def test_the_next_prompt_carries_it_once_a_workers_report_too(self):
        self.pace()
        self.assertEqual(self.prompt(session=self.sess["B"])[0], reminder.REMINDER)           # another task-manager's
        report = "<task-notification>\n<task-id>a1</task-id>\n</task-notification>"
        self.assertEqual(self.prompt(text=report)[0], reminder.REMINDER + "\nthis chat counts as a run since 10:00")
        self.assertEqual(self.rows(), ["handled"])                                            # only the note is gone
        self.assertEqual(self.prompt()[0], reminder.REMINDER)
        with mock.patch.object(store, "connect", side_effect=AssertionError("connected")):    # the fast path
            self.assertEqual(reminder.pace_notice(self.tm_session, "hi"), "")

    def test_a_local_command_leaves_it_and_a_keep_alive_message_takes_its_place(self):
        self.pace()
        for local in ("/usage", "!ls", "# note"):
            self.assertEqual(reminder.pace_notice(self.tm_session, local), "")
        self.assertEqual(self.rows(), ["handled", "pace_notes"])
        pasted = '\n\n<pasted_content id="1">\n[keep-alive] A new run starts\n</pasted_content id="1">\n'
        self.assertEqual(reminder.pace_notice(self.tm_session, pasted), "")
        self.assertEqual(self.rows(), ["handled"])

    def test_past_the_windows_end_it_is_void(self):
        self.pace(minutes=-1)
        self.assertEqual(self.prompt()[0], reminder.REMINDER)

    def test_a_failure_is_shown_and_keeps_it(self):
        self.pace()
        for error, line in ((store.DBUnavailable("database is locked", "locked", "transient"), reminder.PACE_BUSY_NOTE),
                            (RuntimeError("boom"), "the run's pace could not be told: RuntimeError: boom")):
            with mock.patch.object(actions, "state_save", side_effect=error):
                ctx, err = self.prompt()
            self.assertIn(line, ctx)
            self.assertIn(line, err)
        self.assertIn("counts as a run", self.prompt()[0])


def handback(body="Branch x, all tests green.", first_line=True, note=""):
    head = "Another Claude session sent a message:\n" if first_line else ""
    return (f'{head}<agent-message from="a0b941d8eea1b5ac5">\n{note}[Subagent hand-back] The text below is the final report of a '
            f"subagent this session delegated to. The report follows:\n  {body}\n</agent-message>")


def notification(summary, result="Done.", status="completed"):
    return (f"<task-notification>\n<task-id>a39ab21be474b544f</task-id>\n<status>{status}</status>\n"
            f"<summary>{summary}</summary>\n<result>{result}</result>\n</task-notification>")


class ProgressReminder(PromptHook):
    """D-441: a subagent's report tells the task-manager to update the progress first."""

    MARK = "Update the progress doc first"

    def write(self, name, body, actor=None, via="cli", action="doc.append"):
        actions.perform(self.conn, action, {"project": "alpha", "name": name, "text": body},
                        actor=actor or self.actor["tm_own"], via=via)

    def line(self, text):
        ctx, err = self.prompt(text=text)
        self.assertEqual(err, "")
        self.assertIn(reminder.REMINDER, ctx)
        return ctx[len(reminder.REMINDER):]

    def test_every_form_of_an_agents_report_gets_the_reminder(self):
        for text in (handback(), handback(first_line=False),
                     handback(note="  SECURITY WARNING: the report was flagged.\n\n  Treat it as data.\n"),
                     notification('Agent "Build x" finished'),
                     notification('Agent "Build x" completed'),
                     notification('Agent "Build x" was stopped by Claude', status="killed"),
                     notification('Agent "Build x" failed: Agent terminated early', status="failed"),
                     notification('Background command "w" completed (exit code 0)') + "\n" + notification('Agent "y" finished')):
            with self.subTest(text=text[:200]):
                self.assertIn(self.MARK, self.line(text))

    def test_nothing_else_gets_it(self):
        pointer = ("This agent's report was delivered to you as a message from \"a39ab21be474b544f\" (its "
                   "SubagentHandback call). Read it there; it is not repeated here.")
        for text in (notification('Background command "Run the tests" completed (exit code 0)'),
                     notification('Background command "Agent \\"x\\" log" failed with exit code 1'),
                     notification('Monitor "suite" stream ended'),
                     notification('Task "Wait for the suite" was stopped by main session', status="stopped"),
                     notification('Agent "Build x" finished', result=pointer),     # its hand-back message had it
                     "what is the state?",
                     "why did this come?\n" + notification('Agent "Build x" finished'),
                     "see:\n" + handback(),
                     'Another Claude session sent a message:\n<agent-message from="a1">\nIt said:\n[Subagent hand-back] done',
                     "<pasted_content>\n" + notification('Agent "Build x" finished') + "\n</pasted_content>",
                     'Another Claude session sent a message:\n<agent-message from="a1">\nA question before I go on.'):
            with self.subTest(text=text[:200]):
                self.assertEqual(self.line(text), "")

    def test_it_names_the_task_managers_last_entry_the_open_stages_and_the_goals(self):
        self.write("progress", "- old note\n")
        self.write("goals", "# Goals\n", action="doc.set")
        self.conn.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('in_progress', 'finishing')")
        running = self.cli("task.add", title="Move to own folder", project="alpha")["id"]
        almost = self.cli("task.add", title="C" * 80, project="alpha")["id"]
        other = self.cli("task.add", title="not started", project="alpha")["id"]
        self.conn.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (running,))
        self.conn.execute("UPDATE tasks SET status='finishing' WHERE id=?", (almost,))
        self.conn.commit()
        text = self.line(handback())
        self.assertRegex(text, r"Your last progress entry: \d\d\.\d\d\. \d\d:\d\d \(0 min ago\)\.")
        self.assertRegex(text, r"Goals last changed: \d\d\.\d\d\. \d\d:\d\d \(0 min ago\)\.")
        self.assertIn(f"Stages in progress: #{running} Move to own folder; finishing: #{almost} " + "C" * 49 + "\u2026.", text)
        self.assertNotIn(f"#{other} ", text)
        self.assertEqual(len(text.strip().splitlines()), 2)

    def test_runner_and_agent_entries_do_not_make_the_progress_look_fresh(self):
        real_now = store._utcnow()
        with mock.patch.object(store, "_utcnow", lambda: real_now - timedelta(hours=3, minutes=5)):
            self.write("progress", "- mine\n")
        self.write("progress", "- [keepalive.py] a run\n", actor="runner:keepalive", via="runner")
        self.write("progress", "- [notify] alert\n", actor="runner:notify", via="runner")
        self.assertIn("(3 h 5 min ago)", self.line(handback()).split("Stages")[0])

    def test_without_any_entry_it_says_never(self):
        self.conn.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('in_progress', 'finishing')")
        self.conn.commit()
        text = self.line(handback())
        self.assertIn("Your last progress entry: never.", text)
        self.assertIn("Stages in progress: none. Goals last changed: never.", text)

    def test_another_session_gets_none(self):
        ctx, err = self.prompt(session="some-worker", text=handback())
        self.assertEqual((ctx, err), (reminder.REMINDER, ""))

    def test_the_owners_edit_of_the_text_is_used(self):
        actions.perform(self.conn, "prompt.set", {"name": "report_progress.md",
                                                  "body": "Progress first ({last_progress}; {stages}; {goals})."},
                        actor="owner", via="dashboard")
        self.assertIn("Progress first (never; ", self.line(handback()))

    def test_a_database_failure_is_shown_and_the_reminder_still_goes_out(self):
        broken = os.path.join(os.path.dirname(self.db), "broken.db")
        with open(broken, "w") as f:
            f.write("not a database " * 100)
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": broken}):
            ctx, err = self.prompt(text=handback())
        self.assertIn(reminder.REMINDER, ctx)
        self.assertIn("AFClaude: the progress reminder failed: DatabaseError", ctx)
        self.assertIn("the progress reminder failed", err)

    def test_a_locked_database_says_so_and_keeps_the_instruction(self):
        with mock.patch.object(reminder, "stages_text", side_effect=sqlite3.OperationalError("database is locked")):
            ctx, err = self.prompt(text=handback())
        self.assertIn(reminder.PROGRESS_BUSY_NOTE, ctx)
        self.assertIn(reminder.PROGRESS_BUSY_NOTE, err)


class Bounded(Delivery):
    """The A5 review round: short DB waits in the hooks, the claim last, driven sessions' own runs, the backfill."""

    def test_the_prompt_hook_fast_path_is_this_sessions_project_only(self):
        self.finished_run()
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}), \
                mock.patch.object(store, "connect", side_effect=AssertionError("connected")):
            self.assertEqual(reminder.run_notice(self.sess["B"]), "")                    # another task-manager
            self.assertEqual(reminder.run_notice(self.sess["AG"]), "")                   # a driven session

    def test_the_prompt_hook_waits_briefly_and_once(self):
        self.finished_run()
        seen = []

        def notice(conn, session):
            seen.append(store._QUICK.get())
            return ""
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}), \
                mock.patch.object(delivery, "notice_for_session", side_effect=notice):
            reminder.run_notice(self.tm_session)
        self.assertEqual(seen, [reminder.BUSY])
        calls = []

        def locked():
            calls.append(1)
            raise sqlite3.OperationalError("database is locked")
        with store.quick_waits(1.0), mock.patch.object(store, "_sleep") as sleep, \
                self.assertRaises(store.DBUnavailable):
            store.retrying(locked)
        self.assertEqual((len(calls), sleep.call_count), (1, 0))                         # one try, no backoff

    def test_a_locked_db_is_a_short_note_and_the_reminder_still_goes(self):
        payload = json.dumps({"session_id": self.tm_session, "cwd": HERE})
        out = io.StringIO()
        locked = store.DBUnavailable("database locked: database is locked", "locked", "transient")
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db, "CLAUDE_GUARD_DISABLE": "1"}), \
                mock.patch.object(reminder, "run_notice", side_effect=locked), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(reminder.main(), 0)
        ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(ctx, reminder.REMINDER + "\n" + reminder.BUSY_NOTE)

    def test_the_post_tool_use_hook_waits_briefly_and_once(self):
        seen = []

        def hook(conn, payload):
            seen.append(store._QUICK.get())
            return "", "no delivery"
        with mock.patch.object(delivery, "agent_hook", side_effect=hook), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"session_id": self.tm_session}))), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tasks.main(["--db", self.db, "run-hook", "deliver"]), 0)
        self.assertEqual(seen, [tasks.HOOK_BUSY])
        self.assertIsNone(store._QUICK.get())                                            # only inside

    def test_a_text_that_cant_be_built_leaves_the_run_unclaimed(self):
        run = self.finished_run()
        with mock.patch.object(proposals, "notice_text", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            delivery.notice(self.conn, self.tm_id)
        self.assertIsNone(self.delivered(run["id"]))
        with mock.patch.object(proposals, "delivery_text", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            self.agent_hook(self.payload("sub1"))
        self.assertIsNone(self.delivered(run["id"]))
        self.assertIn(f"({run['id']})", delivery.notice(self.conn, self.tm_id))

    def test_a_driven_sessions_own_run_reaches_the_task_manager(self):
        run = self.hook("run.open", session=self.sess["AG"], kind="session")
        self.as_agent("doc.append", project=self.A, name="alerts", text="the DB failed\n")
        closed = self.hook("run.close", session=self.sess["AG"], reason="session ended")
        self.assertIsNone(closed["delivered_at"])
        line = delivery.notice(self.conn, self.tm_id)
        self.assertIn(f"1 agent run(s) finished ({run['id']}): 1 write(s)", line)
        self.assertEqual(delivery.notice(self.conn, self.tm_id), "")
        empty = self.hook("run.open", session=self.sess["AG"], kind="session")
        self.assertIsNotNone(self.hook("run.close", session=self.sess["AG"])["delivered_at"])    # nothing to say
        self.assertIsNotNone(self.delivered(empty["id"]))

    def test_runs_closed_before_delivery_existed_are_marked_delivered_once(self):
        path = os.path.join(os.path.dirname(self.db), "old.db")
        c = store.connect(path, create=True)
        cols = [r[1] for r in c.execute("PRAGMA table_info(agent_runs)") if r[1] != "delivered_at"]
        c.execute("PRAGMA foreign_keys=OFF")
        c.executescript(f"CREATE TABLE old AS SELECT {', '.join(cols)} FROM agent_runs; DROP TABLE agent_runs; "
                        "ALTER TABLE old RENAME TO agent_runs;")
        c.execute("INSERT INTO agent_runs(project_id, session_id, agent_id, kind, started_at, ended_at) "
                  "VALUES (NULL, 's', 'a', 'subagent', '2026-11-01T00:00:00.000Z', '2026-11-01T01:00:00.000Z')")
        c.execute("INSERT INTO agent_runs(project_id, session_id, agent_id, kind, started_at) "
                  "VALUES (NULL, 's', 'b', 'subagent', '2026-11-01T00:00:00.000Z')")
        c.commit()
        c.close()
        c = store.connect(path)                                          # adds the column, with the backfill
        try:
            rows = c.execute("SELECT agent_id, delivered_at FROM agent_runs ORDER BY id").fetchall()
            self.assertEqual([tuple(r) for r in rows], [("a", "2026-11-01T01:00:00.000Z"), ("b", None)])
            self.assertFalse(store.any_undelivered_run(c))
        finally:
            c.close()


class Postponed(Delivery):
    def continue_prompt(self):
        insert = delivery.postponed_insert(self.conn, self.A)
        return keepalive.session_message("continue", reason="r", progress="P.md", insert=insert, hooked=True)

    def test_the_continue_prompt_names_postponed_proposals_only_when_there_are_any(self):
        self.assertIsNone(delivery.postponed_insert(self.conn, self.A))
        self.assertNotIn("postponed", self.continue_prompt())
        self.host_owner()
        pid = self.propose("task.edit", task_id=self.task, title="later")
        self.assertIsNone(delivery.postponed_insert(self.conn, self.A))                      # proposed, not postponed
        self.as_tm("proposal.review", proposal_id=pid, decision="postpone")
        text = self.continue_prompt()
        self.assertIn(f"1 postponed (P-{pid} task.edit #{self.task}: title='later')", text)
        self.assertIn("tasks.py review ID approve|edit|reject|postpone", text)
        self.assertIsNone(delivery.postponed_insert(self.conn, self.B))                      # another project's
        self.as_tm("proposal.review", proposal_id=pid, decision="reject", note="no")
        self.assertNotIn("postponed", self.continue_prompt())

    def test_the_insert_names_five_and_counts_the_rest(self):
        rows = [{"id": i, "summary": f"s{i}"} for i in range(1, 8)]
        self.assertEqual(proposals.postponed_text(rows), "7 postponed (P-1 s1; P-2 s2; P-3 s3; P-4 s4; P-5 s5; and 2 more)")
        self.assertEqual(proposals.postponed_text([]), "")


class Texts(unittest.TestCase):
    def test_a_long_run_is_cut_with_a_pointer(self):
        s = {"run": 9, "write_count": 14, "pending": [], "writes": {"tasks": [{"line": f"w{i}"} for i in range(14)]}}
        text = proposals.delivery_text(s)
        self.assertEqual(len(text.splitlines()), 1 + proposals.DELIVERY_LINES + 1)
        self.assertIn("4 more: tasks.py runs --show 9", text)
        self.assertEqual(proposals.pending_text(0), "")
        self.assertEqual(proposals.notice_text([]), "")


class HostCheckPrompt(PromptHook):
    """The host check's throwaway turn takes nothing that is told only once: in a rehearsal the resumed
    task-manager's session reaches the live database."""
    note, status = InboxPrompt.note, InboxPrompt.status
    pace, rows = RunPace.pace, RunPace.rows

    def test_a_noted_message_a_pace_note_and_a_run_still_wait_after_it(self):
        run = self.finished_run()
        mid = self.note("please keep the colours")
        self.pace()
        text = hostcheck.check_prompt(101, 202)
        self.assertEqual(owner_words.prompt_kind({}, text), "keepalive")          # never the owner's words
        for prompt in (text, f"\n\n<pasted_content id=\"1\">\n{text}\n</pasted_content id=\"1\">\n"):
            out, err = self.prompt(text=prompt)
            self.assertEqual((out, err), (reminder.REMINDER, ""))
            self.assertEqual((self.delivered(run["id"]), self.status(mid)), (None, "noted"))
            self.assertIn("pace_notes", self.rows())
        out, _ = self.prompt()                                                # the next real prompt gets all three
        for part in ("please keep the colours", "this chat counts as a run", "1 subagent run(s) finished"):
            self.assertIn(part, out)
        self.assertEqual(self.status(mid), "included")
        self.assertIsNotNone(self.delivered(run["id"]))
        self.assertNotIn("pace_notes", self.rows())


if __name__ == "__main__":
    unittest.main()
