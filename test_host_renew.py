#!/usr/bin/env python3
"""Offline tests for host_renew.py (the host part plan, step 4): when the runner asks the server part to renew itself, how it
reads the end, who may press the button, and the words. The bridge, tmux and the run state are fakes: no test touches the live
host kit, bridge, database or a container."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import failstop  # noqa: E402
import host  # noqa: E402
import host_renew as hr  # noqa: E402
import hostcheck  # noqa: E402
import keepalive  # noqa: E402
import memory_watch  # noqa: E402
import owner_text  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
V = "20"                  # a later release than this code's: kit 19 is the first that can be asked
OLD = "19"
TM = "abcdef01-0000-4000-8000-0000000000bb"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        testenv.unpause()
        self.addCleanup(testenv.unpause)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        for sql in ("DELETE FROM host_checks", "DELETE FROM driven_sessions", "DELETE FROM action_requests",
                    "DELETE FROM scheduled_jobs", "DELETE FROM runner_state WHERE component IN ('runner', 'keepalive')",
                    "UPDATE projects SET manager_session=NULL"):
            self.conn.execute(sql)
        self.conn.commit()
        self.kit: Dict[str, Any] = {"kit_version": OLD, "commands": [], "renew": {"state": "idle"}}
        self.down = False
        self.asks = 0
        self.refuse: Optional[str] = None
        self.break_off = False
        self.alive = False
        self.running: Optional[datetime] = None
        self.window: Optional[datetime] = None
        self.alerts: List[str] = []
        self.env: Dict[str, str] = {}
        for p in (mock.patch.object(host, "in_container", lambda: True), mock.patch.object(host, "HOST_KIT_VERSION", V),
                  mock.patch.object(host, "kit_info", self.kit_info),
                  mock.patch.object(host, "request_kit_renew", self.request),
                  mock.patch.object(host, "repo_dir", lambda: "/srv/checkout"),
                  mock.patch.object(hr.driven, "tmux_alive", self.tmux_alive),
                  mock.patch.object(keepalive, "run_active", lambda sid, now, st=None: self.running),
                  mock.patch.object(schedule, "latest_session_start", lambda t, cfg=None: None),
                  mock.patch.object(schedule, "next_session_start", lambda t, cfg=None: self.window),
                  mock.patch.object(failstop, "_notify", lambda subject, body: self.alerts.append(subject)),
                  mock.patch.object(failstop, "_stderr_log", lambda line: None),
                  mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("KUBERNETES_SERVICE_HOST", None)
        os.environ.pop("COOLIFY_RESOURCE_UUID", None)
        self.seen(OLD, "warn")

    def kit_info(self, timeout: int = 30) -> Dict[str, Any]:
        if self.down:
            raise host.HostKitError("the bridge is down")
        return self.kit

    def request(self, timeout: int = 30) -> None:
        self.asks += 1
        if self.refuse:
            raise host.HostKitError(self.refuse)
        self.kit = dict(self.kit, renew={"state": "running", "version": V, "at": store.iso(NOW)})
        if self.break_off:
            raise subprocess.TimeoutExpired("ssh", timeout)

    def tmux_alive(self, name: str) -> bool:
        if self.alive is None:
            raise RuntimeError("tmux has-session failed")
        return bool(self.alive)

    def seen(self, version: Optional[str], status: str) -> None:
        actions.hostcheck_put(self.conn, [{"name": "kit", "status": status, "kit_version": version}],
                              actor="runner:host_check", via="runner")

    def rec(self) -> Dict[str, Any]:
        return actions.runner_state_get(self.conn).get("kit_renew") or {}

    def ends(self, state: str, **more: Any) -> None:
        self.kit = dict(self.kit, renew=dict({"state": state, "version": V, "at": store.iso(NOW)}, **more))

    def press(self, actor: str = "cli") -> Any:
        return actions.perform(self.conn, "host.renew", {}, actor=actor, via="cli")

    def press_row(self) -> None:
        """A press nobody checked first."""
        actions.runner_state_put(self.conn, {"kit_renew_press": {"at": store.iso(NOW), "actor": "cli", "answer": None}},
                                 actor="cli", via="cli")


class Asks(Base):
    def test_once_per_version_and_done_is_read_from_kit_version(self) -> None:
        self.assertIn("asked", hr.step(self.conn, NOW))
        self.assertEqual((self.asks, self.rec()["outcome"]), (1, "asked"))
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.kit = dict(self.kit, kit_version=V, renew={"state": "done", "version": V})
        hr.step(self.conn, NOW + timedelta(minutes=2))
        self.assertEqual((self.asks, self.rec()["outcome"]), (1, "done"))
        self.assertEqual(hr.step(self.conn, NOW + timedelta(hours=1)), "")
        self.assertEqual(self.alerts, [])

    def test_nothing_to_do_makes_no_bridge_call(self) -> None:
        self.down = True
        for version, status in ((V, "ok"), (str(int(V) + 1), "fail"), (None, "skip")):
            self.seen(version, status)
            self.assertEqual(hr.step(self.conn, NOW), "")

    def test_a_kit_check_that_failed_without_a_version_is_looked_at(self) -> None:
        self.seen(None, "fail")
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 1)

    def test_not_near_a_window_start(self) -> None:
        self.window = NOW + timedelta(minutes=29)
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 0)
        self.window = NOW + timedelta(minutes=31)
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 1)

    def test_not_during_a_session(self) -> None:
        testenv.tmux_row(TM, "afc-t")
        self.alive = True
        self.assertIn("waits", hr.step(self.conn, NOW))
        self.alive = False
        testenv.managed_project("renewal-test", TM)
        self.running = NOW
        self.assertIn("run of the project", hr.step(self.conn, NOW))
        self.assertEqual(self.asks, 0)

    def test_not_while_a_deploy_drains_or_a_step_is_planned(self) -> None:
        actions.runner_state_put(self.conn, {"drain": {"until": store.iso(NOW + timedelta(hours=1))}},
                                 actor="cli", via="cli")
        self.assertEqual(hr.step(self.conn, NOW), "")
        actions.runner_state_put(self.conn, {"drain": None}, actor="cli", via="cli")
        testenv.managed_project("renewal-test", TM)
        with mock.patch("runner.planned_act", lambda conn, name: ("k", NOW + timedelta(minutes=10))):
            self.assertEqual(hr.step(self.conn, NOW), "")
        self.assertEqual(self.asks, 0)

    def test_a_session_that_cannot_be_told_is_alerted_once_and_nothing_is_asked(self) -> None:
        testenv.tmux_row(TM, "afc-t")
        self.alive = None
        for n in (0, 1):
            self.assertIn("not looked at", hr.watch(self.conn, NOW + timedelta(minutes=n)))
        self.assertEqual((self.asks, len(self.alerts)), (0, 1))
        self.assertFalse(failstop.paused().get("paused"))

    def test_two_asks_at_once_give_one_call(self) -> None:
        actions.perform(self.conn, "host.renew_claim", {"by": "runner"}, actor=hr.ACTOR, via="runner")
        with self.assertRaises(store.InvalidTransition):
            actions.perform(self.conn, "host.renew_claim", {"by": "cli"}, actor=hr.ACTOR, via="runner")
        with self.assertRaises(store.InvalidTransition):
            self.press()

    def test_what_begins_between_the_look_and_the_ask_wins(self) -> None:
        with mock.patch.object(hr, "busy", lambda conn, now: None):        # the look was before the drain
            actions.runner_state_put(self.conn, {"drain": {"until": store.iso(NOW + timedelta(hours=1))}},
                                     actor="cli", via="cli")
            self.press_row()
            hr.step(self.conn, NOW)
        self.assertEqual((self.asks, self.rec()), (0, {}))
        self.assertIn("deploy", actions.runner_state_get(self.conn)["kit_renew_press"]["answer"])

    def test_not_right_after_a_runner_start(self) -> None:
        actions.runner_state_put(self.conn, {"boot": {"boot_id": "b", "started_at": store.iso(NOW)}}, actor="cli", via="cli")
        self.assertEqual(hr.step(self.conn, NOW + timedelta(minutes=14)), "")
        self.assertEqual(self.asks, 0)
        hr.step(self.conn, NOW + timedelta(minutes=15))
        self.assertEqual(self.asks, 1)

    def test_not_while_the_guard_sees_a_session(self) -> None:
        beat = {"at": store.iso(NOW), "sessions": [{"pid": 7, "ended": True}]}
        with mock.patch.object(memory_watch, "read_beat", lambda: beat):
            self.assertIsNone(hr.busy(self.conn, NOW))
            beat["sessions"] = [{"pid": 7, "ended": False}]
            self.assertIn("no record of", str(hr.busy(self.conn, NOW)))
            testenv.tmux_row(TM, "afc-t")
            self.alive = True
            with mock.patch.object(hr, "not_idle", lambda sid, now: None):       # the open idle session is the one it sees
                self.assertIsNone(hr.busy(self.conn, NOW))
                beat["sessions"] = [{"pid": 7, "ended": False}, {"pid": 8, "ended": False}]
                self.assertIn("no record of", str(hr.busy(self.conn, NOW)))

    def test_a_version_somebody_took_back_is_not_installed_again_by_itself(self) -> None:
        self.kit["renew"] = {"state": "done", "action": "undo", "from": V, "version": OLD}
        self.assertEqual(hr.step(self.conn, NOW), "")
        self.assertIn("was taken back", hr.describe(self.kit, None))
        self.assertEqual(self.asks, 0)
        self.press()
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 1)

    def test_an_older_kit_after_a_finished_renewal_is_asked_again(self) -> None:
        actions.runner_state_put(self.conn, {"kit_renew": {"version": V, "outcome": "done", "at": store.iso(NOW)}},
                                 actor=hr.ACTOR, via="runner")
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 1)

    def test_a_kit_that_renews_already_is_not_asked(self) -> None:
        self.ends("running")
        hr.step(self.conn, NOW)
        self.assertEqual(self.asks, 0)

    def test_a_kit_without_the_command_is_not_asked(self) -> None:
        self.kit = {"kit_version": "18", "commands": []}
        hr.step(self.conn, NOW)
        self.assertEqual((self.asks, self.alerts), (0, []))

    def test_coolify_and_kubernetes_are_not_asked(self) -> None:
        for name in ("COOLIFY_RESOURCE_UUID", "KUBERNETES_SERVICE_HOST"):
            with mock.patch.dict(os.environ, {name: "x"}):
                hr.step(self.conn, NOW)
                with self.assertRaises(store.InvalidTransition):
                    self.press()
        self.assertEqual(self.asks, 0)


class Idle(Base):
    """An open session: a real transcript, tmux and the run state are fakes."""

    def setUp(self) -> None:
        super().setUp()
        testenv.tmux_row(TM, "afc-t")
        self.alive = True
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, TM + ".jsonl")
        self.typing: Optional[str] = None
        for p in (mock.patch.object(keepalive, "transcript_path", lambda sid, conn=None: self.path),
                  mock.patch.object(keepalive, "owner_typing", lambda sid, now: self.typing)):
            p.start()
            self.addCleanup(p.stop)
        self.turn("end_turn")

    def write(self, path: str, minutes: int, entries: List[Dict[str, Any]]) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.writelines(json.dumps(e) + "\n" for e in entries)
        at = (NOW - timedelta(minutes=minutes)).timestamp()
        os.utime(path, (at, at))

    def turn(self, stop: str, minutes: int = 20, *more: Dict[str, Any]) -> None:
        at = store.iso(NOW - timedelta(minutes=minutes))
        self.write(self.path, minutes, [
            {"type": "user", "timestamp": at, "message": {"role": "user", "content": "hello"}}, *more,
            {"type": "assistant", "timestamp": at, "message": {"role": "assistant", "model": "m", "stop_reason": stop, "content": []}}])

    def refused(self, words: str) -> None:
        said = hr.step(self.conn, NOW)
        self.assertIn("is not idle", said)
        self.assertIn(words, said)
        self.assertEqual(self.asks, 0)

    def test_an_open_idle_session_is_no_obstacle(self) -> None:
        hr.step(self.conn, NOW)
        self.assertEqual((self.asks, self.alerts), (1, []))

    def test_it_worked_a_moment_ago(self) -> None:
        self.turn("end_turn", 14)
        self.refused("last 15 minutes")

    def test_a_turn_is_running(self) -> None:
        self.turn("tool_use")
        self.refused("a turn is running")

    def test_a_subagent_wrote(self) -> None:
        self.write(os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-1.jsonl"), 10, [])
        self.refused("last 15 minutes")

    def test_a_run_is_going_on(self) -> None:
        self.running = NOW
        self.refused("a run is going on")

    def test_a_background_command_is_open(self) -> None:
        at = store.iso(NOW - timedelta(minutes=20))
        self.turn("end_turn", 20, {"type": "user", "timestamp": at, "toolUseResult": {"backgroundTaskId": "b1"},
                                   "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]}})
        self.refused("still open")

    def test_the_owner_types(self) -> None:
        self.typing = "a draft in afc-t's input box (3 characters)"
        self.refused("a draft")

    def test_it_was_cleared(self) -> None:
        with mock.patch.object(keepalive, "current_session", lambda sid, st=None: "another"):
            self.refused("just cleared")

    def test_what_cannot_be_read_counts_as_working(self) -> None:
        for name in ("load_state", "run_active", "newest_write", "compaction_busy_reason", "run_waits", "chat_waits", "owner_typing"):
            with self.subTest(name), mock.patch.object(keepalive, name, side_effect=RuntimeError("unreadable")):
                self.refused("can't be told")
        os.unlink(self.path)
        self.refused("")

    def test_the_task_manager_is_told_that_the_deploy_does_it(self) -> None:
        self.turn("tool_use", 0)
        testenv.managed_project("AFClaude-test", TM, path=host.repo_dir())
        self.press(f"task-manager:{TM}")
        hr.step(self.conn, NOW)
        self.assertIn("tools/deploy.py", actions.runner_state_get(self.conn)["kit_renew_press"]["answer"])
        self.press()
        hr.step(self.conn, NOW)
        self.assertNotIn("tools/deploy.py", actions.runner_state_get(self.conn)["kit_renew_press"]["answer"])
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": TM}), mock.patch("builtins.print") as said:
            self.assertEqual(hr.main(self.conn, self.press), 1)
        self.assertIn("tools/deploy.py", said.call_args[0][0])


class Failures(Base):
    def failed_once(self) -> str:
        self.assertEqual(self.rec()["outcome"], "failed")
        self.assertEqual(len(self.alerts), 1)
        stopped = owner_text.STOPPED.match(self.alerts[0])
        said = owner_text.for_subject(stopped["subject"] if stopped else self.alerts[0])
        self.assertIn("docker/install_host_bridge.sh --renew " + V, said)
        return said

    def test_a_refusal_is_alerted_once_and_never_asked_again_by_itself(self) -> None:
        self.refuse = "kit-renew: the checkout holds kit 3: pull and build first"
        hr.step(self.conn, NOW)
        for n in (1, 60):
            self.assertEqual(hr.step(self.conn, NOW + timedelta(minutes=n)), "")
        self.assertIn("pull and build first", self.failed_once())
        self.assertEqual(self.asks, 1)
        self.assertFalse(failstop.paused().get("paused"))

    def test_the_button_tries_again(self) -> None:
        self.refuse = "no space left"
        hr.step(self.conn, NOW)
        self.refuse = None
        self.press()
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.assertEqual((self.asks, self.rec()["outcome"], len(self.alerts)), (2, "asked", 1))

    def test_a_failure_after_the_ask(self) -> None:
        hr.step(self.conn, NOW)
        self.ends("failed", reason="the self-test failed; kit 18 is back")
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.assertIn("self-test failed", self.failed_once())
        self.assertFalse(failstop.paused().get("paused"))

    def test_going_back_failed_too_pauses(self) -> None:
        hr.step(self.conn, NOW)
        self.ends("failed", reason="x; and going back to kit 18 failed too: y. Repair with: ln -sfn 18 current")
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.put_back_failed(1)

    def put_back_failed(self, alerts: int) -> None:
        self.assertEqual((self.rec()["outcome"], len(self.alerts)), ("failed", alerts))
        stopped = owner_text.STOPPED.match(self.alerts[-1])
        said = owner_text.for_subject(stopped["subject"] if stopped else self.alerts[-1])
        self.assertIn("could not put the old version back", said)
        self.assertIn("ln -sfn 18 current && python3 18/guard_start.py ensure", said)
        self.assertNotIn("keeps running", said)
        self.assertTrue(failstop.paused().get("paused"))

    def test_a_failed_way_back_pauses_also_after_an_earlier_alert(self) -> None:
        self.refuse = "no space left"
        hr.step(self.conn, NOW)
        self.refuse = None
        self.press()
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.assertFalse(failstop.paused().get("paused"))
        self.ends("failed", reason="x; and going back to kit 18 failed too: y")
        hr.step(self.conn, NOW + timedelta(minutes=2))
        self.put_back_failed(2)

    def test_a_failed_way_back_that_left_the_new_version_in_place(self) -> None:
        hr.step(self.conn, NOW)
        self.ends("failed", reason="x; and going back to kit 18 failed too: y")
        self.kit["kit_version"] = V
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.put_back_failed(1)

    def test_the_reason_is_the_kits_own_words(self) -> None:
        self.refuse = ("the host part did not start its renewal (rc 126): host_exec: denied (kit-renew: the checkout holds kit 3, "
                       "not the kit 20 with this fingerprint: pull and build first)")
        hr.step(self.conn, NOW)
        self.assertEqual(self.rec()["reason"], "the checkout holds kit 3, not the kit 20 with this fingerprint: pull and build first")

    def test_an_ssh_call_that_broke_off_is_no_refusal(self) -> None:
        self.refuse = "the host part did not start its renewal (rc 255): connection closed"
        hr.step(self.conn, NOW)
        self.assertEqual((self.rec()["outcome"], self.alerts), ("asked", []))

    def test_a_press_right_after_a_failure_keeps_its_reason(self) -> None:
        hr.step(self.conn, NOW)
        self.ends("failed", reason="the self-test failed")
        hr.step(self.conn, NOW + timedelta(minutes=1))
        self.press()
        hr.step(self.conn, NOW + timedelta(minutes=2))
        self.assertIn("10 minutes later", actions.runner_state_get(self.conn)["kit_renew_press"]["answer"])
        self.assertEqual((self.asks, self.rec()["reason"]), (1, "the self-test failed"))

    def test_a_kit_that_is_gone_or_cannot_say_ends_as_a_failure(self) -> None:
        hr.step(self.conn, NOW)
        self.kit = {"kit_version": "18", "commands": []}
        hr.step(self.conn, NOW + timedelta(minutes=5))
        self.assertEqual(self.rec()["outcome"], "asked")
        hr.step(self.conn, NOW + timedelta(minutes=11))
        self.assertIn("can't say how the update ended", self.failed_once())

    def test_a_restart_in_the_middle_reads_stopped_halfway(self) -> None:
        hr.step(self.conn, NOW)
        # a new runner: only the database and kit-version (kit_renew.status tells a lock nobody holds as this)
        self.ends("failed", reason=f"stopped halfway, version {OLD} is still running")
        hr.step(self.conn, NOW + timedelta(minutes=3))
        self.assertIn("stopped halfway", self.failed_once())
        self.assertEqual(self.asks, 1)

    def test_a_failure_of_a_deploy_is_alerted_without_an_ask(self) -> None:
        self.ends("failed", reason="git cat-file failed in the checkout /srv/checkout")
        hr.step(self.conn, NOW)
        self.assertIn("can't renew its part on the server here", self.failed_once())
        self.assertEqual(self.asks, 0)

    def test_a_call_that_breaks_off_stays_asked(self) -> None:
        self.break_off = True
        hr.step(self.conn, NOW)
        self.assertEqual((self.rec()["outcome"], self.alerts), ("asked", []))

    def test_no_word_of_the_end(self) -> None:
        hr.step(self.conn, NOW)
        self.down = True
        hr.step(self.conn, NOW + timedelta(minutes=5))
        self.assertEqual(self.rec()["outcome"], "asked")
        hr.step(self.conn, NOW + timedelta(minutes=11))
        self.assertIn("doesn't answer", self.failed_once())


class Button(Base):
    def test_who_may_press(self) -> None:
        own = testenv.managed_project("AFClaude-test", TM, path=host.repo_dir())
        self.assertTrue(own)
        self.press("cli")
        self.press(f"task-manager:{TM}")
        for actor in ("agent:abcdef01-0000-4000-8000-0000000000cc", "machine:laptop", "runner:dispatcher"):
            with self.assertRaises(Exception, msg=actor):
                self.press(actor)
        row = self.conn.execute("SELECT actor FROM audit_log WHERE action='host.renew' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(row)

    def test_refused_at_once_with_the_reason(self) -> None:
        self.window = NOW + timedelta(minutes=5)
        with self.assertRaisesRegex(store.InvalidTransition, "within 30 minutes"):
            self.press()
        self.window = None
        self.seen(V, "ok")
        with self.assertRaisesRegex(store.InvalidTransition, "up to date"):
            self.press()
        self.seen("18", "warn")
        with self.assertRaisesRegex(store.InvalidTransition, "install_host_bridge.sh"):
            self.press()

    def test_the_command_refuses_during_a_session(self) -> None:
        testenv.tmux_row(TM, "afc-t")
        self.alive = True
        pressed: List[int] = []
        with mock.patch("sys.stderr"):
            self.assertEqual(hr.main(self.conn, lambda: pressed.append(1)), 1)
        self.assertEqual((pressed, self.asks), ([], 0))

    def test_the_command_asks_at_once(self) -> None:
        with mock.patch("builtins.print"):
            self.assertEqual(hr.main(self.conn, self.press), 0)
        self.assertEqual(self.asks, 1)

    def test_the_command_without_the_bridge_waits_for_the_runners_answer(self) -> None:
        def no_bridge(name: str) -> bool:
            raise RuntimeError("no bridge key here")
        testenv.tmux_row(TM, "afc-t")

        def runner(seconds: float) -> None:
            with mock.patch.object(hr.driven, "tmux_alive", lambda name: self.alive):
                hr.step(self.conn, NOW)
        with mock.patch.dict(os.environ, {"AFCLAUDE_SERVICE": "mcp"}), mock.patch("builtins.print") as said, \
                mock.patch.object(hr.driven, "tmux_alive", no_bridge):
            self.alive = True
            self.assertEqual(hr.main(self.conn, self.press, runner), 1)
            self.assertIn("is not idle", said.call_args[0][0])
            self.alive = False
            self.assertEqual(hr.main(self.conn, self.press, runner), 0)
            self.assertEqual(hr.main(self.conn, self.press_row, lambda seconds: None), 1)
        self.assertEqual(self.asks, 1)

    def test_a_press_in_a_busy_moment_is_answered_and_not_kept(self) -> None:
        self.press()
        testenv.tmux_row(TM, "afc-t")
        self.alive = True
        hr.step(self.conn, NOW)
        self.assertIn("not now", actions.runner_state_get(self.conn)["kit_renew_press"]["answer"])
        self.alive = False
        self.assertEqual(self.asks, 0)


class Words(Base):
    def test_the_part_on_the_server(self) -> None:
        old = {"kit_version": OLD, "files": {}, "renew": {"state": "idle"}}
        with mock.patch.object(host, "is_old_kit", lambda i, oldest=0: True):
            self.assertIn("An update is ready", hr.describe(old, None))
            self.assertIn("Run this on the server", hr.describe(old, None, "coolify"))
            self.assertIn("Being installed since", hr.describe(old, {"outcome": "asked", "at": store.iso(NOW)}))
            self.assertIn("The update failed at", hr.describe(old, {"outcome": "failed", "ended": store.iso(NOW), "reason": "r"}))
        self.assertIn("Too old", hr.describe(old, None))
        self.assertEqual(hr.describe(dict(old, kit_version=V), None), f"Up to date (version {V}).")
        self.assertIn("Newer than this", hr.describe(dict(old, kit_version=str(int(V) + 1)), None))
        self.assertIn("doesn't answer", hr.describe(None, None))
        self.assertIn("can't renew", hr.describe(None, None, "kubernetes"))

    def test_memory(self) -> None:
        info = {"kit_version": V}
        beat: Dict[str, Any] = {"at": store.iso(NOW), "limits": {"total_mb": 12288}}
        with mock.patch.object(memory_watch, "read_beat", lambda: beat), \
                mock.patch.object(memory_watch, "session_runs", lambda conn: self.alive):
            self.assertEqual(hr.memory_state(self.conn, info, "", NOW + timedelta(seconds=3)),
                             ("ok", "On. Last sign 3 seconds ago. Claude's commands may use 12 GB together."))
            later = NOW + timedelta(minutes=5)
            self.assertEqual(hr.memory_state(self.conn, info, "", later), ("ok", "Starts with the next session."))
            self.alive = True
            self.assertEqual(hr.memory_state(self.conn, info, "", later)[0], "warn")
            testenv.set_setting("automation_paused", True)
            self.assertIn("New sessions are paused", hr.memory_state(self.conn, info, "", later)[1])
        self.assertEqual(hr.memory_state(self.conn, {"kit_version": "15"}, "")[1], "Needs the update above.")
        self.assertIn("Kubernetes", hr.memory_state(self.conn, None, "kubernetes")[1])
        self.assertIn("Not tested under Coolify", hr.memory_state(self.conn, {"kit_version": "15"}, "coolify")[1])
        self.assertIn("Not tested on Windows",
                      hr.memory_state(self.conn, {"kit_version": "15", "platform": {"system": "Linux", "wsl": True}}, "")[1])

    def test_the_host_check_works_without_a_database(self) -> None:
        old = {"kit_version": OLD, "files": {}, "renew": {"state": "idle"}}
        with mock.patch.object(host, "check_host", lambda timeout=30: old), mock.patch.object(host, "is_old_kit", lambda i, oldest=0: True), \
                mock.patch.object(memory_watch, "read_beat", lambda: {}):
            self.assertIn("An update is ready", hostcheck.check_kit(hostcheck.Ctx(None)).detail)
            self.assertIn("without the database", hostcheck.check_memory(hostcheck.Ctx(None, kit={"kit_version": V})).detail)

    def test_kubernetes_is_said_when_the_bridge_checks_failed(self) -> None:
        fail = lambda ctx: hostcheck.Result("fail", "no bridge")
        checks = tuple(hostcheck.Check(c.name, c.blocking, c.budget, fail if c.name == "bridge" else c.fn)
                       for c in hostcheck.CHECKS)
        with mock.patch.object(hostcheck, "CHECKS", checks), mock.patch.object(hostcheck, "BY_NAME", {c.name: c for c in checks}), \
                mock.patch.dict(os.environ, {"KUBERNETES_SERVICE_HOST": "x"}):
            out = {o.name: o for o in hostcheck.run_checks(self.conn, ["memory"])}
        self.assertIn("Kubernetes", out["memory"].detail)


if __name__ == "__main__":
    unittest.main()
