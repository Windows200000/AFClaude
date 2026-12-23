#!/usr/bin/env python3
"""Offline tests for sprint mode S4 (docs/sprint_plan.md §3.5, §3.6, §3.8; D-403, D-405, D-415): what the rest of the
keep-alive does while a sprint is open, waits for the extra reset or has just ended: the other starts, the runs'
readers, the hand-off + /clear. On the fake session of test_sprint_job (World). No claude, no tmux, no live DB."""
import json
import os
import sys
import types
import unittest
from datetime import timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import failstop  # noqa: E402
import keepalive as ka  # noqa: E402
import store  # noqa: E402
from test_sprint_job import GRACE, MIN, NEW, RESET, SID, EndModesWorld, at  # noqa: E402

OTHER = "5b5b5b5b-2222-4000-8000-000000000003"        # another project's task-manager
ARM = types.SimpleNamespace(arm=True, now=False)


class Gate(EndModesWorld):
    def setUp(self):
        super().setUp()
        beta = os.path.join(self.dir, "beta")
        os.makedirs(beta)
        testenv.managed_project("beta", OTHER, path=beta)
        self.fired = []
        self.patched("_fire_start", self.fire_start)
        self.patched("host_checks_before_start", lambda now, sid: None)
        self.patched("_now", lambda: self.now)
        self.patched("current_session", lambda sid: sid)
        ka.save_deferred({})

    def fire_start(self, sid, stall, reason, st, args, key, night, plan):
        self.fired.append((sid, key))
        st["handled"][key] = {"at": self.now.isoformat(), "result": "continued-in-place", "session": sid}
        ka.save_state(st)

    def stop(self, at_=None):
        conn = store.connect()
        try:
            r = actions.perform(conn, "sprint.end", {"sprint_id": self.row()["id"], "reason": "stopped by the owner"},
                                actor="owner", via="cli")
            store.update_sprint(conn, r["id"], ended_at=(at_ or self.now).isoformat())
            conn.commit()
        finally:
            conn.close()

    def rows(self, what):
        conn = store.connect()
        try:
            return [r["decision"] for r in conn.execute("SELECT decision FROM run_log WHERE reason LIKE ?", (f"%{what}%",))]
        finally:
            conn.close()

    # ---- the starts, each as its caller makes it -> its key

    def window(self, sid):
        d = ka.window_start_pass(sid, self.now, ARM)
        return ka.schedule.start_key(self.now), d

    def deferred(self, sid):
        key = "window-start-deferred"
        defs = {**ka.load_deferred(), key: {"session": sid, "recheck_at": self.now.isoformat(), "deadline": (self.now + 60 * MIN).isoformat()}}
        self.defs = defs
        return key, ka.deferred_act(sid, self.now, ka.load_state(), ARM, key, defs[key], defs)

    def slot(self, sid, refire=None):
        key = "last-mile-x" + (refire or "")
        return key, ka.last_stretch_act(sid, self.now, ka.load_state(), ARM,
                                        {"key": key, "slot": 1, "resets_at": self.week_reset, "refire": refire})

    def top_up(self, sid):
        return self.slot(sid, "-r1")

    def fillup(self, sid):
        key = "fillup-x"
        return key, ka.fillup_act(sid, self.now, ARM, {"key": key, "cost": 2.0, "remaining": 20.0, "reset": self.reset})

    def backstop(self, sid):
        return "k-any", ka.handle_fire(sid, {"uuid": "k-any", "timestamp": self.now}, "r", ka.load_state(), ARM)

    STARTS = ("window", "deferred", "slot", "top_up", "fillup", "backstop")


class OtherStarts(Gate):
    """D-405: every start but the sprint's own is skipped, in all projects."""

    def skipped(self, state):
        for sid in (SID, OTHER):
            for name in self.STARTS:
                with self.subTest(state=state, start=name, session=sid[:13]):
                    ka.save_state({"handled": {}, "fires": {}})
                    with mock.patch.object(ka, "host_checks_before_start", side_effect=AssertionError("skipped first")), \
                            mock.patch.object(ka, "fresh_usage", side_effect=AssertionError("no reading")):
                        key, got = getattr(self, name)(sid)
                    rec = ka.load_state()["handled"][key]
                    self.assertEqual((rec["result"], rec["session"], self.fired), ("sprint", sid, []))
                    self.assertIn(f"skipped: sprint #{self.row()['id']} drives the session", rec["why"])
                    self.assertFalse(got["go"] or got["postpone"] if name == "window" else got)
                    self.assertIn("HOLD", self.rows(key))
                    if name == "deferred":
                        self.assertEqual(self.defs, ka.load_deferred())
                        self.assertNotIn(key, self.defs)
        self.assertEqual((self.alerts, failstop.paused()["paused"]), ([], False))

    def test_each_is_skipped_while_a_sprint_is_open(self):
        self.open()
        self.skipped("open")

    def test_each_is_skipped_while_a_sprint_waits_for_the_extra_reset(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        self.assertEqual(self.row()["status"], "waiting_extra_reset")
        self.skipped("waiting")

    def test_a_dry_run_records_nothing(self):
        self.open()
        ka.handle_fire(SID, {"uuid": "k", "timestamp": self.now}, "r", st := ka.load_state(), types.SimpleNamespace(arm=False))
        self.assertNotIn("k", st["handled"])
        self.assertEqual((self.fired, self.rows("start k")), ([], []))

    def test_a_skipped_start_is_not_replayed_after_the_sprint_and_a_new_one_fires(self):
        self.open()
        self.backstop(OTHER)
        self.stop()
        ka._sprint_forget(self.row()["id"])
        self.backstop(OTHER)
        self.assertEqual(self.fired, [])
        self.assertIsNone(ka.handle_fire(OTHER, {"uuid": "k-new", "timestamp": self.now}, "r", ka.load_state(), ARM))
        self.assertEqual(self.fired, [(OTHER, "k-new")])

    def test_a_start_right_after_the_end_waits_for_the_end_message(self):
        self.open()
        self.now = at(20)
        self.stop()
        for name in self.STARTS:
            with self.subTest(start=name), mock.patch.object(ka.schedule, "postpone_deadline", lambda now: now + 60 * MIN):
                key, got = getattr(self, name)(SID)
                self.assertNotIn(key, ka.load_state()["handled"])
                when = {"window": lambda: got["recheck_at"], "backstop": lambda: None}.get(name, lambda: got)()
                self.assertEqual(when, None if name == "backstop" else self.now + 2 * MIN)
                if name == "backstop":
                    self.assertEqual(got, ka.SPRINT_ENDING)
        self.assertEqual(self.fired, [])
        self.assertIn("window-start-deferred", self.defs)
        self.assertEqual(ka.load_deferred()[ka.schedule.start_key(self.now)]["session"], SID)
        self.run_until(at(23))                                   # the end message goes out and is answered
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"])
        self.assertIsNone(self.backstop(SID)[1])
        self.assertEqual(self.fired, [(SID, "k-any")])

    def test_the_nights_last_start_is_not_put_off_past_its_deadline(self):
        self.open()
        self.stop()
        with mock.patch.object(ka.schedule, "postpone_deadline", lambda now: now + MIN):
            d = ka.window_start_pass(SID, self.now, ARM)
        self.assertEqual((d["go"], d["postpone"], ka.load_deferred()), (False, False, {}))

    def test_an_end_message_that_never_comes_holds_no_start(self):
        self.open()
        self.stop()
        self.assertEqual(ka.sprint_hold(self.now)[1], "ending")
        self.assertIsNone(ka.sprint_hold(self.now + timedelta(hours=5, minutes=1)))
        conn = store.connect()
        try:
            pid = self.row()["project_id"]
        finally:
            conn.close()
        with mock.patch.object(failstop, "paused", lambda project=None, session=None: {"paused": project == pid}):
            self.assertIsNone(ka.sprint_hold(self.now))          # nothing is sent while its project is paused

    def test_a_failed_sprint_holds_no_start(self):
        self.open()
        conn = store.connect()
        try:
            actions.perform(conn, "sprint.end", {"sprint_id": self.row()["id"], "reason": "x", "failed": True},
                            actor="runner:keepalive", via="runner")
        finally:
            conn.close()
        self.assertIsNone(ka.sprint_hold(self.now))

    def test_a_sprint_opened_while_a_start_waits_for_the_session_lock(self):
        with mock.patch.object(ka, "session_lock", lambda sid, wait=None: self.open() and object()):
            self.assertIsNone(self.backstop(OTHER)[1])
        self.assertEqual((self.fired, ka.load_state()["handled"]["k-any"]["result"]), ([], "sprint"))

    def test_the_owners_run_now_is_no_scheduled_start(self):
        with mock.patch.object(ka, "session_lock", lambda sid, wait=None: self.open() and object()):
            ka._start_session(OTHER, None, {"run_now": True}, "r", ka.load_state(), ARM, "k-now", None)
        self.assertEqual(self.fired, [(OTHER, "k-now")])

    def test_sprint_mode_off_reads_nothing(self):
        self.open()
        with mock.patch.object(actions, "SPRINT_READY", False), \
                mock.patch.object(store, "open_sprint", side_effect=AssertionError("no read")):
            self.assertIsNone(ka.sprint_hold(self.now))
            self.assertIsNone(ka.sprint_run(SID, self.now, ka.load_state()))
            self.assertIsNone(ka.sprint_soon(SID, self.now))


class GoingRun(Gate):
    """D-403: an open sprint is a run that goes on, for every reader of run_active; the hand-off + /clear knows it."""

    def test_an_old_sprint_is_still_the_running_run(self):
        self.open()
        st = ka.load_state()
        self.write(SID, "assistant", at(5))
        for t in (at(10), at(60), at(6 * 60), at(30 * 60)):           # idle at its stop, older than 5 h
            self.assertEqual(ka.run_active(SID, t, st), at(0))
        ka.mark_run_stopped(SID, at(30))
        self.limit(at(40))
        st = ka.load_state()
        st["handled"]["s"] = {"at": at(301).isoformat(), "result": "continued-in-place", "session": SID}
        self.assertEqual(ka.run_active(SID, at(200), st), at(0))
        self.assertEqual(ka.run_active(SID, at(700), st), at(301))    # its last resume
        with mock.patch.object(ka, "registry_sessions", lambda: [{"session": OTHER}, {"session": SID}]):
            self.assertEqual(ka.running_session(at(700), st), SID)
        self.assertIsNone(ka.run_active(OTHER, at(200), st))

    def test_a_waiting_sprint_is_the_running_run(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        self.assertEqual(self.row()["status"], "waiting_extra_reset")
        self.assertEqual(ka.run_active(SID, at(3000)), at(0))

    def test_before_its_start_and_after_its_end_the_usual_rules_hold(self):
        self.open(started=False)
        self.assertIsNone(ka.run_active(SID, at(60)))
        ka._sprint_note(self.row()["id"], started=True)
        self.assertEqual(ka.run_active(SID, at(60)), at(0))
        self.stop(at(60))
        self.assertIsNone(ka.run_active(SID, at(61)))

    # ---- the hand-off + /clear

    def big(self, t, ctx=200_000):
        self.write(SID, "assistant", t)
        lines = open(self.path(SID)).read().splitlines()
        e = json.loads(lines[-1])
        e["message"]["usage"]["cache_read_input_tokens"] = ctx
        open(self.path(SID), "w").write("\n".join(lines[:-1] + [json.dumps(e)]) + "\n")
        os.utime(self.path(SID), (t.timestamp(), t.timestamp()))

    def plan(self, t=None):
        self.now = t or self.now
        self.patched("compaction_busy_reason", lambda *a, **k: None)
        return ka.compaction_plan(SID, self.now, ARM)

    def test_at_its_stop_the_session_is_cleared_mid_run_never_at_a_run_end(self):
        self.open()
        self.big(at(20), ctx=100_000)
        self.now = at(38)
        self.job("watch")
        d, ready = self.plan(at(38))                    # below the threshold, idle: nothing
        self.assertEqual((d.due, ready), (False, None))
        self.big(at(40))
        d, ready = self.plan(at(46))
        self.assertEqual((d.due, d.trigger), (True, "mid-run"))
        self.assertIsNotNone(ready)

    def test_not_at_a_run_end_while_it_waits_for_the_extra_reset(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        ka.mark_run_stopped(SID, at(40))                # the week-full message asks for no stop, but it may come
        self.big(at(41))
        d, ready = self.plan(at(47))
        self.assertEqual(d.trigger, "mid-run")
        self.assertIsNotNone(ready)
        self.week, self.cache = 100.0, None
        d, ready = self.plan(at(48))
        self.assertIsNone(ready)                        # nothing would answer

    def test_no_save_right_before_a_resume(self):
        self.open()
        self.big(RESET - 45 * MIN)
        self.now = RESET - 38 * MIN
        self.job("watch")
        self.assertIn(":r:", self.act()["key"])
        self.assertIsNone(self.plan()[1])
        self.assertIn("is due", ka.start_soon(SID, self.now))
        self.assertIsNone(ka.start_soon(SID, RESET + GRACE - 41 * MIN))
        self.assertIn("is due", ka.start_soon(SID, RESET + 10 * MIN))          # overdue: it waits for the session

    def test_a_ping_or_a_check_holds_no_save(self):
        self.open()
        self.big(at(20))
        self.now = at(60)
        self.job("watch")
        self.assertIn(":p:", self.act()["key"])
        self.assertIsNone(ka.start_soon(SID, self.now))
        doc = ka.load_watch()
        doc["acts"][ka.act_name("sprint", SID)]["key"] = "sprint:1:c:x"
        ka.save_watch(doc)
        self.assertIsNone(ka.start_soon(SID, self.now))

    def test_the_start_and_the_end_message_come_before_a_save(self):
        self.open(started=False)
        self.assertIn("start message", ka.start_soon(SID, self.now))           # also before the tick planned it
        ka._sprint_note(self.row()["id"], started=True)
        self.stop()
        self.assertIn("end message", ka.start_soon(SID, self.now))

    def test_the_other_starts_dont_hold_a_save_of_a_sprint(self):
        self.open()
        self.job("watch")
        self.patched("start_continues", lambda now: SID)
        with mock.patch.object(ka.schedule, "next_session_start", lambda now: now + 10 * MIN):
            self.assertIsNone(ka.start_soon(SID, self.now))
            with mock.patch.object(actions, "SPRINT_READY", False):
                self.assertIn("session-window start", ka.start_soon(SID, self.now))

    def test_the_message_after_the_clear_carries_the_sprints_rules(self):
        self.open()
        self.now = at(6 * 60)
        got = ka.mid_run_text(SID, 150_000, self.now)
        self.assertIn(f"Sprint #{self.row()['id']} (week-full): session", got["budget"])
        self.assertIn("(stop 93% until", got["budget"])
        self.assertIn("set no sleep timers", got["pace"])
        text = ka.session_message("compact_after_run", repo=self.dir, hooked=True, resume="Hand-off #1.", insert="", **got)
        self.assertIn("It is a sprint", text)
        with mock.patch.object(ka, "read_usage_cache", lambda: None), self.assertRaises(failstop.Failed):
            ka.mid_run_text(SID, 150_000, self.now)

    def test_the_session_after_a_clear_carries_the_run_on(self):
        self.open()
        conn = store.connect()
        store.update_project(conn, "alpha", manager_session=NEW)
        conn.close()
        self.assertEqual(ka.run_active(NEW, at(400)), at(0))


class Queued(Gate):
    """A keep-alive message typed while a turn had begun is in the transcript as a queued one, not as a user entry."""

    def entry(self, **e):
        with open(self.path(SID), "a") as f:
            f.write(json.dumps({"timestamp": at(1).isoformat().replace("+00:00", "Z"), "sessionId": SID, **e}) + "\n")

    def test_the_queue_entry_and_the_attachment_count(self):
        msg = "[keep-alive] Sprint keep-warm"
        for e in ({"type": "queue-operation", "operation": "enqueue", "content": msg},
                  {"type": "attachment", "attachment": {"type": "queued_command", "prompt": msg, "origin": {"kind": "human"}}},
                  {"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": msg}]}}):
            open(self.path(SID), "w").close()
            self.assertFalse(ka._keepalive_landed(SID, at(0)))
            self.entry(**e)
            self.assertTrue(ka._keepalive_landed(SID, at(0)), e)
            self.assertFalse(ka._keepalive_landed(SID, at(2)))

    def test_other_queued_messages_dont(self):
        self.entry(type="queue-operation", operation="enqueue", content="<task-notification>")
        self.entry(type="queue-operation", operation="dequeue")
        self.entry(type="attachment", attachment={"type": "queued_command", "prompt": "owner: hi"})
        self.entry(type="attachment", attachment={"type": "file", "prompt": "[keep-alive] x"})
        self.assertFalse(ka._keepalive_landed(SID, at(0)))


if __name__ == "__main__":
    unittest.main()
