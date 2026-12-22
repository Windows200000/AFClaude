#!/usr/bin/env python3
"""worker_carry.py (D-340): `tasks.py worker carry` and the double-count guard of the usage readers."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import testenv  # noqa: F401  (isolated data folder and database)

import compact_timing
import tasks
import usage_report
import usage_sampler
import worker_carry

UTC = timezone.utc
OLD = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
NEW = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
THIRD = "cccccccc-3333-4333-8333-cccccccccccc"
AGENT = "a1b2c3d4e5f6a7b8c"


def line(sid: str, mid: str, out: int = 5) -> str:
    return json.dumps({"type": "assistant", "sessionId": sid, "requestId": mid,
                       "timestamp": datetime.now(UTC).isoformat(),
                       "message": {"id": mid, "model": "claude-opus-5-5", "stop_reason": "end_turn",
                                   "usage": {"input_tokens": 1, "output_tokens": out}}}) + "\n"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.main(OLD)
        self.main(NEW)

    def path(self, sid: str, name: str = "", project: str = "-p") -> str:
        return os.path.join(self.root, project, sid, "subagents", name) if name else \
            os.path.join(self.root, project, sid + ".jsonl")

    def put(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def read(self, path: str) -> str:
        with open(path) as fh:
            return fh.read()

    def main(self, sid: str, project: str = "-p") -> None:
        self.put(self.path(sid, project=project), "")

    def agent(self, sid: str, text: str, meta: object = None, project: str = "-p") -> str:
        log = self.path(sid, f"agent-{AGENT}.jsonl", project)
        self.put(log, text)
        self.put(log[:-6] + ".meta.json",
                 json.dumps({"agentType": "afclaude-worker", "finished": True} if meta is None else meta))
        return log

    def carry(self, sid: str = NEW) -> "list[tuple[str, str | None]]":
        return worker_carry.carry(self.root, sid, [AGENT])


class Carry(Base):
    def test_copies_both_files_with_their_times(self) -> None:
        src = self.agent(OLD, line(OLD, "m1"))
        os.utime(src, (1_000_000, 1_000_000))
        self.assertEqual(self.carry(), [(AGENT, src)])
        dst = self.path(NEW, f"agent-{AGENT}.jsonl")
        self.assertEqual(self.read(dst), line_of(src))
        self.assertFalse(os.path.islink(dst))
        self.assertEqual(os.path.getmtime(dst), 1_000_000)     # not "just written" for the busy checks
        self.assertEqual(json.loads(self.read(dst[:-6] + ".meta.json"))["agentType"], "afclaude-worker")
        self.assertEqual(sorted(os.listdir(os.path.dirname(dst))),
                         [f"agent-{AGENT}.jsonl", f"agent-{AGENT}.meta.json"])   # no temp file left

    def test_existing_files_are_not_overwritten(self) -> None:
        self.agent(OLD, line(OLD, "m1"))
        mine = self.agent(NEW, "mine\n")
        self.assertEqual(self.carry(), [(AGENT, None)])
        self.assertEqual(self.read(mine), "mine\n")

    def test_a_meta_claude_code_wrote_itself_stays(self) -> None:
        self.agent(OLD, line(OLD, "m1"))
        own = self.path(NEW, f"agent-{AGENT}.meta.json")
        self.put(own, '{"mine": 1}')
        self.carry()
        self.assertEqual(self.read(own), '{"mine": 1}')
        self.assertTrue(os.path.exists(self.path(NEW, f"agent-{AGENT}.jsonl")))

    def test_an_agent_carried_before_is_carried_again_from_its_longest_copy(self) -> None:
        first = line(OLD, "m1")
        self.agent(OLD, first)
        later = self.agent(NEW, first + line(NEW, "m2"))
        self.main(THIRD)
        self.assertEqual(self.carry(THIRD), [(AGENT, later)])
        self.assertEqual(self.read(self.path(THIRD, f"agent-{AGENT}.jsonl")), line_of(later))

    def refused(self, part: str, sid: str = NEW) -> None:
        with self.assertRaises(worker_carry.CarryError) as e:
            self.carry(sid)
        self.assertIn(part, str(e.exception))
        self.assertFalse(os.path.exists(self.path(sid, f"agent-{AGENT}.jsonl")))

    def test_unknown_agent(self) -> None:
        self.refused("unknown agent")

    def test_another_projects_sessions_are_not_searched(self) -> None:
        self.agent(THIRD, line(THIRD, "m1"), project="-other")
        self.refused("unknown agent")

    def test_split_history(self) -> None:
        self.agent(OLD, line(OLD, "m1"))
        self.agent(THIRD, line(THIRD, "m2"))
        self.refused("split across several")

    def test_still_being_written(self) -> None:
        self.agent(OLD, line(OLD, "m1"), meta={"agentType": "x"})       # a running agent: no "finished"
        self.refused("still being written")
        self.agent(OLD, line(OLD, "m1")[:-5])                            # a half-written line
        self.refused("still being written")

    def test_a_resumed_agent_keeps_finished_so_the_transcript_must_end_too(self) -> None:
        def entry(kind: str, block: "dict[str, object]", stop: "str | None" = None) -> str:
            return json.dumps({"type": kind, "message": {"content": [block], "stop_reason": stop}}) + "\n"
        call = entry("assistant", {"type": "tool_use", "id": "t1", "name": "Bash"}, "tool_use")
        result = entry("user", {"type": "tool_result", "tool_use_id": "t1"})
        for running in (call, call + result, entry("user", {"type": "text", "text": "go on"})):
            self.agent(OLD, line(OLD, "m1") + running)
            self.refused("still being written")
        back = entry("assistant", {"type": "tool_use", "id": "t2", "name": "SubagentHandback"}, "tool_use")
        self.agent(OLD, line(OLD, "m1") + back + entry("user", {"type": "tool_result", "tool_use_id": "t2"}))
        self.assertEqual(len(self.carry()), 1)

    def test_the_meta_is_required(self) -> None:
        log = self.agent(OLD, line(OLD, "m1"))
        os.remove(log[:-6] + ".meta.json")
        self.refused("is missing")
        self.put(log[:-6] + ".meta.json", "{")
        self.refused("not JSON")

    def test_bad_ids_and_a_session_without_transcript(self) -> None:
        with self.assertRaises(worker_carry.CarryError):
            worker_carry.carry(self.root, NEW, ["../x"])
        with self.assertRaises(worker_carry.CarryError):
            worker_carry.carry(self.root, "*", [AGENT])
        self.refused("found 0", THIRD)

    def test_nothing_is_copied_when_one_id_fails(self) -> None:
        self.agent(OLD, line(OLD, "m1"))
        with self.assertRaises(worker_carry.CarryError):
            worker_carry.carry(self.root, NEW, [AGENT, "unknown"])
        self.assertFalse(os.path.exists(self.path(NEW, f"agent-{AGENT}.jsonl")))


class Cli(Base):
    def run_cli(self, *argv: str, session: str = NEW) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"KEEPALIVE_PROJECTS_DIR": self.root, "CLAUDE_CODE_SESSION_ID": session}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tasks.main(["worker", "carry", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_carries_into_the_current_session(self) -> None:
        self.agent(OLD, line(OLD, "m1"))
        rc, out, _ = self.run_cli(AGENT)
        self.assertEqual(rc, 0)
        self.assertIn(f"carried from session {OLD[:8]}", out)
        self.assertIn("already in this session", self.run_cli(AGENT)[1])

    def test_errors(self) -> None:
        rc, _, err = self.run_cli(AGENT)
        self.assertEqual(rc, 2)
        self.assertIn("unknown agent", err)
        self.assertIn("no session id", self.run_cli(AGENT, session="")[2])


class NotCountedTwice(Base):
    """A copy's lines keep the old session's id: each reader counts them where they were written."""

    def setUp(self) -> None:
        super().setUp()
        self.agent(OLD, line(OLD, "m1", 100))
        self.carry()
        with open(self.path(NEW, f"agent-{AGENT}.jsonl"), "a") as fh:      # the resumed worker's new turn
            fh.write(line(NEW, "m2", 7))

    def test_carried_line(self) -> None:
        sub = self.path(NEW, f"agent-{AGENT}.jsonl")
        self.assertTrue(worker_carry.carried_line(sub, {"sessionId": OLD}))
        self.assertFalse(worker_carry.carried_line(sub, {"sessionId": NEW}))
        self.assertFalse(worker_carry.carried_line(sub, {}))
        self.assertFalse(worker_carry.carried_line(self.path(NEW), {"sessionId": OLD}))   # a main transcript

    def test_compaction_cost_readings(self) -> None:
        got = compact_timing.all_requests(self.root, datetime.now(UTC) - timedelta(hours=1))
        self.assertEqual(sorted(r.output for r in got), [7, 100])

    def test_usage_report(self) -> None:
        got = usage_report.scan([self.path(NEW, f"agent-{AGENT}.jsonl")])
        self.assertEqual((got["turns"], got["tokens"]["out"]), (1, 7))

    def test_sampler(self) -> None:
        state: "dict[str, object]" = {}
        with mock.patch.object(usage_sampler, "PROJECTS", self.root):
            agg = usage_sampler.scan(state, False)
        out = {sid: sum(tk["out"] for tk in a["tokens"].values()) for sid, a in agg.items()}
        self.assertEqual((out[OLD], out[NEW]), (100, 7))


def line_of(path: str) -> str:
    with open(path) as fh:
        return fh.read()


if __name__ == "__main__":
    unittest.main()
