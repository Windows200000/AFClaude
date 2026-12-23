#!/usr/bin/env python3
"""Offline tests for chat_run.py (D-417): when a chat with the task-manager is a run, on the workers and
prompts run_metrics.main_work reads from a transcript, and what each end of the last run (a clean stop,
a /clear, a limit, the 5 h cap) asks of the next one. Pure; the record and its readers: test_compaction.py
(RunStartedInChat)."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic, before the AFClaude imports)
import chat_run as cr  # noqa: E402
import run_metrics  # noqa: E402

UTC = timezone.utc
T = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
IDLE, L = timedelta(minutes=15), timedelta(hours=5)
SID = "abcdef01-2345-4678-9abc-def012345678"


def m(minutes):
    return T + timedelta(minutes=minutes)


def user(at, text, **kw):
    return {"type": "user", "timestamp": m(at).isoformat(), "message": {"role": "user", "content": text}, **kw}


def owner(at, text="please build it"):
    return user(at, text, origin={"kind": "human"}, promptSource="typed")


def inbox(at):
    return owner(at, "[AFClaude inbox #7] The owner wrote this on the dashboard: go on")


def keepalive(at):
    return owner(at, "[keep-alive] Save your work now")


def report(at, tid="w1"):
    """A worker's report (or a timer's end): it starts a turn of its own."""
    return user(at, f"<task-notification>\n<task-id>{tid}</task-id>\n</task-notification>",
                origin={"kind": "task-notification"})


def handback(at, tid="w1"):
    return user(at, f'Another Claude session sent a message: <agent-message from="{tid}">done</agent-message>',
                origin={"kind": "peer"}, isMeta=True)


def worker(at, tid="w1"):
    return {"type": "user", "timestamp": m(at).isoformat(), "toolUseResult": {"status": "async_launched", "agentId": tid},
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u" + tid, "content": "ok"}]}}


def resumed(at, tid="w1"):
    """A finished worker woken again by a message."""
    return dict(worker(at, tid), toolUseResult={"success": True, "message": f"Resuming agent {tid[:7]}",
                                                "resumedAgentId": tid, "revivedAgentId": tid})


def timer(at, tid="b1"):
    use = {"type": "assistant", "timestamp": m(at).isoformat(), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "u" + tid, "name": "Bash", "input": {"command": "sleep 2400"}}]}}
    res = dict(worker(at, tid), toolUseResult={"backgroundTaskId": tid})
    return [use, res]


def stop(at, tid):
    """The session stopped this background task itself (TaskStop)."""
    return {"type": "assistant", "timestamp": m(at).isoformat(), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "k" + tid, "name": "TaskStop", "input": {"task_id": tid}}]}}


class Detect(unittest.TestCase):
    def run_at(self, now, *entries, fires=(), stops=(), limits=(), waited=(), newest=None):
        flat = [x for e in entries for x in (e if isinstance(e, list) else [e])]
        flat = [e for e in flat if e["timestamp"] <= m(now).isoformat()]        # the transcript as it is then
        work = run_metrics.main_work(flat, datetime.min.replace(tzinfo=UTC), m(now))
        before = cr.last([m(t) for t in fires], [m(t) for t in stops], [m(t) for t in limits], m(now), L,
                         [m(t) for t in waited])
        return cr.detect(work, m(now), before, m(now if newest is None else newest), IDLE, L)

    def test_a_reports_turn_that_launches_new_work_is_a_run_from_the_owners_message(self):
        for back in (report, handback):
            chat = [owner(0), worker(2), back(8), worker(9, "w2")]
            self.assertIsNone(self.run_at(7, *chat[:2]))
            self.assertEqual(self.run_at(10, *chat), cr.ChatRun(m(0), cr.BY_OWNER))

    def test_a_timer_launched_by_a_report_counts_too(self):
        self.assertEqual(self.run_at(10, owner(0), worker(2), report(8), timer(9)).at, m(0))

    def test_a_worker_still_running_a_quarter_of_an_hour_after_the_owners_message(self):
        chat = [owner(0), worker(2)]
        self.assertIsNone(self.run_at(14, *chat))
        self.assertEqual(self.run_at(15, *chat), cr.ChatRun(m(0), cr.BY_OWNER))
        # the owner goes on chatting meanwhile: counted from the last message
        self.assertIsNone(self.run_at(20, *chat, owner(10)))
        self.assertEqual(self.run_at(25, *chat, owner(10)).at, m(10))

    def test_a_quick_look_up_or_a_timer_alone_stays_a_chat(self):
        self.assertIsNone(self.run_at(9, owner(0), worker(2), report(8)))
        self.assertIsNone(self.run_at(40, owner(0), worker(2), report(8), owner(39)))
        self.assertIsNone(self.run_at(30, owner(0), timer(2)))
        self.assertIsNone(self.run_at(30, owner(0), owner(20)))

    def test_a_quiet_session_is_none(self):
        """A worker that never reported (killed) keeps nothing going: nothing was written since."""
        self.assertIsNone(self.run_at(60, owner(0), worker(2), newest=5))
        self.assertIsNone(self.run_at(19, owner(0), worker(2), newest=5))

    def test_an_inbox_message_is_the_owners(self):
        """(a) of the brief: a dashboard message AFClaude types in starts the owner's turn."""
        chat = [inbox(0), worker(2)]
        self.assertIsNone(self.run_at(10, *chat))
        self.assertEqual(self.run_at(16, *chat), cr.ChatRun(m(0), cr.BY_OWNER))
        self.assertIsNone(self.run_at(12, owner(0), worker(1), report(5), inbox(8), worker(9, "w2")))

    def test_a_keep_alive_turn_is_neither_the_owners_nor_a_sign(self):
        self.assertIsNone(self.run_at(5, keepalive(0), worker(2)))

    def test_a_notice_only_written_to_the_transcript_starts_no_turn(self):
        notice = dict(report(1), queueTranscriptOnly=True)
        self.assertIsNone(self.run_at(5, owner(0), notice, worker(2)))

    def test_after_a_clean_stop_only_the_owner_starts_a_new_run(self):
        """(b) of the brief: late reports of the stopped run's workers, whatever their turns launch."""
        late = [keepalive(0), worker(10), worker(11, "w2"), report(62), worker(63, "w3"), report(64, "w2"), timer(65)]
        for now in (66, 90, 200):
            self.assertIsNone(self.run_at(now, *late, fires=[0], stops=[60]))
        # the owner writes again: only what is launched after that counts
        self.assertIsNone(self.run_at(100, *late, owner(80), fires=[0], stops=[60]))
        chat = late + [owner(80), worker(82, "w4"), report(84, "w4"), worker(85, "w5")]
        self.assertEqual(self.run_at(86, *chat, fires=[0], stops=[60]), cr.ChatRun(m(80), cr.BY_OWNER))

    def test_after_a_clear_that_ended_a_run_the_ready_turn_starts_none(self):
        """(b) too: the save prompt's and the hand-off's turns; a stop with no run before it as well."""
        for fires in ([], [-60]):
            self.assertIsNone(self.run_at(30, keepalive(1), worker(2), report(20), worker(21, "w2"),
                                          fires=fires, stops=[0]))

    def test_work_ordered_before_a_waiting_chats_clear_is_a_run_when_it_starts(self):
        """"Start the export at 22:00", then an idle /clear: the timer set again after it starts the work, and the
        owner has nothing to write any more. A limit in between changes nothing; a later stop does."""
        chat = [keepalive(1), timer(2), report(30, "b1"), worker(31)]
        want = cr.ChatRun(m(30), cr.BY_OWNER_WAITED)
        self.assertIsNone(self.run_at(29, *chat, stops=[0], waited=[0]))
        self.assertEqual(self.run_at(32, *chat, stops=[0], waited=[0]), want)
        self.assertEqual(self.run_at(32, *chat, stops=[-40, 0], waited=[0], fires=[-90], limits=[10]), want)
        self.assertIsNone(self.run_at(32, *chat, stops=[0]))                                # any other /clear
        self.assertIsNone(self.run_at(32, *chat, stops=[0, 20], waited=[0]))
        self.assertIsNone(self.run_at(32, *chat, stops=[0], waited=[0], fires=[20]))         # that run is going
        self.assertEqual(self.run_at(32, *chat, stops=[0], waited=[0], fires=[5], limits=[10]),
                         cr.ChatRun(m(30), cr.WENT_ON))                                       # it went on after a limit

    def test_a_worker_woken_again_is_open_work(self):
        """SendMessage to a finished worker: open until it reports once more (its first report ended the launch)."""
        chat = [owner(0), worker(2), report(8), resumed(9)]
        self.assertEqual(self.run_at(10, *chat), cr.ChatRun(m(0), cr.BY_OWNER))
        work = run_metrics.main_work(chat + [report(40)], T, m(60))
        self.assertEqual([t[:2] for t in work["tasks"]], [(m(2), m(8)), (m(9), m(40))])
        work = run_metrics.main_work([worker(2), worker(3), resumed(9)], T, m(60))            # one launch, told twice
        self.assertEqual([t[:2] for t in work["tasks"]], [(m(2), None), (m(9), None)])
        self.assertTrue(cr.waits(run_metrics.main_work(chat, T, m(60)), m(60), L, m(300)))

    def test_an_open_run_gets_no_second_record(self):
        chat = [owner(5), worker(6), report(8), worker(9, "w2")]
        self.assertIsNone(self.run_at(30, *chat, fires=[0]))
        self.assertIsNone(self.run_at(30, *chat, fires=[0], stops=[-5]))

    def test_after_a_limit_work_that_goes_on_by_itself_is_a_new_run(self):
        """D-402: the session's own timer wakes it after the reset; no message of the owner needed."""
        chat = [keepalive(0), worker(2), report(70), worker(71, "w2")]
        got = self.run_at(72, *chat, fires=[0], limits=[60])
        self.assertEqual(got, cr.ChatRun(m(70), cr.WENT_ON))

    def test_after_the_cap_the_next_window_is_a_new_run(self):
        chat = [keepalive(0), worker(200), report(310), worker(311, "w2")]
        self.assertIsNone(self.run_at(299, *chat[:2], fires=[0]))
        self.assertEqual(self.run_at(312, *chat, fires=[0]), cr.ChatRun(m(310), cr.WENT_ON))

    def test_work_older_than_a_session_is_the_run_going_now(self):
        """First seen late (AFClaude was down): the record is the current run's, never one that is over."""
        chat = [owner(0)] + [e for i in range(0, 420, 60) for e in (worker(i + 1, f"w{i}"), report(i + 59, f"w{i}"))]
        got = self.run_at(400, *chat)
        self.assertEqual(got, cr.ChatRun(m(359), cr.BY_OWNER_EARLIER))          # not the fired run's before it
        got = self.run_at(400, keepalive(0), *chat[1:], fires=[-310])
        self.assertEqual(got, cr.ChatRun(m(359), cr.WENT_ON))

    def test_a_run_waits_as_long_as_something_of_its_own_is_open(self):
        def waits(at, *es, end=300):
            es = [e for x in es for e in (x if isinstance(x, list) else [x])]
            return cr.waits(run_metrics.main_work(es, T - timedelta(days=1), m(at)), m(at), L, m(end))
        self.assertTrue(waits(40, owner(0), timer(1)))                          # 22.12. 19:12: until the next window
        self.assertTrue(waits(40, owner(0), worker(1)))
        self.assertFalse(waits(45, owner(0), timer(1), report(41, "b1")))
        self.assertFalse(waits(40, owner(0)))
        self.assertFalse(waits(302, owner(0), timer(1)))                        # died with its process: never reports
        chat = [owner(0), worker(1), report(30), owner(400), timer(401)]
        self.assertFalse(waits(420, *chat))                                     # a plain chat after the run's cap
        again = [owner(0), worker(280), report(302), timer(303), owner(400), stop(401, "b1"), timer(402, "b2")]
        self.assertTrue(waits(420, *again))                                     # its timer set again in the owner's turn
        self.assertTrue(waits(500, *again, owner(490), stop(491, "b2"), timer(492, "b3")))       # and once more
        self.assertFalse(waits(420, *again[:3], timer(303), report(390, "b1"), *again[4:5], timer(402, "b2")))    # it had ended
        self.assertFalse(waits(620, owner(0), worker(1), timer(2), owner(600), timer(601)))      # died hours before
        self.assertTrue(waits(420, *chat, end=401))                             # in the run: the owner's order for it
        self.assertTrue(waits(420, owner(0), worker(280), report(400), timer(401)))       # its own turn
        self.assertFalse(waits(120, owner(0), worker(1), report(30), owner(100), timer(101), end=60))     # a limit

    def test_the_owners_message_that_started_it(self):
        sid = "abcdefgh-1"
        rec = {"kind": cr.KIND, "reason": cr.BY_OWNER, "at": m(0).isoformat(), "session": "other-after-a-clear"}
        key = cr.key_of(m(0), sid)
        self.assertEqual(cr.owner_start(key, rec, sid), m(0))
        self.assertIsNone(cr.owner_start(key, rec, rec["session"]))              # typed in the session before the /clear
        self.assertIsNone(cr.owner_start(key, dict(rec, reason=cr.WENT_ON), sid))
        self.assertIsNone(cr.owner_start(key, {"at": m(0).isoformat()}, sid))    # a fired run

    def test_the_key_is_the_transcripts_time(self):
        self.assertEqual(cr.key_of(T, SID), "chat-run-2026-12-22T09:00:00+00:00-abcdef01")
        self.assertEqual(cr.key_of(T.astimezone(timezone(timedelta(hours=1))), SID), cr.key_of(T, SID))
        self.assertTrue(cr.is_chat({"kind": "chat"}))
        self.assertFalse(cr.is_chat({"result": "continued-in-place"}) or cr.is_chat("chat") or cr.is_chat(None))


if __name__ == "__main__":
    unittest.main()
