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
import fillup  # noqa: E402
import inbox  # noqa: E402
import inbox_worker as iw  # noqa: E402
import keepalive as ka  # noqa: E402
import run_now  # noqa: E402
import runner  # noqa: E402
import store  # noqa: E402
import test_sprint_job as sprint_job  # noqa: E402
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
        if stall.get("sending"):              # as the real one, right before it types
            stall["sending"]("msg")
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

    def test_without_any_sprint_every_start_runs_as_with_the_mode_off(self):
        """Sprint mode is on, the sprints table is empty; an error reading it starts nothing (D-171, D-235)."""
        def outcome(name):
            ka.save_state({"handled": {}, "fires": {}})
            self.fired = []
            _, got = getattr(self, name)(SID)
            return got, self.fired, sorted(ka.load_state()["handled"])
        for name in self.STARTS:
            with self.subTest(start=name):
                with mock.patch.object(actions, "SPRINT_READY", False):
                    off = outcome(name)
                self.assertEqual(outcome(name), off)
        self.assertEqual((ka.sprint_hold(self.now, SID), ka.sprint_held(self.now, SID), ka.driven_sprint(SID)), (None, (None,), None))
        self.assertIsNone(ka.plan_sprint_act(SID, self.now))
        with mock.patch.object(store, "open_sprint", side_effect=ValueError("unreadable")), self.assertRaises(ValueError):
            outcome("backstop")
        self.assertEqual(self.fired, [])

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

    def test_decide_names_the_open_sprint(self):
        u = ka.usage_cache_checked()
        self.assertEqual(ka.sprint_decide_lines(u, self.now), [])
        self.open()
        head, line = ka.sprint_decide_lines(u, self.now)
        self.assertIn("open sprint of alpha:", head)
        self.assertIn(f"Sprint #{self.row()['id']} (week-full): session", line)
        self.assertIn("(stop 93% until", line)
        self.assertIn("session unknown", ka.sprint_decide_lines(None, self.now)[1])
        with mock.patch.object(store, "open_sprint", side_effect=RuntimeError("db gone")):
            self.assertIn("sprint line NOT READ (RuntimeError: db gone)", ka.sprint_decide_lines(u, self.now)[0])
        with mock.patch.object(actions, "SPRINT_READY", False):
            self.assertEqual(ka.sprint_decide_lines(u, self.now), [])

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

    def landed(self, since, msg):
        return ka._sprint_landed(SID, {"at": since.isoformat(), "text": ka._sprint_text(msg)})

    def test_the_queue_entry_and_the_attachment_count(self):
        msg = "[keep-alive] Sprint keep-warm"
        for e in ({"type": "queue-operation", "operation": "enqueue", "content": msg},
                  {"type": "attachment", "attachment": {"type": "queued_command", "prompt": msg, "origin": {"kind": "human"}}},
                  {"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": msg}]}}):
            open(self.path(SID), "w").close()
            self.assertFalse(self.landed(at(0), msg))
            self.entry(**e)
            self.assertTrue(self.landed(at(0), msg), e)
            self.assertFalse(self.landed(at(2), msg))

    def test_other_queued_messages_dont(self):
        self.entry(type="queue-operation", operation="enqueue", content="<task-notification>")
        self.entry(type="queue-operation", operation="dequeue")
        self.entry(type="attachment", attachment={"type": "queued_command", "prompt": "owner: hi"})
        self.entry(type="attachment", attachment={"type": "file", "prompt": "[keep-alive] x"})
        self.assertFalse(self.landed(at(0), "[keep-alive] y"))

    def test_another_keep_alive_message_is_not_the_sprints(self):
        """S4 review 6: a hand-off's or a start's message typed after the attempt is no answer to it."""
        self.entry(type="user", message={"role": "user", "content": "[keep-alive] Hand-off #3: go on"})
        self.assertFalse(self.landed(at(0), "[keep-alive] Sprint keep-warm (sprint #1)"))
        self.assertFalse(ka._sprint_landed(SID, {"at": at(0).isoformat()}))              # a try that typed nothing

    def test_a_long_message_with_line_breaks(self):
        msg = "[keep-alive] Sprint\n(D-403)  " + "word " * 100
        self.entry(type="user", message={"role": "user", "content": msg.replace("\n", " ")})
        self.assertTrue(self.landed(at(0), msg))


class Beside(Gate):
    """The review of S4: what the sprint's hold means for the messages, the wakes and the other projects."""

    def setUp(self):
        super().setUp()
        for obj, name, value in ((store, "_utcnow", lambda: self.now), (iw, "log", self.logs.append),
                                 (iw, "delivery_hold", lambda sid, path, now: self.at_limit(sid)),
                                 (ka, "progress_note", lambda line: None),
                                 (failstop, "_notify", lambda s, b="": self.alerts.append((self.now, s, b)))):
            m = mock.patch.object(obj, name, value)
            m.start()
            self.addCleanup(m.stop)
        self.limited = {SID, OTHER}
        self.write_other(at(-10))
        self.conn = store.connect()
        self.addCleanup(self.conn.close)

    def at_limit(self, sid):
        return ("at its usage limit", None) if sid in self.limited else (None, "send-keys")

    def write_other(self, t):
        with open(self.path(OTHER), "a") as f:
            f.write(json.dumps({"timestamp": t.isoformat(), "sessionId": OTHER, "type": "user",
                                "message": {"role": "user", "content": "hi"}}) + "\n")

    def do(self, action, **kw):
        r = actions.perform(self.conn, action, kw, actor="owner", via="cli")
        self.conn.commit()
        return r

    def now_msg(self, sid):
        m = actions.perform(self.conn, "inbox.post", {"text": "Is it live?", "session_id": sid}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "now", "reason": "a question"},
                        actor="runner:inbox", via="runner")
        self.conn.commit()
        return m["id"]

    def deliver(self, mid, now):
        self.now = now
        r = iw.deliver(self.conn, store.get_inbox(self.conn, mid), now, verify=lambda *a: None)
        self.conn.commit()
        return r

    def until(self, mid):
        return inbox.hold_until(store.get_inbox(self.conn, mid), now=self.now)

    def test_a_message_held_during_a_sprint_has_no_deadline(self):
        """S4 review 1, D-422: the start it would wait for is skipped, in every project; it must not error and pause."""
        for sid in (SID, OTHER):
            with self.subTest(session=sid[:8]):
                if not self.conn.execute("SELECT 1 FROM sprints WHERE status='open'").fetchone():
                    self.open()
                mid = self.now_msg(sid)
                for h in (0, 6, 30, 80):
                    self.assertEqual(self.deliver(mid, at(h * 60)), "held")
                    self.assertIsNone(self.until(mid))
                self.assertTrue(inbox.message_view(store.get_inbox(self.conn, mid))["tip"].startswith("Held: "))
                self.assertEqual((self.alerts, failstop.paused(session=sid)["paused"]), ([], False))
                self.limited.discard(sid)
                self.assertEqual(self.deliver(mid, at(81 * 60)), "delivered")

    def test_after_the_sprint_the_deadline_counts_from_its_end(self):
        self.open()
        mid = self.now_msg(OTHER)
        self.assertEqual(self.deliver(mid, at(0)), "held")
        end = at(50 * 60)
        self.stop(end)
        ka._sprint_forget(self.row()["id"])
        deadline = ka.schedule.next_session_start(end)
        self.assertEqual(self.deliver(mid, end + MIN), "held")
        self.assertEqual(self.until(mid), deadline)
        self.assertEqual(self.deliver(mid, deadline + iw.START_GRACE - MIN), "held")
        self.assertEqual(self.deliver(mid, deadline + iw.START_GRACE), "failed")
        self.assertTrue(failstop.paused(session=OTHER)["paused"])

    def test_a_message_waiting_beside_a_paused_sprint(self):
        """The other projects' starts run then: theirs counts from the pause; the sprint's own message keeps waiting."""
        self.open()
        mine, other = self.now_msg(SID), self.now_msg(OTHER)
        self.deliver(mine, at(0))
        self.deliver(other, at(0))
        self.now = at(50 * 60)
        self.do("automation.set_project", project="alpha", paused=True, reason="x")
        self.assertEqual(self.until(other), ka.schedule.next_session_start(self.now))
        self.assertIsNone(self.until(mine))

    def test_sprint_mode_off_leaves_the_deadline(self):
        self.open()
        with mock.patch.object(actions, "SPRINT_READY", False), \
                mock.patch.object(ka, "sprint_held", side_effect=AssertionError("off")):
            mid = self.now_msg(OTHER)
            self.assertEqual(self.deliver(mid, at(0)), "held")
            self.assertEqual(self.until(mid), ka.schedule.next_session_start(at(0)))

    def wakes(self):
        return [r for r in store.list_requests(self.conn, limit=100) if r["kind"] == "proposal_review"]

    def test_an_agents_proposal_starts_no_other_project(self):
        """S4 review 2: no request while the sprint is open, one already filed is refused; the wake comes after it."""
        self.open()
        self.limited.clear()
        self.patched("stall_status", lambda sid, now: ("IDLE", "", {}))
        r = actions.perform(self.conn, "request.wake", {"project": "beta"}, actor="runner:inbox", via="runner")
        self.assertEqual(run_now.proposal_review(self.conn, r, self.now),
                         ("refused", "a sprint is going: an agent's proposal waits until it is over", None))
        self.conn.execute("DELETE FROM action_requests")
        mid = store.add_proposal_notice(self.conn, OTHER, "P-1 by agent:x (task.edit): task.edit #3: title='x'", "agent:x")["id"]
        self.conn.commit()
        with mock.patch.object(runner, "wake", lambda *a, **k: True):
            for h in (0, 30):
                self.assertEqual(self.deliver(mid, at(h * 60)), "held")
            self.assertEqual((self.wakes(), self.fired, self.alerts), ([], [], []))
            self.stop()
            ka._sprint_forget(self.row()["id"])
            self.assertEqual(self.deliver(mid, self.now + MIN), "held")
        self.assertEqual(len(self.wakes()), 1)

    def test_a_sprint_opened_while_a_proposal_wake_waits_for_the_lock(self):
        """Nothing is typed and the request is refused, not failed (that would alert and pause)."""
        self.limited.clear()
        self.patched("stall_status", lambda sid, now: ("IDLE", "", {}))
        r = actions.perform(self.conn, "request.wake", {"project": "beta"}, actor="runner:inbox", via="runner")
        self.conn.commit()
        with mock.patch.object(ka, "session_lock", lambda sid, wait=None: self.open() and object()):
            got = run_now.proposal_review(self.conn, r, self.now)
        self.assertEqual(got, ("refused", run_now.SPRINT_WAITS, OTHER))
        self.assertEqual((self.fired, self.alerts), ([], []))

    def test_a_long_turn_after_the_end_holds_only_its_own_session(self):
        """S4 review 3: the other projects wait 20 minutes at most, by their own start or by a pick."""
        self.open()
        self.stop()
        self.now = at(19)
        self.assertEqual(self.backstop(OTHER)[1], ka.SPRINT_ENDING)
        self.now = at(21)
        self.assertEqual(ka.sprint_hold(self.now, SID)[1], "ending")
        self.assertEqual(self.backstop(SID)[1], ka.SPRINT_ENDING)
        self.assertIsNone(self.backstop(OTHER)[1])
        self.assertEqual(self.fired, [(OTHER, "k-any")])
        cands = [{"name": "alpha", "session": SID}, {"name": "beta", "session": OTHER}]
        got, passed = ka._pass_over(cands)
        self.assertEqual((got["name"], len(passed)), ("beta", 1))
        self.assertEqual(ka._pass_over(cands[:1])[0]["name"], "alpha")                    # no other one: it waits

    def request(self, project="alpha"):
        r = self.do("request.add", kind="work_on_now", target=project)
        return run_now.work_on_now(self.conn, r, self.now)

    def test_run_now_on_the_sprints_own_project(self):
        """S4 review 4: refused in every state of the sprint, saying which; another project's still starts."""
        self.patched("stall_status", lambda sid, now: ("IDLE", "", {}))
        self.patched("tmux_name", lambda sid: "afc-x")
        self.open("extra-reset", started=False)
        says = []

        def refused():
            self.assertEqual((says.append(self.request()) or says[-1])[0], "refused")
            self.conn.execute("DELETE FROM action_requests")
            self.conn.commit()
            return says[-1][1]
        self.assertIn("is just starting", refused())                 # its start message isn't out or answered yet
        ka._sprint_note(self.row()["id"], started=True)
        self.assertIn("is going", refused())
        self.do("automation.set_project", project="alpha", paused=True, reason="x")
        self.assertIn("paused", refused())
        self.do("automation.set_project", project="alpha", paused=False)
        self.conn.execute("UPDATE sprints SET status='waiting_extra_reset'")
        self.conn.commit()
        self.assertIn("waits for your extra reset", refused())
        self.assertEqual(self.fired, [])
        self.assertEqual(self.request("beta")[0], "started")

    def test_a_paused_sprint_lets_the_others_start_and_goes_on_when_resumed(self):
        """S4 review 7, D-422."""
        self.open()
        self.do("automation.set_project", project="alpha", paused=True, reason="x")
        self.assertIsNone(self.backstop(OTHER)[1])
        self.assertEqual(self.fired, [(OTHER, "k-any")])             # beta's run is going from here on
        self.run_until(at(70))
        self.assertEqual(self.typed, [])
        self.do("automation.set_project", project="alpha", paused=False)
        self.write(SID, "assistant", self.now)
        self.run_until(at(130))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_ping"])
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))
        self.window(OTHER)
        self.assertEqual(len(self.fired), 1)                         # skipped again
        self.do("automation.set", paused=True, reason="by hand")     # an install-wide pause lifts nothing
        self.assertEqual(ka.sprint_hold(self.now)[1], "open")

    # ---- the re-check of S4

    raw = sprint_job.SprintAndChatRun.raw

    def parts(self):
        return ka.load_watch().get("sprint")

    def ended_while_paused(self):
        """A sprint stopped while automation is paused: its end message is still to come."""
        self.patched("stall_status", lambda sid, now, *a: ("IDLE", "", None))
        self.patched("tmux_name", lambda sid: "afc-x")
        self.open()
        self.limited.clear()
        self.do("automation.set", paused=True, reason="by hand")
        self.stop(at(30))
        self.now = at(60)

    def goes_on(self):
        """The new run worked, the pause is cleared: what is due for the sprint then."""
        self.write(SID, "assistant", self.now)
        self.do("automation.set", paused=False)
        self.now = at(65)
        self.patched("_sprint_busy", lambda path, now: None)
        ka.plan_sprint_act(SID, self.now)
        return self.act()

    def test_a_run_now_after_the_end_gets_no_end_message(self):
        self.patched("STATE_FILE", None)                             # the DB: two writers' saves are merged
        self.ended_while_paused()
        self.assertEqual(self.request()[0], "started")
        self.assertFalse(self.parts())
        self.assertIn(at(30).isoformat(), ka.load_state()["run_stops"])       # the sprint's own run is over, not the new one
        self.assertIsNone(self.goes_on())
        self.assertEqual(ka.run_active(SID, self.now, ka.load_state()), at(60))

    def test_a_refused_run_now_leaves_the_end_message(self):
        self.ended_while_paused()
        with mock.patch.object(self, "preflight", (False, ["attached: the owner has it open"], None)), \
                mock.patch.object(ka, "owner_holds", lambda problems: True):
            self.assertEqual(self.request()[0], "refused")
        self.assertTrue(self.parts())
        self.assertTrue(self.goes_on()["key"].endswith(":e"))

    def test_a_run_started_in_chat_after_the_end_gets_no_end_message(self):
        """D-417: also when it began while automation was paused and nothing of the sprint was planned."""
        self.ended_while_paused()
        self.now = at(31)
        self.job("watch")
        self.assertTrue(self.parts())
        self.assertEqual(len(sprint_job.SprintAndChatRun.worked(self, 40)), 1)
        self.assertTrue(self.parts())                                # paused: nothing is planned yet
        self.assertIsNone(self.goes_on())
        self.assertFalse(self.parts())

    def test_a_paused_sprint_is_no_running_run(self):
        """D-422: another project's window start keeps its own late timing (D-274), it isn't chained to the sprint."""
        self.open()
        self.now = n = ka.schedule.next_session_start(at(0))
        self.write(SID, "assistant", n - 5 * MIN)                    # its last turn may still go on
        late = {"start": n + timedelta(hours=2), "end": ka.session_window_end(n), "resets_inside": False, "reason": "late"}
        for name, value in (("_fillup_rows", lambda *a: []), ("_fillup_ratio", lambda *a: None)):
            self.patched(name, value)

        def timing():
            with mock.patch.object(fillup, "run_start", lambda **kw: dict(late)):
                return ka.run_timing(OTHER, n, {"session": {}}, {"go": True})
        self.assertEqual((ka.run_active(SID, n), timing()["start"]), (at(0), n))              # going: chained
        self.do("automation.set_project", project="alpha", paused=True, reason="x")
        self.assertEqual((ka.run_active(SID, n), ka.running_session(n), timing()["start"]), (None, None, late["start"]))
        self.do("automation.set_project", project="alpha", paused=False)
        self.assertEqual(ka.running_session(n), SID)

    def test_the_own_sessions_deadline_counts_from_the_dropped_record(self):
        """D-422: its starts are held back until the end message is done with, however long that takes."""
        self.open()
        mine, other = self.now_msg(SID), self.now_msg(OTHER)
        for mid in (mine, other):
            self.assertEqual(self.deliver(mid, at(0)), "held")
        n = ka.schedule.next_session_start(at(0))
        end = n - 10 * MIN
        self.stop(end)
        self.now = n + 2 * 60 * MIN
        self.assertEqual(self.deliver(mine, self.now), "held")
        self.assertIsNone(self.until(mine))
        self.do("automation.set_project", project="alpha", paused=True, reason="x")
        self.assertIsNone(self.until(mine))                          # nothing is sent meanwhile either
        self.do("automation.set_project", project="alpha", paused=False)
        ka._sprint_forget(self.row()["id"])
        dropped = self.now
        self.assertEqual(self.deliver(mine, dropped + MIN), "held")
        self.assertEqual((self.until(mine), self.until(other)),
                         (ka.schedule.next_session_start(dropped), ka.schedule.next_session_start(end)))
        self.assertEqual((self.alerts, failstop.paused(session=SID)["paused"]), ([], False))


if __name__ == "__main__":
    unittest.main()
