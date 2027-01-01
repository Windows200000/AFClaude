#!/usr/bin/env python3
"""Offline tests for the compaction of the task-manager (D-144, D-233, D-234, D-238; design §5.5):
the watcher's compaction_pass compacts when a run ended (D-224) or after 50 min idle, while the
prompt cache is warm, only at or above the threshold (compaction_threshold_tokens, D-307), and during
a run once the context passed it (D-307: the run goes on after it, and background subagents may
still be working); otherwise never while a run uses the session, a turn or subagent runs or the
owner is typing; the save prompt right before the /clear (D-233, D-328), asked for again when a turn
(a task notification) made it out of date, the fresh hand-off given back and consumed; every failure or timeout on the way
(no new hand-off, a busy session, no new session after /clear, DB and send failures) is recorded and
pauses automation (D-234/D-235). Starts never compact any more; they wait for a running one.
A fake tmux (fire / preflight / owner_typing) and a fake transcript; no real Claude, no tmux."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import afclaude_config  # noqa: E402
import compact_timing as ct  # noqa: E402
import fillup  # noqa: E402
import inbox_worker  # noqa: E402
import keepalive as ka  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
SID = "abcdef01-2345-4678-9abc-def012345678"
L = timedelta(hours=5)
NIGHT = datetime(2026, 10, 5, 21, 0, tzinfo=UTC)        # Mon 23:00 Berlin (CEST): the night's first start
S2 = NIGHT + L                                          # 04:00 Berlin: the second session-window start
RESET = S2                                              # the 23:00 run's session window resets at 04:00
SAVE = "[keep-alive] Save your work now"
RESEND = "[keep-alive] No new hand-off found"
REFRESH = "[keep-alive] Your hand-off #"
AFTER = "[keep-alive] This session was cleared after a hand-off"
NEW = "fedcba98-7654-4321-8abc-def012345678"             # the id the fake session goes on with after /clear
PID = 4242                                              # the fake session's process
CLEAR = "<command-name>/clear</command-name>"
_N = [0]
RUN_ACTIVE = ka.run_active


def entry(kind, ts, **kw):
    e = {"type": kind, "timestamp": ts.isoformat().replace("+00:00", "Z")}
    e.update(kw)
    return e


def assistant(ts, stop="end_turn", text="ok", content=None, ctx=None, write=0):
    """An assistant entry; ctx: a request with usage (a context of ctx tokens, `write` of them written)."""
    _N[0] += 1
    e = entry("assistant", ts, uuid=f"a-{_N[0]}", requestId=f"req-{_N[0]}",
              message={"role": "assistant", "model": "claude-opus-5-5", "stop_reason": stop,
                       "content": content or [{"type": "text", "text": text}]})
    if ctx is not None:
        e["message"]["usage"] = {"input_tokens": 2, "cache_creation_input_tokens": write,
                                 "cache_read_input_tokens": ctx - write - 2, "output_tokens": 400,
                                 "cache_creation": {"ephemeral_1h_input_tokens": write}}
    return e


def owner(ts, text="owner: a question"):
    return entry("user", ts, origin={"kind": "human"}, promptSource="typed",
                 message={"role": "user", "content": text})


def keepalive_msg(ts, text="[keep-alive] A new run starts: go"):
    return entry("user", ts, origin={"kind": "human"}, promptSource="typed", message={"role": "user", "content": text})


def store_driven(sid):
    """The live driven row's id for `sid` (None: ended or none)."""
    conn = store.connect()
    try:
        r = store.get_driven_session(conn, sid)
    finally:
        conn.close()
    return sid if r and not r.get("ended_at") else None


class Env(unittest.TestCase):
    """Temp state files, transcripts root and PROGRESS.md; the keep-alive's host calls faked."""
    NAMES = ("PROJECTS_DIR", "STATE_FILE", "PROGRESS_FILE", "FILLUP_FILE", "DEFER_FILE",
             "USAGE_STATE_FILE", "alert", "fire", "preflight", "read_usage_cache", "db_paused",
             "agent_entries", "_limit_hit_in", "fresh_usage", "budget_eval", "CLEAR_TIMEOUT",
             "COMPACT_IDLE_WAIT", "COMPACT_POLL", "SAVE_TIMEOUT", "_fire_usage", "owner_typing", "start_soon",
             "VERIFY_TIMEOUT", "COMPACT_LOCK_WAIT", "COMPACT_TURN_WAIT", "session_idle", "SESSIONS_DIR",
             "registry_holders")

    def setUp(self):
        testenv.clear_settings()
        testenv.set_setting("compaction_threshold_tokens", 150_000)      # fixed; OwnPoint tests the calculated one
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.old = {n: getattr(ka, n) for n in self.NAMES}
        ka.PROJECTS_DIR = d
        ka.STATE_FILE, ka.PROGRESS_FILE = os.path.join(d, "state.json"), os.path.join(d, "PROGRESS.md")
        testenv.notes_project(d)                     # the progress notes go to its doc in the DB (§7.7)
        self.addCleanup(self.manage(d))              # ... SID is its task-manager (3c S1: the texts' project)
        self.drive(d)                                # ... with its driven row (tmux name), D-328's follow moves it
        ka.FILLUP_FILE = os.path.join(d, "fillup.json")
        ka.DEFER_FILE, ka.USAGE_STATE_FILE = os.path.join(d, "deferred.json"), os.path.join(d, "usage.json")
        ka.alert = lambda subject, body="": self.alerts.append(subject)
        ka.preflight = lambda sid: (True, [], "send-keys")
        ka.db_paused = lambda what: False
        ka.agent_entries = lambda sid: []
        ka._limit_hit_in = lambda sid, reset: False
        ka._fire_usage = lambda: None
        ka.owner_typing = lambda sid, now: self.typing
        ka.start_soon = lambda sid, now: self.soon
        ka.COMPACT_POLL = 0
        ka.VERIFY_TIMEOUT = timedelta(seconds=2)
        self.typing = self.soon = None
        self.turn = self.turn_polls = 0
        self.turn_handoff = None
        self.alerts, self.sent = [], []
        self.fire_kw = []                                   # fake_fire's keyword arguments (driver, prompt, ...)
        self.now = datetime.now(UTC)
        self.usage = {"session": {"percent": 50.0, "resets_at": self.now + timedelta(hours=2)},
                      "weekly": {"percent": 40.0, "resets_at": self.now + timedelta(days=3)},
                      "fetched_at": self.now - timedelta(minutes=3)}
        ka.read_usage_cache = lambda: self.usage
        self.clears = True                                  # the fake session goes on as NEW on /clear
        self.live = SID                                     # ... the id its process (PID) has now
        ka.SESSIONS_DIR = os.path.join(d, "sessions")
        os.makedirs(ka.SESSIONS_DIR)
        ka.registry_holders = lambda sid: {PID} if sid == self.live else set()
        self.saves = "write"                                # ... and answers the save prompt (see fake_fire)
        self.resaves = "silent"                             # ... and its re-send (the same modes)
        self.refreshes = "write"                            # ... and a hand-off asked for again (D-307)
        self.after_save = []                                # [(input, turn polls)]: what arrives after a hand-off
        self.save_summary = "Fresh state at the compaction."
        self.save_extra = {}                                # more hand-off body fields (they replace next_steps)
        ka.fire = self.fake_fire
        self.proj = os.path.join(d, "-proj")
        os.makedirs(self.proj)
        self.path = os.path.join(self.proj, f"{SID}.jsonl")
        ka._COMPACT_TRIED.clear()
        ka._COMPACT_LINE = None
        ct._CACHE.clear()
        testenv.seen_sizes(**{"claude-opus-5-5 ": {"high": 500_000}})      # no version in these transcripts: no cap
        self.idle_transcript()
        self.addCleanup(testenv.unpause)

    def manage(self, d):
        """Make SID the task-manager of the project in `d` (its notes project). -> the cleanup."""
        return testenv.managed_project("notes-" + os.path.basename(os.path.normpath(d)), SID)

    def drive(self, d):
        """SID's live driven row: the task-manager of the notes project, in tmux afc-test."""
        conn = store.connect()
        try:
            p = store.get_project(conn, "notes-" + os.path.basename(os.path.normpath(d)))
            with store.transaction(conn):
                conn.execute("DELETE FROM driven_sessions")
                store.upsert_driven_session(conn, SID, kind="task-manager", tmux="afc-test", project_id=p["id"], cwd=d)
        finally:
            conn.close()

    def tearDown(self):
        for n, v in self.old.items():
            setattr(ka, n, v)
        self.tmp.cleanup()
        testenv.clear_settings()
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM handoffs")
                conn.execute("DELETE FROM driven_sessions")
        finally:
            conn.close()

    # ---- the fake session
    def write(self, entries, mode="w"):
        with open(self.path, mode) as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")
        ct._CACHE.clear()

    def make_old(self):
        t = datetime.now(UTC).timestamp() - 600
        os.utime(self.path, (t, t))

    def idle_transcript(self, ctx=300_000, idle=timedelta(minutes=55)):
        """The owner asked something; the reply (a request with a context of ctx) came `idle` ago."""
        last = self.now - idle
        self.write([owner(last - timedelta(minutes=1)), assistant(last, ctx=ctx, write=5000)])
        self.make_old()

    def fake_fire(self, sid, cwd, message, plan, new=False, **kw):
        """ka_resume.sh into a live tmux session: the message is typed; the fake Claude compacts on
        /clear (its process's registry entry names NEW, whose new transcript starts with the /clear
        entry; the tmux session then runs NEW: typing into SID fails the test), answers the save prompt as
        self.saves says (write: a hand-off into the DB, then "HANDOFF SAVED"; silent: a reply
        without one; hang: still working on it; ignore: nothing reaches the transcript) and answers
        anything else. The transcript is then quiet (old mtime), so the session reads as idle.
        Like keepalive.fire, it needs `driver` (auto | owner) and `prompt` (usage split S2): a caller
        that doesn't say fails the test."""
        if kw.get("driver") not in ("auto", "owner") or not kw.get("prompt"):
            raise TypeError(f"fire() needs driver= (auto|owner) and prompt=, got {kw}")
        if plan == "send-keys" and sid != self.live:
            raise AssertionError(f"typed into {sid[:8]}, but the tmux session runs {self.live[:8]}")
        self.fire_kw.append(kw)
        self.sent.append((plan, message))
        now = datetime.now(UTC)
        if message == "/clear":
            if self.clears:                  # Claude Code goes on in the same process under a new id
                with open(os.path.join(ka.SESSIONS_DIR, f"{PID}.json"), "w") as fh:
                    json.dump({"pid": PID, "sessionId": NEW}, fh)
                self.live, self.path = NEW, os.path.join(self.proj, f"{NEW}.jsonl")
                self.write([entry("user", now, isMeta=True, message={"role": "user", "content": "<local-command-caveat>"}),
                            entry("user", now, message={"role": "user", "content": CLEAR + "\n<command-message>clear"}),
                            entry("system", now, subtype="local_command", content="<local-command-stdout>")])
        elif message.startswith((SAVE, RESEND, REFRESH)):
            mode = {SAVE: self.saves, RESEND: self.resaves, REFRESH: self.refreshes}[
                next(p for p in (SAVE, RESEND, REFRESH) if message.startswith(p))]
            if mode == "ignore":
                return 0, "sent-keys afc-abcdef01", ""
            self.write([keepalive_msg(now, message)], "a")
            if mode == "write":
                self.handoff(self.save_summary, **{"next_steps": ["go on"], **self.save_extra})
            if mode in ("write", "silent"):
                self.write([assistant(now + timedelta(seconds=1), text="HANDOFF SAVED")], "a")
            if mode == "write" and self.after_save:
                self.arrive(*self.after_save.pop(0))
        else:
            self.write([keepalive_msg(now, message),
                        assistant(now + timedelta(seconds=1), ctx=46_000 if self.live == NEW else None)], "a")
        self.make_old()
        return 0, "sent-keys afc-abcdef01", ""

    def arrive(self, kind, polls):
        """Something reaches the session right after its hand-off (D-307): a background subagent's
        task notification starts a turn that runs for `polls` idle checks (0: a message queued and
        delivered into the turn that is ending, no turn of its own)."""
        t = datetime.now(UTC)                                 # after the hand-off's created_at
        if kind == "notification":
            e = entry("user", t, origin={"kind": "task-notification"},
                      message={"role": "user", "content": "<task-notification><task-id>a1</task-id></task-notification>"})
        elif kind == "notice-only":   # 12.11.: a hand-back turn, answered, then a transcript-only notice
            self.write([entry("user", t, isMeta=True, origin={"kind": "peer", "from": "a1"},
                              message={"role": "user", "content": "Another Claude session sent a message: report"}),
                        assistant(t, text="the worker's report again")], "a")
            e = entry("user", t, origin={"kind": "task-notification"}, queueTranscriptOnly=True, promptSource="system",
                      message={"role": "user", "content": "<task-notification><task-id>a1</task-id></task-notification>"})
        elif kind == "handback":
            e = entry("user", t, isMeta=True, origin={"kind": "peer", "from": "a1", "handback": True},
                      message={"role": "user", "content": "Another Claude session sent a message: report"})
        elif kind == "agents-notice":     # the notice of a worker's own background command, which waits for the worker
            e = entry("queue-operation", t, operation="enqueue", content="<task-notification><task-id>b5</task-id>")
        else:
            e = entry("queue-operation", t, operation="enqueue", content="<agent-message from=\"a1\">report</agent-message>")
        self.write([e], "a")
        self.turn = polls
        real = self.old["session_idle"]

        def idle(path, now=None):
            if self.turn > 0:
                self.turn -= 1
                self.turn_polls += 1
                if self.turn == 0:                            # the turn ends
                    if self.turn_handoff:                     # ... having brought the hand-off up to date
                        self.handoff(self.turn_handoff)
                    self.write([assistant(datetime.now(UTC), text="merged it")], "a")
                    self.make_old()
                return False
            return real(path, now)
        ka.session_idle = idle

    # ---- helpers
    def handoff(self, summary="state", at=None, **body):
        conn = store.connect()
        body.setdefault("working_notes", ["tests: .venv/bin/python -m unittest -q test_x"])   # a manager's needs one
        try:
            h = actions.perform(conn, "handoff.write", {"session_id": SID, "body": dict(summary=summary, **body)},
                                actor="cli", via="cli")
            if at is not None:                               # an older hand-off (written at `at`)
                with store.transaction(conn):
                    conn.execute("UPDATE handoffs SET created_at=? WHERE id=?",
                                 (at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"), h["id"]))
                h = store.get_handoff(conn, h["id"])
            return h
        finally:
            conn.close()

    def latest(self, unconsumed=True):
        conn = store.connect()
        try:
            return store.latest_handoff(conn, SID, unconsumed)
        finally:
            conn.close()

    def progress(self):
        return testenv.notes(self.tmp.name)

    def compact(self, args=None, now=None, sid=None):
        """One compaction pass of the watcher on the live id (sid: another) -> (decision, the
        recorded attempt or None)."""
        d = ka.compaction_pass(sid or self.live, now or datetime.now(UTC), args or Armed())
        recs = ka.load_state().get("compactions") or {}
        return d, (recs.get(d.key) if d is not None and d.key else None)

    def paused(self):
        return afclaude_config.automation_pause()


class Armed:
    arm, now, once = True, False, True


class DryRun:
    arm, now, once = False, False, True


# ---------------------------------------------------------------- no end-of-window save (D-233)

class NoWindowEndSave(Env):
    def test_the_watcher_and_the_fillup_send_no_save_prompt(self):
        """D-233: the hand-off is made right before the compaction only. The watcher has no
        end-of-window save pass, and a fill-up message carries no save prompt."""
        self.assertFalse(hasattr(ka, "handoff_save_pass"))
        seen = []
        old = ka.handle_fire
        ka.handle_fire = lambda sid, stall, reason, st, args: seen.append(stall)
        try:
            ka._fire_fillup(SID, RESET - timedelta(minutes=6),
                            {"key": fillup.key(RESET), "reset": RESET, "remaining": 5.0, "cost": 0.7}, Armed())
        finally:
            ka.handle_fire = old
        self.assertNotIn("insert", seen[0])
        self.assertNotIn("HANDOFF", json.dumps(seen[0], default=str))


# ---------------------------------------------------------------- the watcher's compaction (D-238)

class CompactWhenIdle(Env):
    def test_idle_above_the_threshold_saves_compacts_and_gives_the_handoff_back(self):
        old = self.handoff("Phase 1 state.", at=self.now - timedelta(days=3))
        self.save_summary = "Phase 2 merged."
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "idle"))
        self.assertEqual([p for p, _ in self.sent], ["send-keys"] * 3)
        save, compact, after = (m for _, m in self.sent)
        self.assertEqual([(k["driver"], k["prompt"]) for k in self.fire_kw],             # usage split S2
                         [("auto", "session_end_save"), ("auto", "clear"), ("auto", "compact_after")])
        self.assertTrue(save.startswith(SAVE))
        self.assertNotIn("\n", save)
        for part in ("you have been idle for 50 min", "CLEARS this session (/clear, D-328)", "ALL you will know", "right after your reply", "afclaude_handoff",
                     f'session "{SID}"', "tasks.py handoff write --session", "HANDOFF SAVED", "D-233", "D-328",
                     "MANDATORY: a `tests:` note", "drop_working_notes", "FULL text"):   # review of 02.11.
            self.assertIn(part, save)
        self.assertEqual(compact, "/clear")
        new = self.latest(unconsumed=False)
        self.assertTrue(after.startswith(AFTER + " (done at "), after[:80])
        self.assertIn("context 300k before it, a new one after it (this message starts it)) while it was idle "
                      "(D-144/D-238/D-328)", after)
        # D-328: the bookkeeping went to the new id
        conn = store.connect()
        try:
            self.assertEqual(store.get_driven_session(conn, NEW)["tmux"], "afc-test")
            self.assertIsNotNone(store.get_driven_session(conn, SID)["ended_at"])
            self.assertEqual([t["session"] for t in store.task_managers(conn) if t["session"] in (SID, NEW)], [NEW])
        finally:
            conn.close()
        self.assertEqual(ka.load_state()["cleared"][SID]["to"], NEW)
        self.assertEqual((rec["new_session"], rec["pre_tokens"], rec["post_tokens"]), (NEW, 300_000, 46_000))
        for part in (f"Hand-off #{new['id']}", "Summary: Phase 2 merged.", "Next steps: (1) go on",
                     "don't start any work", 'Reply "READY"', "SessionStart hook"):
            self.assertIn(part, after)
        self.assertNotIn("Phase 1 state.", after)
        self.assertNotIn("A new run starts", after)
        self.assertEqual(rec["status"], "compacted")
        self.assertEqual((rec["trigger"], rec["context"], rec["handoff_id"], rec["handoff_consumed"], rec["replied"]),
                         ("idle", 300_400, new["id"], True, True))
        self.assertEqual((rec["threshold"], rec["break_even"]), (150_000, ct.break_even(ct.builtin())))
        self.assertEqual(rec["steps"]["save"]["status"], "saved")
        self.assertIsNone(self.latest())                                       # consumed, the older one too
        self.assertEqual(new["consumed_by_start"], d.key)
        self.assertGreater(new["id"], old["id"])
        self.assertIn(f"cleared {SID[:8]} after a hand-off (idle, D-328): context 300k >= threshold 150k, 300k -> 46k; goes on as {NEW[:8]}", self.progress())
        self.assertFalse(self.paused()["paused"])
        # the next pass: the context is small now (the compaction marker), nothing more
        self.sent.clear()
        d2, _ = self.compact()
        self.assertFalse(d2.due)
        self.assertIn("below the threshold", d2.reason)
        self.assertEqual(self.sent, [])

    def test_below_the_threshold_no_compaction(self):
        """D-307: a context under the threshold (150k by default) is left alone."""
        self.idle_transcript(ctx=149_000)
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertIn("below the threshold 150k", d.reason)
        self.assertEqual((self.sent, rec), ([], None))

    def test_a_model_new_to_this_claude_code_is_cleared_below_200k_and_the_log_says_why(self):
        """Claude Code may compact it by itself at about 167k: a higher point would never be reached."""
        testenv.set_setting("compaction_threshold_tokens", 190_000)
        testenv.seen_sizes()
        self.idle_transcript(ctx=160_000)
        lines = []
        with mock.patch.object(ka, "_compact_log", lines.append), mock.patch.object(ka, "log", lines.append):
            d, rec = self.compact()
        self.assertEqual((d.due, rec["status"], rec["threshold"]), (True, "compacted", 150_000))
        self.assertIn("was not seen above 200k yet", rec["capped"])
        self.assertIn("threshold 150k (instead of 190k: claude-opus-5-5 under Claude Code", "\n".join(lines))

    def test_a_session_never_below_its_point_since_the_clear_is_not_cleared_again(self):
        """D-418's loop guard holds the idle trigger too: the clear would leave it above the point again."""
        last = self.now - timedelta(minutes=55)
        clear = {"type": "user", "timestamp": (last - timedelta(minutes=9)).isoformat(),
                 "message": {"role": "user", "content": ct.CLEAR_MARK}}
        self.write([clear, assistant(last - timedelta(minutes=5), ctx=155_000, write=5000),
                    assistant(last, ctx=170_000, write=5000)])
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.due, d.missed, self.sent, rec), (False, False, [], None))
        self.assertIn("has not been below the threshold since", d.reason)

    def test_not_before_50_min_idle(self):
        self.idle_transcript(idle=timedelta(minutes=30))
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertIn("idle 30 min: compacts at", d.reason)
        self.assertEqual((self.sent, rec), ([], None))

    def test_the_cache_already_expired_is_recorded_missed(self):
        """Above the threshold, but the cache expired (the owner typed until then, the watcher was
        down): no compaction (it would re-read the whole context first), recorded "missed" once."""
        self.idle_transcript(idle=timedelta(minutes=58))
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertTrue(d.missed)
        self.assertEqual(rec["status"], "missed")
        self.assertEqual(self.sent, [])

    def test_a_running_turn_or_subagent_holds_it(self):
        last = self.now - timedelta(minutes=55)
        self.write([owner(last - timedelta(minutes=1)),
                    assistant(last, stop="tool_use", ctx=300_000,
                              content=[{"type": "tool_use", "id": "t1", "name": "Agent", "input": {}}])])
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason), (False, "a turn is running"))
        self.idle_transcript()
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(sub)
        open(os.path.join(sub, "agent-1.jsonl"), "w").close()
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason), (False, "a subagent is working"))
        self.assertEqual((self.sent, rec), ([], None))

    def test_the_owner_typing_holds_it(self):
        self.typing = "a draft in afc-abcdef01's input box (5 characters)"
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertEqual(d.reason, self.typing)
        self.assertEqual((self.sent, rec), ([], None))
        self.typing = None                                                     # gone: the next pass compacts
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")

    def test_the_owner_holding_it_or_no_live_tmux_session(self):
        """The owner holding the session elsewhere (preflight), or no live tmux session to type
        /compact into: no compaction, no record, no pause."""
        for problem, why in ((f"{ka.RC_HELD} thread (pid [7]); ...", "the owner holds the session"),
                             (None, "not live in its tmux session (plan resume)")):
            ka.preflight = (lambda sid, p=problem: (False, [p], None)) if problem else \
                (lambda sid: (True, [], "resume"))
            d, rec = self.compact()
            self.assertIn(why, d.reason)
            self.assertIsNone(rec)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.paused()["paused"])
        # any other preflight problem is an error: it raises (run() reports it: fail_stop)
        ka.preflight = lambda sid: (False, ["host process info unavailable (OSError: x)"], None)
        with self.assertRaisesRegex(RuntimeError, "preflight failed: host process info unavailable"):
            self.compact()

    def test_a_start_soon_holds_it(self):
        self.soon = "the session-window start x is due within 40 min"
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason, rec), (False, self.soon, None))

    def test_a_limit_notice_holds_it(self):
        self.write([assistant(self.now - timedelta(minutes=54), ctx=300_000),
                    entry("assistant", self.now - timedelta(minutes=53),
                          message={"role": "assistant", "model": "<synthetic>",
                                   "content": [{"type": "text", "text": "You've hit your session limit · resets 5pm (UTC)"}]})])
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason), (False, "the session stopped at a usage limit"))

    def test_a_limit_notice_followed_by_a_transcript_only_notice_holds_it(self):
        """A notice written transcript-only (queueTranscriptOnly) after the limit notice starts no
        turn: still held at the limit; a real message after it lifts that hold."""
        lim = entry("assistant", self.now - timedelta(minutes=53),
                    message={"role": "assistant", "model": "<synthetic>",
                             "content": [{"type": "text", "text": "You've hit your session limit · resets 5pm (UTC)"}]})
        note = entry("user", self.now - timedelta(minutes=52), queueTranscriptOnly=True,
                     message={"role": "user", "content": "<task-notification>done</task-notification>"})
        self.write([assistant(self.now - timedelta(minutes=54), ctx=300_000), lim, note])
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason), (False, "the session stopped at a usage limit"))
        self.write([assistant(self.now - timedelta(minutes=54), ctx=300_000), lim, note,
                    owner(self.now - timedelta(minutes=51)), assistant(self.now - timedelta(minutes=50), ctx=300_000)])
        self.make_old()
        d, rec = self.compact()
        self.assertNotEqual(d.reason, "the session stopped at a usage limit")

    def test_the_session_limit_nearly_used_up_holds_it(self):
        self.usage["session"]["percent"] = 98.0
        d, _ = self.compact()
        self.assertIn("the session limit is at 98%", d.reason)
        self.assertEqual(self.sent, [])

    def test_dry_run_records_without_sending(self):
        d, rec = self.compact(args=DryRun())
        self.assertTrue(d.due)
        self.assertEqual((rec["status"], self.sent), ("dry-run", []))
        d, _ = self.compact(args=DryRun())                                     # once per activity
        self.assertEqual(self.sent, [])

    def test_off_or_paused_does_nothing(self):
        testenv.set_setting("compaction_enabled", False)
        self.assertIsNone(self.compact()[0])
        testenv.clear_settings()
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": "owner looks"}, actor="cli", via="cli")
        finally:
            conn.close()
        self.assertIsNone(self.compact()[0])
        self.assertEqual(self.sent, [])

    def test_a_start_holding_the_lock_defers_it(self):
        lock = ka.session_lock(SID)
        try:
            d, rec = self.compact()
        finally:
            ka.release_lock(lock)
        self.assertEqual((self.sent, rec), ([], None))
        d, rec = self.compact()                                                # the lock is free: now
        self.assertEqual(rec["status"], "compacted")

    def test_without_a_fixed_size_the_sessions_own_point_decides(self):
        """D-608/D-701: what the session started with plus the calculated room; the record names both."""
        testenv.clear_settings()
        point = ct.clearing_point(ct.load(), 75_000, 52_000)
        for ctx, due in ((point - 5_000, False), (point + 5_000, True)):
            self.write([owner(self.now - timedelta(hours=3)),
                        assistant(self.now - timedelta(hours=3), ctx=75_000, write=52_000),
                        owner(self.now - timedelta(minutes=56)),
                        assistant(self.now - timedelta(minutes=55), ctx=ctx, write=3_000)])
            self.make_old()
            d, rec = self.compact()
            self.assertEqual(d.due, due, d.reason)
            if not due:
                self.assertIn(f"below the threshold {point / 1000:.0f}k", d.reason)
        self.assertEqual((rec["threshold"], rec["start"]), (point, 75_000))

    def test_the_threshold_setting_decides_not_the_break_even(self):
        """D-307: the setting compaction_threshold_tokens is the trigger; a stored cost model whose
        break-even (cheaper cache writes: ~550k) lies above the context no longer holds it."""
        testenv.set_setting("compaction_threshold_tokens", 400_000)
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertIn("below the threshold 400k", d.reason)
        testenv.set_setting("compaction_threshold_tokens", 150_000)
        m = ct.builtin()
        m["weights"]["cache_write"] = 5.0
        ct.store_model(m)
        try:
            m["weights"]["cache_write"] = 2.0
            ct.store_model(m)
            self.assertGreater(ct.break_even(m), 300_400)
            d, rec = self.compact()
            self.assertEqual((d.due, rec["status"], rec["break_even"]), (True, "compacted", ct.break_even(m)))
        finally:
            conn = store.connect()
            try:
                with store.transaction(conn):
                    conn.execute("UPDATE cost_model SET payload=? WHERE doc_key='model'", (json.dumps(ct.BUILTIN),))
            finally:
                conn.close()


class CompactAtRunEnd(Env):
    """D-238 (a): right when a run ended (D-224), not 50 min later; not if the owner chatted after it."""
    def run_state(self, stop=True):
        fire = self.now - timedelta(hours=2)
        st = {"handled": {"window-start-x": {"at": fire.isoformat(), "result": "continued-in-place",
                                             "session": SID}}, "fires": {}}
        if stop:
            st["run_stops"] = {(self.now - timedelta(minutes=5)).isoformat(): SID}
        ka.save_state(st)
        self.write([keepalive_msg(fire), assistant(self.now - timedelta(minutes=6), ctx=400_000, write=4000)])
        self.make_old()

    def test_the_run_end_compacts_at_once(self):
        self.run_state()
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "run-end"))
        self.assertTrue(self.sent[0][1].startswith(SAVE))
        self.assertIn("the run is over", self.sent[0][1])
        self.assertTrue(self.sent[2][1].startswith(AFTER + " (done at "))
        self.assertEqual(self.fire_kw[2]["prompt"], "compact_after")                      # usage split S2
        self.assertEqual(rec["status"], "compacted")
        # one /clear went out; the message after it names its time and the context before it
        self.assertEqual([m for _, m in self.sent if m == "/clear"], [self.sent[1][1]])
        self.assertEqual((rec["steps"]["pre_tokens"], rec["pre_tokens"], rec["post_tokens"]), (400_000, 400_000, 46_000))
        done = ka._hm(ka._entry_ts(rec["steps"], "done_at"))                  # the compact_boundary's time
        self.assertIn(f"cleared after a hand-off (done at {done}, context 400k before it, a new one after it (this "
                      "message starts it)) right after the run ended (D-144/D-238/D-328)", self.sent[2][1])
        # the compaction's own writes never revive the run (run_active)
        self.assertIsNone(ka.run_active(SID, datetime.now(UTC)))

    def test_a_hand_off_too_long_for_the_line_is_not_in_it_only_the_order_to_read_it(self):
        # the message after the /clear is typed in one tmux line (TMUX_LINE_MAX): measured before the /clear
        self.run_state()
        self.save_summary = "word " * 380
        self.save_extra = {"next_steps": [f"step {i} " + "word " * 94 for i in range(14)],
                           "lessons": [f"lesson {i} " + "word " * 94 for i in range(4)], "notes": "word " * 190}
        with mock.patch.object(ka, "TMUX_LINE_MAX", 6000):
            d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")
        msg = self.sent[2][1]
        self.assertLessEqual(len(msg.encode()), 6000)
        self.assertIn("is too long for this line, so NOTHING of it is here: run `python3 ", msg)
        self.assertIn(f"handoff show --session {SID}` now", msg)
        self.assertNotIn("word word", msg)                       # no shortened copy: the session reads it once
        self.assertNotIn("[cut]", msg)

    def test_a_hand_off_that_fits_goes_in_whole(self):
        self.run_state()
        self.save_summary = "word " * 380
        d, rec = self.compact()
        self.assertIn(("word " * 380).strip(), self.sent[2][1])
        self.assertNotIn("handoff show", self.sent[2][1])

    def test_no_room_for_the_hand_off_stops_before_anything_is_typed(self):
        self.run_state()
        with mock.patch.object(ka, "TMUX_LINE_MAX", 2000):
            d, rec = self.compact()
        self.assertEqual(self.sent, [])                          # no save prompt, no /clear
        self.assertEqual(rec["status"], "failed")
        self.assertTrue(self.alerts)
        self.assertEqual(self.latest(), None)

    def test_a_message_that_cannot_take_even_the_order_stops_before_the_clear(self):
        self.run_state()
        with mock.patch.object(store, "render_handoff", return_value="h" * 20000), \
                mock.patch.object(store, "handoff_order", return_value="o" * 20000):
            d, rec = self.compact()
        self.assertNotIn("/clear", [m for _, m in self.sent])   # the save prompt went out, the session is not cleared
        self.assertEqual(rec["status"], "failed")
        self.assertTrue(self.alerts)

    def test_a_run_still_going_holds_it(self):
        """A run-end or idle compaction waits for the run's end; a mid-run one (D-307) waits for an idle
        point (CompactMidRun)."""
        self.run_state(stop=False)                                             # written 10 min ago: active
        self.write([assistant(self.now - timedelta(minutes=5), stop="tool_use", ctx=401_000,
                              content=[{"type": "tool_use", "id": "t1", "name": "Agent", "input": {}}])], "a")
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.due, d.reason), (False, "a keep-alive run is using the session (no mid-run compaction: "
                                                    "a turn is running)"))
        self.assertEqual(self.sent, [])

    def test_the_owner_chatting_after_the_run_gets_the_idle_trigger(self):
        self.run_state()
        self.write([owner(self.now - timedelta(minutes=4)), assistant(self.now - timedelta(minutes=3), ctx=410_000)], "a")
        self.make_old()
        d, rec = self.compact()
        self.assertFalse(d.due)
        self.assertIn("idle 3 min", d.reason)
        self.assertEqual(self.sent, [])


class CompactMidRun(Env):
    """D-307: during a run, once the context passed the threshold, the watcher compacts at the next
    idle point; the run goes on after it (compact_after_run.md, not READY), the compaction is no run
    end, and the loop and owner guards (compact_timing.mid_run_hold) hold the next one."""
    BUDGET = "budget for this run: +4.0% weekly"

    def setUp(self):
        super().setUp()
        ka.budget_eval = lambda usage, now, display=False: {"mode": "pacing", "go": True, "reason": "GO",
                                                            "headroom": 4.0, "text": self.BUDGET}
        self.fire = self.now - timedelta(hours=1)
        self.run_end = self.now + timedelta(hours=3)

    def run_state(self, ctx=200_000, prompt="continue", extra=()):
        """A run fired an hour ago and still going (the transcript written 10 min ago); its last
        turn ended 6 min ago with a context of ctx."""
        ka.save_state({"handled": {"window-start-x": {
            "at": self.fire.isoformat(), "result": "continued-in-place", "session": SID, "prompt": prompt,
            "reason": "window start, GO", "run_end": self.run_end.isoformat()}}, "fires": {}})
        self.write([keepalive_msg(self.fire)] + list(extra)
                   + [assistant(self.now - timedelta(minutes=6), ctx=ctx, write=4000)])
        self.make_old()

    def test_the_run_goes_on_after_a_mid_run_compaction(self):
        self.run_state()
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "mid-run"))
        save, compact, after = (m for _, m in self.sent)
        self.assertTrue(save.startswith(SAVE))
        self.assertIn("your context passed the threshold during the run (D-307); the run goes on", save)
        self.assertTrue(compact == "/clear")
        self.assertTrue(after.startswith(AFTER + " (done at "), after[:90])
        self.assertIn("during the run, when its context passed the threshold", after)
        new = self.latest(unconsumed=False)
        for part in (f"Hand-off #{new['id']}", "The run goes on (D-307/D-328)", "cleared this session after a hand-off", "passed 150k tokens",
                     f"The run started at {ka._day_hm(self.fire, datetime.now(UTC))} (window start, GO)", self.BUDGET,
                     f"which ends at {ka._hm(self.run_end)}", "hand-off's next steps", "--run-stopped"):
            self.assertIn(part, after)
        self.assertNotIn("READY", after)
        self.assertNotIn("fill-up", after)
        self.assertEqual((rec["status"], rec["trigger"], rec["threshold"]), ("compacted", "mid-run", 150_000))
        self.assertIn(f"cleared {SID[:8]} after a hand-off (mid-run, D-328): context 200k", self.progress())
        self.assertIn("the run goes on", self.progress())
        # D-328: the run goes on under the new id (its fire was SID's)
        self.assertEqual(ka.run_active(NEW, datetime.now(UTC)), ka.run_active(SID, datetime.now(UTC)) or self.fire)
        self.assertEqual(ka.latest_run_fire(NEW, ka.load_state(), datetime.now(UTC)), self.fire)
        self.assertFalse(self.paused()["paused"])
        # no run end: the run is still going (its fire), so a run-end compaction doesn't follow
        self.assertEqual(ka.run_active(SID, datetime.now(UTC)), self.fire)
        # the loop guard: the context grows past the threshold again within the hour: held
        self.sent.clear()
        self.write([keepalive_msg(datetime.now(UTC)),
                    assistant(datetime.now(UTC) + timedelta(seconds=2), ctx=180_000)], "a")
        self.make_old()
        d2, rec2 = self.compact()
        self.assertFalse(d2.due)
        self.assertIn("no mid-run compaction: cleared at", d2.reason)
        self.assertEqual((self.sent, rec2), ([], None))

    def notice(self, at):
        """A background command's notice, which starts a turn at `at`."""
        self.write([entry("user", at, origin={"kind": "task-notification"},
                          message={"role": "user", "content": "<task-notification><task-id>b1</task-id></task-notification>"})], "a")

    def busy_after_the_check(self, checks=1):
        """1.1.2027 04:32: the check found the session idle, then a background notice started a turn that outlasted
        COMPACT_IDLE_WAIT. -> compact()'s result."""
        real, calls = ka.session_idle, []

        def idle(path, now=None):
            calls.append(1)
            if len(calls) == checks + 1:
                self.notice(datetime.now(UTC))       # from here on the real check sees the running turn
            return real(path, now)
        ka.session_idle, ka.COMPACT_IDLE_WAIT = idle, timedelta(0)
        try:
            return self.compact()
        finally:
            ka.session_idle = real

    def test_a_turn_that_starts_before_the_save_prompt_is_a_hold(self):
        self.run_state()
        d, rec = self.busy_after_the_check()
        self.assertEqual((d.due, d.trigger, rec), (True, "mid-run", None))
        self.assertEqual((self.sent, self.alerts), ([], []))
        self.assertFalse(self.paused()["paused"])
        st = ka.load_state()
        self.assertEqual(st.get("compactions") or {}, {})                     # no attempt of this activity ...
        self.assertIsNone(inbox_worker.compaction_flow(SID, st, datetime.now(UTC)))    # ... the inbox waits for none
        # the turn is still running: the check holds
        d, rec = self.compact()
        self.assertEqual((d.due, rec, self.sent), (False, None, []))
        self.assertIn("a turn is running", d.reason)
        # it ends: the next check compacts
        self.write([assistant(datetime.now(UTC), ctx=210_000)], "a")
        self.make_old()
        d, rec = self.compact()
        self.assertEqual((d.trigger, rec["status"]), ("mid-run", "compacted"))

    def test_the_same_activity_is_tried_again_after_a_hold(self):
        """The turn ended without a request of its own (broken off): the same last request, so the same key."""
        self.run_state()
        d, _ = self.busy_after_the_check()
        self.run_state()                                                      # the transcript as before the notice
        d2, rec = self.compact()
        self.assertEqual((d2.key, rec["status"]), (d.key, "compacted"))

    def test_a_cache_that_expires_while_the_session_is_busy_is_missed(self):
        self.run_state()
        self.busy_after_the_check()
        ka.run_active = lambda *a, **k: self.fire                             # the turn hangs in one tool call
        self.addCleanup(setattr, ka, "run_active", RUN_ACTIVE)
        d, rec = self.compact(now=self.now + timedelta(minutes=56))
        self.assertEqual((d.due, d.missed, rec["status"]), (False, True, "missed"))
        self.assertEqual(self.sent, [])
        self.assertFalse(self.paused()["paused"])

    def test_a_session_above_its_point_that_is_never_idle_is_noted_once(self):
        def held():
            conn = store.connect()
            try:
                return [r["reason"] for r in store.run_log(conn, "compaction", 100) if r["decision"] == "HELD"]
            finally:
                conn.close()
        before = len(held())                                                  # the suite's tests share the DB
        for minutes, n in ((50, 0), (70, 1), (70, 1)):
            self.run_state(extra=[assistant(self.now - timedelta(minutes=80), ctx=140_000, write=4000),
                                  assistant(self.now - timedelta(minutes=minutes), ctx=160_000, write=4000)])
            self.notice(self.now)
            d, rec = self.compact()
            self.assertEqual((d.due, rec), (False, None))
            self.assertEqual(len(held()) - before, n)
        self.assertIn("never idle for the hand-off + /clear (a turn is running)", self.progress())
        self.assertEqual(self.progress().count("passed 150k"), 1)
        self.assertEqual(self.alerts, [])
        self.assertFalse(self.paused()["paused"])

    def test_a_fill_up_run_keeps_its_rule(self):
        self.run_state(prompt="fillup")
        self.compact()
        self.assertIn("It is a fill-up run (D-212): keep working until the session reset", self.sent[-1][1])

    def test_the_owner_chatting_holds_it(self):
        """D-262/D-307: the owner's message within 10 min (typed, or from the dashboard) holds it."""
        for text in ("owner: how far is it?", "[AFClaude inbox #3] The owner wrote this on the dashboard"):
            ct._CACHE.clear()
            self.run_state(extra=[owner(self.now - timedelta(minutes=7), text)])
            d, rec = self.compact()
            self.assertFalse(d.due)
            self.assertIn("no mid-run compaction: the owner wrote 7 min ago", d.reason)
            self.assertEqual((self.sent, rec), ([], None))

    def test_below_the_threshold_the_run_holds_it(self):
        self.run_state(ctx=140_000)
        d, rec = self.compact()
        self.assertIn("below the threshold 150k", d.reason)
        self.assertEqual(self.sent, [])

    def test_a_failed_budget_evaluation_types_nothing(self):
        """D-235: the run's part of the message is built first; its failure is an error and nothing
        has been typed into the session."""
        ka.budget_eval = lambda usage, now, display=False: ka.failed_eval("ValueError: x")
        self.run_state()
        d, rec = self.compact()
        self.assertTrue(d.due)
        self.assertEqual(self.sent, [])
        self.assertEqual(rec["status"], "failed")
        self.assertIn("the run's budget could not be evaluated", rec["error"])
        self.assertTrue(self.paused()["paused"])

    def test_the_fire_record_keeps_the_run_end_and_its_prompt(self):
        """_fire_start stores what a mid-run compaction's message needs: the run's window end and its kind."""
        old = ka.verify_reply
        ka.verify_reply = lambda path, since: {"message": {"model": "m"}}
        try:
            st = {"handled": {}, "fires": {}}
            ka._fire_start(SID, {"uuid": "k", "timestamp": self.now, "prompt": "last_mile", "run_end": self.run_end,
                                 "budget": "b"}, "r", st, Armed(), "k", "night", "send-keys")
        finally:
            ka.verify_reply = old
        self.assertEqual((st["handled"]["k"]["prompt"], st["handled"]["k"]["run_end"]),
                         ("last_mile", self.run_end.isoformat()))


class RunStartedInChat(Env):
    """D-417: a run the owner ordered in chat (22.12.: four compactions by Claude Code itself, because the
    hand-off + /clear was held with "a subagent is working"). The watch pass writes its record
    (note_chat_run, chat_run.py); from then on it is a run: cleared mid-run at the threshold, with every
    guard of a fired one, and a text that says it has no budget."""
    def setUp(self):
        super().setUp()
        self.usage["session"]["resets_at"] = self.reset = (self.now + timedelta(hours=2)).replace(microsecond=0)

        def no_budget(usage, now, display=False):
            if display:                                      # the text after a mid-run /clear (mid_run_text)
                raise AssertionError("a run started in chat has no budget to tell")
            return {"headroom": None}                        # the fill-up pass asks what is left (step 3)
        ka.budget_eval = no_budget
        self.asked = self.ago(100)
        self.chat()

    def ago(self, minutes):
        return self.now - timedelta(minutes=minutes)

    def launch(self, minutes, tid):
        return entry("user", self.ago(minutes), toolUseResult={"status": "async_launched", "agentId": tid},
                     message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u" + tid,
                                                           "content": "started"}]})

    def report(self, minutes, tid):
        return entry("user", self.ago(minutes), origin={"kind": "task-notification"}, message={
            "role": "user", "content": f"<task-notification>\n<task-id>{tid}</task-id></task-notification>"})

    def auto(self, minutes, tokens=168_000):
        return entry("system", self.ago(minutes), subtype="compact_boundary",
                     compactMetadata={"trigger": "auto", "preTokens": tokens})

    def chat(self, ctx=155_000, extra=(), text="owner: build the next step"):
        """The owner ordered work 100 min ago; one worker after another reports and the next is started;
        the last turn ended 2 min ago with a context of ctx, its worker is writing now."""
        self.write(sorted([owner(self.asked, text), assistant(self.ago(99), ctx=60_000), self.launch(98, "a1"),
                           self.report(60, "a1"), assistant(self.ago(59), ctx=110_000), self.launch(58, "a2"),
                           self.report(4, "a2"), self.launch(3, "a3"),
                           assistant(self.ago(2), ctx=ctx, write=4000)] + list(extra), key=lambda e: e["timestamp"]))
        self.make_old()
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(sub, exist_ok=True)
        open(os.path.join(sub, "agent-a3.jsonl"), "w").close()

    def watch(self, now=None):
        """The watch pass -> the records of runs started in chat, by key."""
        ka.watch_pass(self.live, now or datetime.now(UTC), ka.load_state())
        return {k: v for k, v in ka.load_state().get("handled", {}).items() if v.get("kind") == "chat"}

    def test_the_run_of_22_12_is_cleared_mid_run(self):
        d, rec = self.compact()                                          # before: an idle chat with a subagent
        self.assertFalse(d.due)
        self.assertIn("a subagent is working", d.reason)
        self.assertIsNone(ka.run_active(SID, datetime.now(UTC)))
        (key, r), = self.watch().items()
        self.assertEqual(key, f"chat-run-{self.asked.isoformat()}-{SID[:8]}")
        self.assertEqual((r["at"], r["result"], r["prompt"], r["session"], r["run_end"], r["reason"]),
                         (self.asked.isoformat(), "continued-in-place", "chat", SID, self.reset.isoformat(),
                          "started in chat by the owner"))
        self.assertEqual(ka.run_active(SID, datetime.now(UTC)), self.asked)
        self.assertIn(f"{SID[:8]} is in a run since", self.progress())
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        after = self.sent[-1][1]
        self.assertEqual(self.fire_kw[-1]["prompt"], "compact_after_chat_run")
        for part in ("What is open of this run goes on (D-307/D-328, D-417)", "Go on only with work the owner ordered",
                     "If nothing is open, or everything waits for the owner's answer, start nothing", "passed 150k tokens",
                     "not started by the keep-alive (started in chat by the owner)",
                     f"it counts since {ka._day_hm(self.asked, datetime.now(UTC))} and has no budget of its own",
                     f"which ends at {ka._hm(self.reset)}", "workers and timers it lists", "--run-stopped"):
            self.assertIn(part, after)
        self.assertNotIn("budget for this run", after)
        self.assertNotIn("READY", after)
        # the run goes on under the new id, and the same record is its run
        self.assertEqual(ka.run_active(NEW, datetime.now(UTC)), self.asked)
        self.assertEqual(list(self.watch()), [key])
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.alerts, [])

    def test_no_fire_is_counted_and_nothing_is_typed(self):
        ka.save_state({"handled": {}, "fires": {"2026-12-22": 1}})
        self.assertEqual(len(self.watch()), 1)
        self.assertEqual((ka.load_state()["fires"], self.sent), ({"2026-12-22": 1}, []))

    def test_its_pace_waits_for_the_next_prompt(self):
        """Step 3: told once by the prompt hook (test_delivery.RunPace); nothing about it once the run has stopped."""
        ka.save_state({"handled": {}, "fires": {}, "pace_notes": {"old": {"text": "x", "until": self.ago(1).isoformat()}}})
        self.watch()
        (sid, note), = ka.load_state()["pace_notes"].items()                 # the expired one is dropped
        self.assertEqual((sid, note["until"]), (SID, self.reset.isoformat()))
        for part in (f"this chat counts as a run since {ka._day_hm(self.asked, self.now)} (started in chat by the owner; D-417)",
                     f"which ends at {ka._hm(self.reset)}", "no budget of its own", "--run-stopped"):
            self.assertIn(part, note["text"])
        ka.mark_run_stopped(SID, datetime.now(UTC))
        self.assertEqual(ka.load_state()["pace_notes"], {})

    def test_a_pace_not_told_before_the_windows_end_becomes_the_next_windows(self):
        """A worker works on over the session reset and reports after it: the next prompt still tells a pace."""
        self.watch()
        before = ka.load_state()["pace_notes"][SID]
        later = self.reset + timedelta(minutes=1)
        self.watch(later)                                                    # the cache is still the old window's
        self.assertEqual(ka.load_state()["pace_notes"][SID], before)
        self.usage["session"]["resets_at"] = end = self.reset + timedelta(hours=5)
        self.watch(later)
        note = ka.load_state()["pace_notes"][SID]
        self.assertEqual(note["until"], end.isoformat())
        for part in (f"since {ka._day_hm(self.asked, later)} (started in chat by the owner; D-417)", f"which ends at {ka._hm(end)}"):
            self.assertIn(part, note["text"])
        st = ka.load_state()                                                 # told: nothing comes back
        st["pace_notes"].pop(SID)
        ka.save_state(st)
        self.watch(later)
        self.assertEqual(ka.load_state()["pace_notes"], {})

    def test_an_old_pace_is_not_renewed_for_a_start(self):
        self.watch()
        st, later = ka.load_state(), self.reset + timedelta(minutes=1)
        st["handled"]["window-start-x"] = {"at": self.reset.isoformat(), "result": "continued-in-place", "session": SID,
                                           "reason": "GO"}
        ka.save_state(st)
        self.usage["session"]["resets_at"] = self.reset + timedelta(hours=5)
        self.watch(later)
        self.assertEqual(ka.load_state()["pace_notes"][SID]["until"], self.reset.isoformat())

    def test_no_run_is_noted_without_its_pace(self):
        """The text can't be built: an error (watch_tick: fail_stop), nothing is half written."""
        with mock.patch.object(ka, "run_pace_text", side_effect=ValueError("no pace")), self.assertRaises(ValueError):
            RunStartedInChat.watch(self)
        self.assertEqual(ka.load_state()["handled"], {})

    def test_a_second_look_or_a_restart_writes_nothing_new(self):
        first = self.watch()
        self.assertEqual(self.watch(datetime.now(UTC) + timedelta(minutes=1)), first)
        self.assertEqual(self.progress().count("is in a run since"), 1)

    def test_a_chat_without_a_run_is_left_alone(self):
        for case in ([owner(self.ago(9)), self.launch(8, "a1"), self.report(3, "a1"), assistant(self.ago(2), ctx=160_000)],
                     [owner(self.ago(9)), assistant(self.ago(2), ctx=160_000)]):
            self.write(case)
            self.assertEqual(self.watch(), {})

    def test_the_guards_of_a_fired_run_hold_it_too(self):
        self.watch()
        for extra, why in (([owner(self.ago(3.5), "owner: how far is it?")], "the owner wrote"),
                           ([owner(self.ago(3.5), "[AFClaude inbox #3] The owner wrote this")], "the owner wrote")):
            self.chat(extra=extra)
            d, rec = self.compact()
            self.assertIn(why, d.reason)
        self.chat(ctx=140_000)
        self.assertIn("below the threshold 150k", self.compact()[0].reason)
        self.chat()
        for name, value in (("typing", "the owner is typing"), ("soon", "a start is due")):
            setattr(self, name, value)
            self.assertIn(value, self.compact()[0].reason)
            setattr(self, name, None)
        self.assertEqual(self.sent, [])

    def test_only_our_own_clear_starts_the_gap(self):
        """D-418: a compaction by Claude Code 12 min ago doesn't hold ours; a /clear 12 min ago does. Either
        way the context must have been below the threshold since."""
        below = assistant(self.ago(11), ctx=40_000)
        clear = entry("user", self.ago(12), message={"role": "user", "content": CLEAR})
        self.watch()
        self.chat(extra=[clear, below])
        self.assertIn("no mid-run compaction: cleared at", self.compact()[0].reason)
        self.chat(extra=[self.auto(12)])
        self.assertIn("has not been below the threshold since the compaction", self.compact()[0].reason)
        self.chat(extra=[dict(clear, timestamp=self.auto(21)["timestamp"]), dict(below, timestamp=self.auto(20)["timestamp"])])
        self.assertIsNone(ct.mid_run_hold(ct.scan(self.path), self.now, 150_000))
        self.chat(extra=[self.auto(12), below])
        d, rec = self.compact()
        self.assertEqual((d.due, rec["status"]), (True, "compacted"), d.reason)

    def test_a_compaction_by_claude_code_gets_one_progress_line(self):
        self.compact()                                                   # held: "a subagent is working"
        self.chat(ctx=90_000, extra=[self.auto(12), assistant(self.ago(11), ctx=40_000)])
        for _ in range(3):
            self.compact()
        line = f"Claude Code compacted the session itself at {ka.berlin(self.ago(12))} (168k tokens)"
        self.assertEqual(self.progress().count(line), 1)
        self.assertIn(f"last check: compaction of {SID[:8]}: context 155k, threshold 150k: a subagent is working",
                      self.progress())
        conn = store.connect()
        try:
            rows = [r for r in store.run_log(conn, "compaction", 100) if r["decision"] == "AUTO"]
        finally:
            conn.close()
        self.assertEqual(len([r for r in rows if self.ago(12).isoformat() in r["reason"]]), 1)
        self.assertEqual((self.alerts, self.paused()["paused"]), ([], False))

    def test_late_reports_after_the_clean_stop_start_nothing(self):
        """Brief (b): the run ended with --run-stopped; a late report's turn launches one more worker."""
        self.watch()
        ka.mark_run_stopped(SID, self.ago(5))
        self.assertIsNone(ka.run_active(SID, datetime.now(UTC)))
        self.assertEqual(len(self.watch()), 1)                           # the stopped run's own record only
        self.assertIsNone(ka.run_active(SID, datetime.now(UTC)))

    def test_nothing_is_written_while_or_after_the_hand_off_runs(self):
        """Brief (b): the save prompt's turn, the /clear and the READY turn of a run-end clear."""
        for status, extra in (("running", {}), ("compacted", {"done_at": self.ago(3.5).isoformat()})):
            ka.save_state({"handled": {}, "fires": {}, "compactions": {"k": dict(
                {"at": self.ago(5).isoformat(), "status": status, "trigger": "run-end", "session": SID,
                 "steps": {"save": {"sent_at": self.ago(5).isoformat()}}}, **extra)}})
            self.assertEqual(self.watch(), {})
        # a mid-run flow past the run's cap: not while it runs
        ka.save_state({"handled": {}, "fires": {}, "compactions": {"k": {
            "at": self.ago(5).isoformat(), "status": "running", "trigger": "mid-run", "session": SID}}})
        self.assertEqual(self.watch(), {})

    def test_after_a_limit_or_the_cap_the_work_that_goes_on_is_a_new_run(self):
        fired = {"window-start-x": {"at": self.ago(200).isoformat(), "result": "continued-in-place", "session": SID,
                                    "prompt": "continue", "reason": "GO"}}
        for state in ({"handled": fired, "limit_hits": {"u": self.ago(70).isoformat()}},
                      {"handled": {"window-start-x": dict(fired["window-start-x"], at=self.ago(370).isoformat())}}):
            testenv.clear_settings()
            ka.save_state(dict(state, fires={}))
            self.assertEqual([(r["at"], r["reason"]) for r in self.watch().values()],
                             [(self.ago(60).isoformat(), "went on by itself after the last run's end")])

    def test_a_start_at_the_same_moment_wins(self):
        """The state is read again right before the write: a start stored meanwhile leaves no record."""
        import run_metrics
        real = run_metrics.main_work

        def racing(*a):
            ka.save_state({"handled": {"window-start-x": {
                "at": self.ago(1).isoformat(), "result": "continued-in-place", "session": SID}}, "fires": {}})
            return real(*a)
        with mock.patch.object(run_metrics, "main_work", racing):
            self.assertEqual(self.watch(), {})
        self.assertEqual(ka.run_active(SID, datetime.now(UTC)), self.ago(1))

    def test_a_failed_write_is_no_run(self):
        """§7.8: the DB failure is alerted by save_state; the next pass writes the record."""
        with mock.patch.object(ka, "save_state", lambda st, path=None: False):
            self.assertEqual(self.watch(), {})
        self.assertNotIn("is in a run since", self.progress())
        self.assertEqual(len(self.watch()), 1)

    def test_no_clear_right_after_a_message_typed_during_a_turn(self):
        """The owner wrote 2.5 min ago, while the turn that ended 2 min ago was running (D-307: 10 min of quiet)."""
        self.watch()
        self.chat(extra=[{"type": "attachment", "timestamp": self.ago(2.5).isoformat(), "attachment": {
            "type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"},
            "prompt": [{"type": "text", "text": "wait, why did you do that?"}]}}])
        d, _ = self.compact()
        self.assertFalse(d.due)
        self.assertRegex(d.reason, r"the owner wrote \d min ago")

    def test_a_subagent_file_that_vanishes_does_not_stop_the_pass(self):
        """Claude Code cleans it up between the look for it and its time."""
        gone, real = os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-gone.jsonl"), ka.file_mtime
        open(gone, "w").close()

        def mtime(f):
            if f == gone:
                raise FileNotFoundError(f)
            return real(f)
        with mock.patch.object(ka, "file_mtime", side_effect=mtime):
            self.assertEqual(len(self.watch()), 1)
            self.assertEqual(ka.run_active(SID, datetime.now(UTC)), self.asked)

    def paused_run(self, command="until [ $(date +%d%H%M) -ge 222150 ]; do sleep 30; done; echo go on", stopped=False):
        """The case of 22.12. 19:12: the recorded run stands at its session stop, its workers have reported, and since
        20 min only a background command of the session's own is open."""
        self.watch()
        use = assistant(self.ago(21), stop="tool_use", content=[
            {"type": "tool_use", "id": "ut1", "name": "Bash", "input": {"command": command, "run_in_background": True}}])
        started = entry("user", self.ago(20.9), toolUseResult={"backgroundTaskId": "t1"}, message={
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": "ut1", "content": "started"}]})
        end = [self.report(20.5, "t1")] if stopped else []
        self.write([owner(self.asked), assistant(self.ago(99), ctx=60_000), self.launch(98, "a1"), self.report(23, "a1"),
                    assistant(self.ago(22), ctx=155_000), use, started] + end + [assistant(self.ago(20), ctx=156_000)])
        for f in [self.path, os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-a3.jsonl")]:
            os.utime(f, (self.ago(20).timestamp(),) * 2)
        self.assertIsNone(ka.run_active(SID, datetime.now(UTC)))         # quiet for more than RUN_IDLE

    def test_a_run_that_waits_for_its_timer_is_not_told_it_is_over(self):
        for command in (None, "python3 -m unittest > suite.log"):        # a timer; a long test run of its own
            with self.subTest(command=command):
                self.tearDown()
                self.setUp()
                self.paused_run(*filter(None, [command]))
                d, rec = self.compact()
                self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
                self.assertEqual(rec["status"], "compacted", rec.get("error"))
                after = self.sent[-1][1]
                self.assertEqual(self.fire_kw[-1]["prompt"], "compact_after_chat_run")
                self.assertIn("If the run was only waiting", after)
                self.assertNotIn("No run is going on", after)
                self.assertNotIn("READY", after)
                # what its timer starts afterwards belongs to the run, without a new message of the owner
                self.assertEqual(ka.run_active(NEW, datetime.now(UTC)), self.asked)

    def test_a_run_that_is_over_is_told_so(self):
        """The timer ended, or the task-manager ran --run-stopped with one still open, or nothing is open past the
        run's 5 h: the run-end message as before."""
        for case in ("timer ended", "stopped", "past the cap"):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                self.paused_run(stopped=case != "stopped")
                if case == "stopped":
                    ka.mark_run_stopped(SID, self.ago(20))
                elif case == "past the cap":
                    st = ka.load_state()
                    (rec,) = st["handled"].values()
                    rec["at"] = self.ago(330).isoformat()
                    ka.save_state(st)
                d, rec = self.compact()
                self.assertEqual((d.due, d.trigger), (True, "run-end"), d.reason)
                self.assertIn("No run is going on now", self.sent[-1][1])

    def test_a_chat_that_set_a_timer_for_later_is_told_that_it_waits(self):
        """Step 3: "do X at 22:00", and only a timer is set: no run, but something goes on. Not so once the timer has
        ended or was stopped, nor for a timer left over from before a clean stop."""
        end = {"ended": self.report(51, "t1")}
        for case, after in (("open", "compact_after_waiting"), ("ended", "compact_after"), ("before a stop", "compact_after")):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                self.write([owner(self.ago(56), "owner: start the export at 22:00"), self.timer(55)]
                           + ([end[case], assistant(self.ago(51), ctx=156_000)] if case in end else [])
                           + [owner(self.ago(51), "owner: thanks"), assistant(self.ago(51), ctx=156_000)])
                for f in (self.path, os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-a3.jsonl")):
                    os.utime(f, (self.ago(51).timestamp(),) * 2)
                ka.save_state({"handled": {}, "fires": {},
                               "run_stops": {self.ago(54).isoformat(): SID} if case == "before a stop" else {}})
                d, rec = self.compact()
                self.assertEqual((d.due, d.trigger), (True, "idle"), d.reason)
                self.assertEqual(rec["status"], "compacted", rec.get("error"))
                self.assertEqual(self.fire_kw[-1]["prompt"], after)
                self.assertIn("Set the timers again" if case == "open" else "don't start any work", self.sent[-1][1])

    def waiting_chat(self, *entries, **state):
        self.write([owner(self.ago(80), "owner: start the export at 22:00")] + list(entries)
                   + [assistant(self.ago(51), ctx=156_000)])
        for f in (self.path, os.path.join(self.path[:-len(".jsonl")], "subagents", "agent-a3.jsonl")):
            os.utime(f, (self.ago(51).timestamp(),) * 2)
        ka.save_state(dict({"handled": {}, "fires": {}}, **state))

    def test_the_work_a_waiting_chat_starts_after_its_clear_is_a_run(self):
        """The order moved on with the hand-off: when the timer set again starts the work, the session is in a run
        without a new message of the owner."""
        self.waiting_chat(self.timer(55))
        d, rec = self.compact()
        self.assertEqual((rec["status"], rec.get("waiting"), self.fire_kw[-1]["prompt"]),
                         ("compacted", True, "compact_after_waiting"), d.reason)
        now = datetime.now(UTC)
        npath = os.path.join(os.path.dirname(self.path), NEW + ".jsonl")

        def at(minutes, e):
            return dict(e, timestamp=(now + timedelta(minutes=minutes)).isoformat(), sessionId=NEW)
        chat = [at(1, owner(now, "[keep-alive] go on")), at(2, self.timer(0, "t2")), at(30, self.report(0, "t2")),
                at(31, self.launch(0, "a9"))]
        with open(npath, "w") as fh:
            fh.write("".join(json.dumps(e) + "\n" for e in chat))
        later = now + timedelta(minutes=32)
        os.utime(npath, (later.timestamp(),) * 2)
        ka.note_chat_run(NEW, later, ka.load_state())
        (r,) = [v for v in ka.load_state()["handled"].values() if v.get("kind") == "chat"]
        self.assertEqual((r["at"], r["session"], r["reason"]),
                         (chat[2]["timestamp"], NEW, "ordered in chat by the owner before the last /clear"))
        self.assertIsNotNone(ka.run_active(NEW, later))

    def test_a_stopped_runs_late_timer_is_nothing_the_owner_ordered(self):
        """A late report's turn set a timer after --run-stopped: the /clear says that nothing goes on."""
        self.waiting_chat(self.report(56, "a1"), self.timer(55), run_stops={self.ago(60).isoformat(): SID})
        d, rec = self.compact()
        self.assertEqual((rec["status"], rec.get("waiting"), self.fire_kw[-1]["prompt"]), ("compacted", None, "compact_after"))
        self.assertEqual(d.trigger, "idle")

    def test_an_old_fired_run_is_not_brought_back_by_a_plain_chat(self):
        """A fired run that never got its --run-stopped; the owner asks something, and that turn leaves a background
        timer open: a chat, held for the owner, not a run cleared at once with "went on by itself since 05:28"."""
        for days, limit in ((3, False), (3, True), (0.25, False), (0.1, True)):
            with self.subTest(days=days, limit=limit):
                self.tearDown()
                self.setUp()
                fired = self.now - timedelta(days=days)
                self.write([owner(self.ago(25), "owner: how does the export work?"), self.timer(24),
                            assistant(self.ago(20), ctx=156_000)])
                os.utime(self.path, (self.ago(20).timestamp(),) * 2)
                ka.save_state({"handled": {"window-start-x": {
                    "at": fired.isoformat(), "result": "continued-in-place", "prompt": "continue", "session": SID,
                    "reason": "window start"}}, "fires": {},
                    "limit_hits": {"x": (fired + timedelta(hours=1)).isoformat()} if limit else {}})
                now, st = datetime.now(UTC), ka.load_state()
                self.assertFalse(ka.run_waits(SID, self.path, st, now))
                self.assertNotEqual(self.compact()[0].trigger, "mid-run")

    def test_the_start_carries_its_date_unless_it_is_today(self):
        now = datetime(2026, 12, 22, 10, tzinfo=UTC)
        for hours, want in ((3, "08:00 CET"), (12, "21.12. 23:00 CET"), (77, "19.12. 06:00 CET")):
            fire = now - timedelta(hours=hours)
            ka.save_state({"handled": {"x": {"at": fire.isoformat(), "result": "continued-in-place", "session": SID,
                                             "kind": "chat", "reason": "started in chat by the owner"}}, "fires": {}})
            self.assertEqual(ka.mid_run_text(SID, 150_000, now)["started"], want)

    def timer(self, minutes, tid="t1"):
        return entry("user", self.ago(minutes), toolUseResult={"backgroundTaskId": tid}, message={
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": "u" + tid, "content": "started"}]})

    def past_the_cap(self, *entries, writing=False):
        """The recorded run's 5 h ended 20 min ago; `entries` happened since its order. writing: worker a3 still is."""
        self.write([owner(self.ago(320)), assistant(self.ago(319), ctx=60_000)] +
                   sorted(entries, key=lambda e: e["timestamp"]))
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(sub, exist_ok=True)
        open(os.path.join(sub, "agent-a3.jsonl"), "w").close()
        for f, m in ((self.path, 2), (os.path.join(sub, "agent-a3.jsonl"), 0 if writing else 60)):
            os.utime(f, (self.ago(m).timestamp(),) * 2)
        ka.save_state({"handled": {"chat-run-x": {
            "at": self.ago(320).isoformat(), "result": "continued-in-place", "kind": "chat", "prompt": "chat",
            "session": SID, "reason": "started in chat by the owner", "run_end": self.ago(20).isoformat()}}, "fires": {}})
        self.assertEqual(list(self.watch()), ["chat-run-x"])            # no launch since the cap: no new record yet

    def test_a_run_goes_on_past_its_5_hours_while_something_is_open(self):
        """A run with timers of its own goes on over several session windows (D-402)."""
        old, last = assistant(self.ago(59), ctx=150_000), assistant(self.ago(2), ctx=156_000)
        timer = self.timer(60)
        for case, entries, writing in (
                ("its timer is open, the last worker reports", [self.launch(100, "a1"), timer, old, self.report(3, "a1"), last], False),
                ("a worker reports, the other one works", [self.launch(100, "a1"), self.launch(60, "a3"), old,
                                                           self.report(3, "a1"), last], True),
                ("a worker works, no turn since", [self.launch(60, "a3"), assistant(self.ago(21), ctx=156_000)], True)):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                self.past_the_cap(*entries, writing=writing)
                d, _ = self.compact()
                self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
                self.assertEqual(self.fire_kw[-1]["prompt"], "compact_after_chat_run")
                self.assertNotIn("No run is going on", self.sent[-1][1])

    def fired(self, **fields):
        """The recorded run becomes one the keep-alive started, with these fields."""
        st = ka.load_state()
        (rec,) = st["handled"].values()
        del rec["kind"]
        rec.update({"prompt": "continue", "reason": "window start"}, **fields)
        ka.save_state(st)
        ka.budget_eval = lambda *a, **k: {"mode": "gate", "text": "budget for this run: about +3 weekly %"}

    def test_a_fired_run_that_waits_for_its_timer_goes_on_too(self):
        """D-417: no difference to a run started in chat; the text carries its budget (D-307)."""
        self.paused_run()
        self.fired()
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        after = self.sent[-1][1]
        self.assertEqual(self.fire_kw[-1]["prompt"], "compact_after_run")
        self.assertIn("(window start); budget for this run: about +3 weekly %", after)
        self.assertIn("if it was only waiting", after)
        self.assertNotIn("No run is going on", after)
        self.assertEqual(ka.run_active(NEW, datetime.now(UTC)), self.asked)

    def test_a_fired_run_that_is_over_is_told_so(self):
        for stopped in (True, False):                # --run-stopped with a timer left; nothing is open any more
            with self.subTest(stopped=stopped):
                self.tearDown()
                self.setUp()
                self.paused_run(stopped=not stopped)
                self.fired()
                if stopped:
                    ka.mark_run_stopped(SID, self.ago(20))
                self.assertEqual(self.compact()[0].trigger, "run-end")
                self.assertIn("No run is going on now", self.sent[-1][1])

    def test_a_fired_run_that_waits_past_its_window(self):
        """The window's end has passed: the pace names the live one's, a fill-up isn't told to work until the reset
        any more. Past its 5 h the budget it was granted is over too: the text of a run without one."""
        now = datetime.now(UTC)
        self.paused_run()
        self.fired(prompt="fillup", run_end=self.ago(30).isoformat())
        text = ka.mid_run_text(SID, 150_000, now)
        self.assertEqual(text["reason"], "window start")
        self.assertIn("budget", text)
        self.assertIn(ka._hm(self.reset), text["pace"])
        st = ka.load_state()
        (rec,) = st["handled"].values()
        rec["at"] = self.ago(330).isoformat()
        ka.save_state(st)
        d, _ = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
        self.assertEqual(self.fire_kw[-1]["prompt"], "compact_after_chat_run")
        self.assertIn(f"(went on by itself after the last run's end); it counts since {ka._day_hm(self.ago(30), datetime.now(UTC))}",
                      self.sent[-1][1])

    def test_the_bookings_count_it_and_afclaudes_fires_dont(self):
        """Step 2 of docs/chat_run_plan.md: a run row of kind "chat"; nothing AFClaude typed for the usage
        model or the split's fires; its window gets a fill-up (step 3)."""
        import pacing
        import run_metrics
        import usage_model
        (key, rec), = self.watch().items()
        fired = dict(rec, at=self.ago(90).isoformat())                   # the same as a fired run's: counted
        del fired["kind"]
        handled = {key: rec, "window-start-x": fired}
        path = os.path.join(self.tmp.name, "fires.json")
        with open(path, "w") as fh:
            json.dump({"handled": handled}, fh)
        self.assertEqual(sorted((f["key"], f["kind"], f["by_owner"]) for f in run_metrics.fires_from_states([{"handled": handled}])),
                         sorted([("window-start-x", "window-start", False), (key, "chat", True)]))
        self.assertEqual(pacing.fire_times([(path, "handled", "at")]), [self.ago(90)])
        self.assertEqual(usage_model.fire_times([path]), [self.ago(90)])
        self.assertEqual(fillup.window_run(handled, self.reset)[0], "window-start-x")
        self.assertEqual(fillup.window_run({key: rec}, self.reset), (key, rec))


class SaveResend(Env):
    """Inbox #37 (22.10.): the session wrote a hand-off on its own, then ended the run; the save
    prompt five minutes later got "HANDOFF SAVED" pointing at that earlier one, and the compaction
    failed. The save prompt now asks for a NEW hand-off, and a reply without one gets it re-sent once."""
    def test_a_reply_pointing_at_an_earlier_handoff_gets_one_resend(self):
        early = self.handoff("Written before the save prompt.", at=self.now - timedelta(minutes=5))
        self.saves, self.resaves = "silent", "write"
        self.save_summary = "Written after the re-send."
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:len(SAVE)] for _, m in self.sent][:2], [SAVE, RESEND[:len(SAVE)]])
        save, resend, compact, after = (m for _, m in self.sent)
        self.assertEqual([k["prompt"] for k in self.fire_kw][:2], ["session_end_save", "session_end_save_retry"])
        self.assertTrue(resend.startswith(RESEND))
        self.assertNotIn("\n", resend)
        for part in (f"#{early['id']}", "written before the save prompt", f'session "{SID}"',
                     "tasks.py handoff write --session", "HANDOFF SAVED", "only reminder", "`tests:` note"):
            self.assertIn(part, resend)
        self.assertTrue(compact == "/clear")
        new = self.latest(unconsumed=False)
        self.assertGreater(new["id"], early["id"])
        self.assertIn("Summary: Written after the re-send.", after)
        self.assertNotIn("Written before the save prompt.", after)
        steps = rec["steps"]["save"]
        self.assertEqual((steps["status"], steps["handoff_id"]), ("saved", new["id"]))
        self.assertGreaterEqual(steps["resent_at"], steps["sent_at"])
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.alerts, [])

    def test_a_fresh_handoff_needs_no_resend(self):
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")
        self.assertFalse(any(m.startswith(RESEND) for _, m in self.sent))
        self.assertNotIn("resent_at", rec["steps"]["save"])

    def test_the_save_prompt_asks_for_a_new_handoff(self):
        text = ka.save_text(SID)
        for part in ("write a NEW short, structured hand-off", "even if you wrote one earlier",
                     "only a hand-off written after this message counts"):
            self.assertIn(part, text)
        self.assertIn("(the newest one is none,", ka.save_retry_text(SID, 0))

    def test_the_save_prompts_ask_for_the_d305_fields(self):
        """D-305: both the save prompt and its re-send name every hand-off field (the new ones are
        what only the compaction summary used to carry), and each is one the store accepts."""
        for text in (ka.save_text(SID, cwd=ka.HERE), ka.save_retry_text(SID, 3)):
            for k in store.HANDOFF_KEYS:
                self.assertIn(k, text)
            self.assertNotIn("\n", text)
        self.assertNotIn("categories", ka.save_text(SID, cwd="/srv/elsewhere"))    # its start loads no decisions: not asked
        self.assertIn("VERBATIM", ka.save_text(SID))


class CompactionFailures(Env):
    """D-234/D-235: every failure or timeout stops the compaction there, is recorded (never retried
    for the same activity), alerted, and pauses automation."""
    def assert_failed(self, rec, why, sent):
        self.assertEqual(rec["status"], "failed")
        self.assertIn(why, rec["error"])
        self.assertEqual(len(self.sent), len(sent), [m[:40] for _, m in self.sent])
        for (_, m), want in zip(self.sent, sent):
            self.assertTrue(m.startswith(want), (m[:60], want))
        p = self.paused()
        self.assertTrue(p["paused"])
        self.assertIn(f"keepalive: compaction of {SID[:8]} failed", p["reason"])
        self.assertEqual(p["by"], "runner:keepalive")
        self.assertTrue(any(a.startswith(f"AFClaude STOPPED: compaction of {SID[:8]} failed") for a in self.alerts),
                        self.alerts)
        self.assertIn("FAILED", self.progress())
        # never retried for this activity, even once the owner cleared the pause
        testenv.unpause()
        n = len(self.sent)
        self.compact()
        self.assertEqual(len(self.sent), n)
        return rec

    def test_save_timeout(self):
        """No hand-off in time (the prompt never reached the session): no /compact; an older
        hand-off is never given back instead."""
        ka.SAVE_TIMEOUT = timedelta(0)
        self.saves = "ignore"
        old = self.handoff("Old state.", at=self.now - timedelta(days=2))
        d, rec = self.compact()
        self.assert_failed(rec, "no new hand-off within 10 min of the save prompt", [SAVE])
        self.assertEqual(rec["steps"]["save"]["status"], "timeout")
        self.assertEqual(self.latest()["id"], old["id"])                      # not consumed

    def test_a_reply_without_a_handoff(self):
        """The save prompt is re-sent once; a second reply without one fails (no third prompt)."""
        self.saves = "silent"
        d, rec = self.compact()
        self.assert_failed(rec, "the session answered the save prompt and its re-send without writing a hand-off",
                           [SAVE, RESEND])
        self.assertIn("resent_at", rec["steps"]["save"])

    def test_the_resend_timing_out(self):
        self.saves, self.resaves = "silent", "ignore"
        ka.SAVE_TIMEOUT = timedelta(0)
        d, rec = self.compact()
        self.assert_failed(rec, "no new hand-off within 10 min of the save prompt (after the save prompt was "
                                "re-sent: the first reply had no hand-off)", [SAVE, RESEND])

    def test_the_resend_failing_to_send(self):
        self.saves = "silent"

        def fire(sid, cwd, message, plan, new=False, **kw):
            if message.startswith(RESEND):
                self.sent.append((plan, message))
                return 1, "", "no tmux session"
            return self.fake_fire(sid, cwd, message, plan, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "the save prompt could not be sent (after the save prompt was re-sent", [SAVE, RESEND])

    def test_save_prompt_send_failure(self):
        def fire(sid, cwd, message, plan, new=False, **kw):
            if message.startswith(SAVE):
                self.sent.append((plan, message))
                return 1, "", "no tmux session"
            return self.fake_fire(sid, cwd, message, plan, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "the save prompt could not be sent", [SAVE])
        self.assertIn("no tmux session", rec["error"])

    def test_save_still_running_at_the_timeout(self):
        ka.SAVE_TIMEOUT = timedelta(0)
        self.saves = "hang"

        def fire(sid, cwd, message, plan, new=False, **kw):
            r = self.fake_fire(sid, cwd, message, plan, **kw)
            os.utime(self.path, None)                                         # it just wrote: busy
            return r
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "(the session was still working on it)", [SAVE])

    def test_compaction_marker_timeout(self):
        """No new session within CLEAR_TIMEOUT: no hand-off sent; the saved one stays unconsumed."""
        self.clears = False
        ka.CLEAR_TIMEOUT = timedelta(0)
        d, rec = self.compact()
        self.assert_failed(rec, "no new session id within 2 min of /clear", [SAVE, "/clear"])

    def test_a_clear_that_lands_after_the_timeout(self):
        """Review B2: the next check sees the process under a new id after the timed-out /clear:
        an alert with both ids, once; nothing moved."""
        self.clears = False
        ka.CLEAR_TIMEOUT = timedelta(0)
        d, rec = self.compact()
        self.assertEqual(rec["clear_timeout"]["pid"], PID)
        self.assertEqual(ka.late_clear(SID, datetime.now(UTC)), [])        # not landed yet
        self.clears = True
        self.fake_fire(SID, "/w", "/clear", "send-keys", driver="auto", prompt="clear")   # it lands late
        self.alerts.clear()
        self.assertEqual(ka.compaction_plan(SID, datetime.now(UTC), Armed()), (None, None))
        self.assertEqual(len(self.alerts), 1, self.alerts)
        self.assertIn(f"its /clear landed late, pid {PID} goes on as {NEW[:8]}", self.alerts[0])
        self.assertEqual(ka.load_state()["compactions"][d.key]["late_clear"]["session"], NEW)
        self.assertEqual(store_driven(SID), SID)                           # the bookkeeping was not moved
        self.assertIn("was cleared into", ka.cleared_refusal(SID))         # fix round S-C: the link is stored
        ka.compaction_plan(SID, datetime.now(UTC), Armed())
        self.assertEqual(len(self.alerts), 1, self.alerts)                 # alerted once

    def test_a_start_after_the_lock_sees_a_late_clear(self):
        """Fix round S-C: a start (a run-now: the pause doesn't hold it) that waited for a flow whose
        /clear timed out and landed since does not fire its earlier plan into the old id."""
        self.clears = False
        ka.CLEAR_TIMEOUT = timedelta(0)
        self.compact()
        self.clears = True
        self.fake_fire(SID, "/w", "/clear", "send-keys", driver="auto", prompt="clear")   # it lands late
        st = {"handled": {}}
        self.alerts.clear()
        refusal, abort = [], ka.abort_start

        def aborted(*a, **kw):          # the link is stored before the abort (the side-file state saves whole)
            refusal.append(ka.cleared_refusal(SID))
            return abort(*a, **kw)
        with mock.patch.object(ka, "_fire_start") as fs, mock.patch.object(ka, "abort_start", aborted):
            self.assertEqual(ka._start_session(SID, (True, [], "send-keys"), {"uuid": "k", "run_now": True}, "r",
                                               st, None, "k", "n"), "failed")
        fs.assert_not_called()
        self.assertEqual(len(self.alerts), 1, self.alerts)                # fix round 3: abort_start's alert only
        self.assertIn("landed late", self.alerts[0])
        self.assertIn(NEW, st["handled"]["k"]["error"])                     # both ids in the one alert's detail
        self.assertIn("was cleared into", refusal[0])

    def test_follow_clear_by_hand_checks_first(self):
        """Fix round S-D: --follow-clear writes nothing unless OLD has a driven row and NEW's
        transcript starts with a /clear entry."""
        self.clears = False
        ka.CLEAR_TIMEOUT = timedelta(0)
        self.compact()                                                     # timed out: no link, no new id yet
        other = "00000000-0000-4000-8000-000000000000"
        with open(os.path.join(os.path.dirname(self.path), other + ".jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "timestamp": datetime.now(UTC).isoformat(),
                                 "message": {"role": "user", "content": "hello"}}) + "\n")
        with self.assertRaisesRegex(SystemExit, "no /clear entry"):
            ka.follow_clear_cli(SID, other)
        with self.assertRaisesRegex(SystemExit, "no transcript"):
            ka.follow_clear_cli(SID, "11111111-1111-4111-8111-111111111111")
        with self.assertRaisesRegex(SystemExit, "no driven row"):
            ka.follow_clear_cli("22222222-2222-4222-8222-222222222222", other)
        self.assertEqual(ka.load_state().get("cleared") or {}, {})          # nothing written
        self.clears = True
        self.fake_fire(SID, "/w", "/clear", "send-keys", driver="auto", prompt="clear")   # it lands late
        ka.follow_clear_cli(SID, NEW)
        self.assertEqual(store_driven(NEW), NEW)
        self.assertIn("was cleared into", ka.cleared_refusal(SID))

    def test_the_new_ids_lock_comes_before_the_db_move(self):
        """Review S1 (D-262): the new id's send lock is taken, and recorded as the flow's, before
        move_cleared moves the bookkeeping (no owner message typed in before the hand-off); the link
        comes before both (fix round S-B)."""
        order, lock, link, move = [], ka.session_lock, ka.store_clear_link, ka.move_cleared

        def locked(sid, *a):
            order.append(("lock", sid))
            return lock(sid, *a)

        def linked(old, new, at):
            order.append(("link", new))
            return link(old, new, at)

        def moved(old, new):
            rec = [v for v in ka.load_state()["compactions"].values() if v.get("status") == "running"]
            order.append(("follow", new, rec[-1].get("new_session")))
            return move(old, new)
        with mock.patch.object(ka, "session_lock", locked), mock.patch.object(ka, "move_cleared", moved), \
                mock.patch.object(ka, "store_clear_link", linked):
            d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual(order[-3:], [("link", NEW), ("lock", NEW), ("follow", NEW, NEW)])

    def test_a_failure_between_the_clear_and_the_move(self):
        """Fix round S-B: the transcript check or the new id's lock failing after the /clear leaves
        the link (the old id is refused) and the alert names the manual fix."""
        bodies = []
        ka.alert = lambda subject, body="": (self.alerts.append(subject), bodies.append(body))
        since = ka.inputs_since

        def check(path, at):   # the check after the /clear (the link is stored by then) fails
            if (ka.load_state().get("cleared") or {}).get(SID):
                raise OSError("unreadable")
            return since(path, at)
        with mock.patch.object(ka, "inputs_since", check):
            d, rec = self.compact()
        self.assert_failed(rec, "could not be checked for input before the /clear", [SAVE, "/clear"])
        self.assertIn("was cleared into", ka.cleared_refusal(SID))
        self.assertIn(f"python3 keepalive.py --follow-clear {SID} {NEW}", "\n".join(bodies))
        self.assertEqual(store_driven(SID), SID)                           # nothing moved

    def test_the_new_ids_lock_held(self):
        """Fix round S-B: the new id's send lock held after the /clear: refused old id, the manual fix named."""
        bodies, lock = [], ka.session_lock
        ka.alert = lambda subject, body="": (self.alerts.append(subject), bodies.append(body))
        with mock.patch.object(ka, "session_lock", lambda sid, *a: None if sid == NEW else lock(sid, *a)):
            d, rec = self.compact()
        self.assert_failed(rec, f"the send lock of the new session {NEW[:8]} is held", [SAVE, "/clear"])
        self.assertIn("was cleared into", ka.cleared_refusal(SID))
        self.assertIn(f"python3 keepalive.py --follow-clear {SID} {NEW}", "\n".join(bodies))

    def test_not_exactly_one_process(self):
        """D-328: no process (or two) holding the session: nothing typed after the save, an error."""
        ka.registry_holders = lambda sid: set()
        d, rec = self.compact()
        self.assert_failed(rec, "not exactly one live process holds the session", [SAVE])

    def test_the_follow_failing(self):
        """D-328: cleared, but the bookkeeping can't move (here: no live driven row): an error, no hand-off."""
        conn = store.connect()
        try:
            with store.transaction(conn):   # ended, not deleted: its cwd still names the launch cwd (5e)
                conn.execute("UPDATE driven_sessions SET ended_at=started_at")
        finally:
            conn.close()
        bodies = []
        ka.alert = lambda subject, body="": (self.alerts.append(subject), bodies.append(body))
        d, rec = self.compact()
        self.assert_failed(rec, "bookkeeping could not be moved there", [SAVE, "/clear"])
        self.assertEqual(rec["new_session"], NEW)
        self.assertEqual(self.latest()["id"], rec["steps"]["save"]["handoff_id"])
        # not rolled back: the old id stays refused; the alert names both ids and the manual fix (S6 too)
        self.assertIn("was cleared into", ka.cleared_refusal(SID))
        body = next(b for b in bodies if "--follow-clear" in b)
        self.assertIn(f"python3 keepalive.py --follow-clear {SID} {NEW}", body)
        self.assertIn(f"handoff show --session {SID}", body)
        self.assertIn(f"handoff show --session {SID}", self.progress())
        # the manual fix: refused for another id, then it moves the bookkeeping
        with self.assertRaises(SystemExit):
            ka.follow_clear_cli(SID, "00000000-0000-4000-8000-000000000000")
        self.drive(self.tmp.name)
        ka.follow_clear_cli(SID, NEW)
        conn = store.connect()
        try:
            self.assertEqual(store.get_driven_session(conn, NEW)["ended_at"], None)
        finally:
            conn.close()

    def test_a_busy_session_after_the_check(self):
        """Mid-turn when the save prompt is due (a race with the pass's own check): no save prompt, and no
        failure either (1.1.2027): a hold, and the next idle point compacts."""
        old = ka.session_idle
        calls = []

        def idle(path, now=None):
            calls.append(1)
            return len(calls) == 1                                            # the pass's check only
        ka.session_idle = idle
        ka.COMPACT_IDLE_WAIT = timedelta(0)
        try:
            d, rec = self.compact()
        finally:
            ka.session_idle = old
        self.assertEqual((d.due, rec, self.sent, self.alerts), (True, None, [], []))
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.compact()[1]["status"], "compacted")

    def test_saved_but_not_found(self):
        orig = self.fake_fire

        def fire(sid, cwd, message, plan, new=False, **kw):
            r = orig(sid, cwd, message, plan, new, **kw)
            if message == "/clear":
                h = self.latest()
                conn = store.connect()
                try:
                    actions.perform(conn, "handoff.consume", {"handoff_id": h["id"], "start_key": "other"},
                                    actor="keepalive", via="runner")
                finally:
                    conn.close()
            return r
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "the saved hand-off was not found", [SAVE, "/clear"])

    def test_db_error(self):
        old = store.latest_handoff

        def broken(*a, **k):
            raise store.DBUnavailable("the database is missing", "missing")
        store.latest_handoff = broken
        try:
            d, rec = self.compact()
        finally:
            store.latest_handoff = old
        self.assert_failed(rec, "the hand-offs could not be read", [])

    def test_the_handoff_send_failing_after_the_compaction(self):
        def fire(sid, cwd, message, plan, new=False, **kw):
            if message.startswith(AFTER):
                self.sent.append((plan, message))
                return 1, "", "send-keys failed"
            return self.fake_fire(sid, cwd, message, plan, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "the hand-off could not be sent after the /clear", [SAVE, "/clear", AFTER])
        self.assertIsNotNone(self.latest())                                   # not consumed
        # review S6: the progress note says how to give it back
        self.assertIn(f"{NEW[:8]} (cleared from {SID[:8]}) goes on without its hand-off #{self.latest()['id']}",
                      self.progress())
        self.assertIn(f"handoff show --session {SID}", self.progress())

    def test_a_raising_step(self):
        def fire(sid, cwd, message, plan, new=False, **kw):
            if message == "/clear":
                raise OSError("host bridge down")
            return self.fake_fire(sid, cwd, message, plan, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assert_failed(rec, "the /clear step failed", [SAVE])
        self.assertIn("host bridge down", rec["error"])

    def test_no_reply_to_the_handoff(self):
        old = ka.verify_reply
        ka.verify_reply = lambda path, since, timeout=None: None
        try:
            d, rec = self.compact()
        finally:
            ka.verify_reply = old
        self.assertEqual((rec["status"], rec["replied"]), ("compacted", False))
        self.assertIn("no reply from fedcba98 (cleared from abcdef01) to its hand-off", self.paused()["reason"])

    def test_a_failing_check_is_reported(self):
        """An error before the compaction (here the cost model can't be read) raises out of the
        check; the runner's compaction_check reports it (fail_stop) and stores no act."""
        old_load = ct.load

        def boom(conn=None):
            raise ValueError("the cost model's weights.cache_read must be a positive number")
        ct.load = boom
        try:
            res = testenv.runner_pass(ka, "compaction_check", now=datetime.now(UTC), session=SID)
        finally:
            ct.load = old_load
        self.assertEqual(res["note"], "the check failed")
        self.assertIn("compaction pass failed: ValueError", self.paused()["reason"])
        self.assertIsNone(testenv.act_of(ka, "compaction", SID))
        self.assertEqual(self.sent, [])


# ---------------------------------------------------------------- mid-run with subagents running (D-307)

class MidRunWithSubagents(Env):
    """D-307 follow-up: the task-manager almost always waits on background subagents, so a mid-run
    compaction goes on while they work, once the session itself is idle at its prompt. A turn that
    starts after the hand-off (their task notification) is waited for before /compact (bounded,
    COMPACT_TURN_WAIT), and the hand-off it made out of date is asked for again
    (session_end_save_refresh.md); a timeout or a hand-off still out of date is an error, as before."""
    def setUp(self):
        super().setUp()
        ka.budget_eval = lambda usage, now, display=False: {"mode": "pacing", "go": True, "reason": "GO",
                                                            "headroom": 4.0, "text": "budget: +4% weekly"}
        fire = self.now - timedelta(hours=1)
        ka.save_state({"handled": {"window-start-x": {
            "at": fire.isoformat(), "result": "continued-in-place", "session": SID, "prompt": "continue",
            "reason": "window start, GO", "run_end": (self.now + timedelta(hours=3)).isoformat()}}, "fires": {}})
        self.write([keepalive_msg(fire), assistant(self.now - timedelta(minutes=6), ctx=200_000, write=4000)])
        self.make_old()
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")   # a background subagent, written just now
        os.makedirs(sub)
        open(os.path.join(sub, "agent-a1.jsonl"), "w").close()

    def test_a_running_subagent_does_not_hold_a_mid_run_compaction(self):
        d, rec = self.compact()
        self.assertEqual((d.due, d.trigger), (True, "mid-run"), d.reason)
        self.assertEqual([m[:9] for _, m in self.sent], [SAVE[:9], "/clear", AFTER[:9]])
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual(rec["steps"]["save"]["refreshes"], [])
        # the run-end and idle triggers still wait for it (the subagent is part of the session's work)
        old = os.path.join(self.proj, f"{SID}.jsonl")   # the subagent writes under the id it started in
        self.assertEqual(ka.compaction_busy_reason(old, datetime.now(UTC)), "a subagent is working")
        self.assertIsNone(ka.compaction_busy_reason(old, datetime.now(UTC), subagents=False))
        # review S5: the new id's checks see it through the /clear chain
        new = ka.transcript_path(NEW)
        self.assertIsNone(ka.compaction_busy_reason(new, datetime.now(UTC)))
        self.assertEqual(ka.compaction_busy_reason(new, datetime.now(UTC), sid=NEW), "a subagent is working")

    def test_the_save_prompt_asks_for_the_subagents_in_flight(self):
        text = ka.save_text(SID, "mid-run")
        for part in ("in_flight", "subagent still running in the background with its agent id", "its branch",
                     "keeps running through the /clear"):
            self.assertIn(part, text)

    def test_a_notification_turn_after_the_handoff_is_waited_for_then_compacted(self):
        """The subagent reports back right after the hand-off: its turn runs, the keep-alive waits
        for it, asks for the hand-off again (the first one lists the subagent as still in flight),
        then compacts and gives back the current one."""
        self.after_save = [("notification", 4)]
        self.save_summary = "Hand-off at the save prompt."
        first = []
        orig = self.fake_fire

        def fire(sid, cwd, message, plan, new=False, **kw):
            if message.startswith(REFRESH):
                first.append(self.latest(unconsumed=False)["id"])
                self.save_summary = "Hand-off after the notification."
            return orig(sid, cwd, message, plan, new, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        save, refresh, compact, after = (m for _, m in self.sent)
        self.assertTrue(refresh.startswith(f"{REFRESH}{first[0]} is out of date"), refresh[:60])
        for part in ("a task notification (from ", f'session "{SID}"', "tasks.py handoff write --session",
                     "HANDOFF SAVED", "no new work"):
            self.assertIn(part, refresh)
        self.assertNotIn("\n", refresh)
        self.assertTrue(compact == "/clear")
        self.assertEqual(self.turn_polls, 4)                                     # waited for the turn's end
        new = self.latest(unconsumed=False)
        self.assertGreater(new["id"], first[0])
        self.assertIn("Summary: Hand-off after the notification.", after)
        self.assertNotIn("Hand-off at the save prompt.", after)
        steps = rec["steps"]["save"]
        self.assertEqual((steps["status"], steps["handoff_id"], len(steps["refreshes"])), ("saved", new["id"], 1))
        self.assertEqual((steps["refreshes"][0]["stale_id"], steps["refreshes"][0]["handoff_id"]), (first[0], new["id"]))
        self.assertIsNone(self.latest())                                         # both consumed
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.alerts, [])

    def test_a_handoff_the_notification_turn_wrote_itself_needs_no_refresh(self):
        self.after_save = [("notification", 2)]
        self.turn_handoff = "Brought up to date in the notification turn."
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:9] for _, m in self.sent], [SAVE[:9], "/clear", AFTER[:9]])
        self.assertIn("Summary: Brought up to date in the notification turn.", self.sent[-1][1])
        self.assertNotIn("Not in this hand-off", self.sent[-1][1])              # nothing came after it
        self.assertEqual(rec["steps"]["save"]["handoff_id"], self.latest(unconsumed=False)["id"])

    def test_input_between_the_last_check_and_the_clear_is_named_in_the_resume_text(self):
        """Review note (turn race): a task notification lands after the hand-off check, before the
        /clear: the hand-off can't hold it, so the resume text names it and the old transcript."""
        old = self.path
        fake = ka.fire

        def fire(sid, cwd, message, plan, new=False, **kw):
            if message == "/clear":
                self.write([entry("user", datetime.now(UTC), origin={"kind": "task-notification"},
                                  message={"role": "user", "content": "<task-notification>late</task-notification>"})],
                           "a")
            return fake(sid, cwd, message, plan, new, **kw)
        ka.fire = fire
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        after = self.sent[-1][1]
        self.assertIn("Not in this hand-off: a task notification reached the session after the hand-off", after)
        self.assertIn(f"read it in the old transcript {old} (session {SID})", after)
        self.assertEqual(rec["steps"]["lost_before_clear"][0][1], "a task notification")

    def test_a_subagent_hand_back_after_the_handoff_gets_it_asked_for_again(self):
        """A finished worker reports as a peer message ("Another Claude session sent a message",
        isMeta): that is input that makes the hand-off out of date too."""
        self.after_save = [("handback", 2)]
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:len(REFRESH)] for _, m in self.sent][1], REFRESH)
        self.assertIn("a subagent's message (from ", self.sent[1][1])
        self.assertEqual((self.fire_kw[1]["driver"], self.fire_kw[1]["prompt"]), ("auto", "session_end_save_refresh"))
        self.assertEqual(len(rec["steps"]["save"]["refreshes"]), 1)

    def test_a_message_delivered_into_the_save_turn_after_the_handoff_counts_too(self):
        self.after_save = [("queued", 0)]
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:len(REFRESH)] for _, m in self.sent][1], REFRESH)
        self.assertIn("a queued message", self.sent[1][1])

    def test_a_transcript_only_notice_after_the_handoff_is_no_running_turn(self):
        """12.11. (progress #1073): after HANDOFF SAVED a worker's hand-back started a short turn,
        then its completion notice was written transcript-only (queueTranscriptOnly: no turn of its
        own) and the session sat idle. That notice used to read as a turn still running, so the
        /clear failed as turn-busy 10 min later and paused automation. Now the session is idle: the
        hand-off is asked for again once (input reached it after the hand-off) and it is cleared."""
        ka.COMPACT_TURN_WAIT = timedelta(0)        # no waiting: the session must read as idle at once
        self.after_save = [("notice-only", 0)]
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:len(REFRESH)] for _, m in self.sent][1], REFRESH)
        self.assertIn("a subagent's message and a task notification (from ", self.sent[1][1])
        self.assertEqual([m for _, m in self.sent][2], "/clear")
        self.assertEqual(len(rec["steps"]["save"]["refreshes"]), 1)
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.alerts, [])

    def test_a_workers_notice_that_waits_beside_the_idle_session_is_no_input(self):
        """1.1.2027 05:52: the workers' own test runs ended while the session was being saved; their notices wait in
        the one queue until the worker's next tool round, and each cost a new hand-off (the fourth: a pause)."""
        self.after_save = [("agents-notice", 0)] * (ka.HANDOFF_REFRESHES + 1)
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual([m[:9] for _, m in self.sent], [SAVE[:9], "/clear", AFTER[:9]])
        self.assertEqual(rec["steps"]["save"]["refreshes"], [])
        self.assertNotIn("lost_before_clear", rec["steps"])

    def test_our_own_request_for_a_new_handoff_is_no_input(self):
        """1.1.2027 05:53: the session had written a second hand-off on its own (the first was too long) before the
        input came. That one was taken for the answer, and our own typed request then counted as new input."""
        refresh, newest, fire = ka.refresh_stale_handoff, ka.newest_handoff, self.fake_fire
        second, asked = [], []

        def before_the_check(*a):
            second.append(self.handoff("The shortened one.")["id"])
            self.arrive("queued", 0)
            self.make_old()
            return refresh(*a)

        def typed(sid, cwd, message, plan, new=False, **kw):
            if not message.startswith(REFRESH):
                return fire(sid, cwd, message, plan, new, **kw)
            asked.append(message)
            self.write([keepalive_msg(datetime.now(UTC), message)], "a")      # the answer takes the session a while
            return 0, "sent-keys afc-abcdef01", ""

        def look(sid):
            h = newest(sid)
            if asked and h["id"] == second[0]:                                # written by the time of the next look
                self.handoff("The answer.")
                self.write([assistant(datetime.now(UTC), text="HANDOFF SAVED")], "a")
                self.make_old()
            return h
        ka.fire = typed
        with mock.patch.object(ka, "refresh_stale_handoff", before_the_check), mock.patch.object(ka, "newest_handoff", look):
            d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted", rec.get("error"))
        self.assertEqual(len(asked), 1)
        self.assertTrue(asked[0].startswith(f"{REFRESH}{second[0]} is out of date"), asked[0][:60])
        self.assertGreater(rec["handoff_id"], second[0])

    def test_session_idle_looks_past_a_transcript_only_entry(self):
        t = datetime.now(UTC)
        note = {"origin": {"kind": "task-notification"}, "message": {"role": "user", "content": "<task-notification>"}}
        self.write([assistant(t, text="done"), entry("user", t, queueTranscriptOnly=True, **note)])
        self.make_old()
        self.assertTrue(ka.session_idle(self.path))
        self.assertTrue(ka.replied_since(self.path, t))
        self.write([assistant(t, text="done"), entry("user", t, **note)])   # a notification that starts a turn
        self.make_old()
        self.assertFalse(ka.session_idle(self.path))

    def test_transcript_only_notices_after_every_refresh_still_fail(self):
        """The refreshes stay bounded (HANDOFF_REFRESHES, D-234/D-235): input after every hand-off fails."""
        self.after_save = [("notice-only", 0)] * (ka.HANDOFF_REFRESHES + 1)
        d, rec = self.compact()
        CompactionFailures.assert_failed(self, rec, "new input kept reaching the session after its hand-off",
                                         [SAVE] + [REFRESH] * ka.HANDOFF_REFRESHES)

    def test_the_turn_wait_timing_out_fails_as_before(self):
        """D-234/D-235: the turn still running after COMPACT_TURN_WAIT: no /compact, recorded,
        alerted, automation paused; the hand-off stays unconsumed."""
        ka.COMPACT_TURN_WAIT = timedelta(0)
        self.after_save = [("notification", 10 ** 6)]
        d, rec = self.compact()
        CompactionFailures.assert_failed(self, rec, "was still running 10 min later", [SAVE])
        self.assertEqual(rec["steps"]["save"]["status"], "turn-busy")
        self.assertIsNotNone(self.latest())

    def test_a_handoff_out_of_date_again_after_every_refresh_fails(self):
        self.after_save = [("notification", 1)] * (ka.HANDOFF_REFRESHES + 1)
        d, rec = self.compact()
        CompactionFailures.assert_failed(self, rec, f"new input kept reaching the session after its hand-off "
                                                    f"({ka.HANDOFF_REFRESHES} hand-offs asked for again",
                                         [SAVE] + [REFRESH] * ka.HANDOFF_REFRESHES)
        self.assertEqual(len(rec["steps"]["save"]["refreshes"]), ka.HANDOFF_REFRESHES)

    def test_a_refresh_answered_without_a_handoff_fails(self):
        self.after_save = [("notification", 1)]
        self.refreshes = "silent"
        d, rec = self.compact()
        CompactionFailures.assert_failed(self, rec, "the session answered the save prompt and its re-send without "
                                                    "writing a hand-off (asking again for the hand-off that new "
                                                    "input made out of date, D-307)", [SAVE, REFRESH])

    def test_inputs_since(self):
        t0 = datetime.now(UTC)
        self.write([entry("user", t0 - timedelta(seconds=5), origin={"kind": "task-notification"},
                          message={"role": "user", "content": "<task-notification>early"}),
                    entry("user", t0 + timedelta(seconds=1),
                          message={"role": "user", "content": [{"type": "tool_result", "content": "x"}]}),
                    entry("user", t0 + timedelta(seconds=2), isMeta=True, message={"role": "user", "content": "meta"}),
                    entry("user", t0 + timedelta(seconds=3), isSidechain=True, message={"role": "user", "content": "s"}),
                    entry("queue-operation", t0 + timedelta(seconds=4), operation="dequeue"),
                    entry("queue-operation", t0 + timedelta(seconds=5), operation="remove", content="<task-n"),
                    entry("user", t0 + timedelta(seconds=6), origin={"kind": "task-notification"},
                          message={"role": "user", "content": "<task-notification>late"}),
                    owner(t0 + timedelta(seconds=7)),
                    entry("user", t0 + timedelta(seconds=8), isMeta=True,     # a subagent's hand-back (peer)
                          origin={"kind": "peer", "from": "a1", "handback": True},
                          message={"role": "user", "content": "Another Claude session sent a message:\n"
                                                              "<agent-message from=\"a1\">done</agent-message>"})])
        self.assertEqual([w for _, w in ka.inputs_since(self.path, t0)],
                         ["a queued message", "a task notification", "a typed message", "a subagent's message"])
        self.assertEqual(ka.inputs_since(self.path, t0 + timedelta(seconds=8)), [])

    def test_inputs_since_leaves_out_what_a_subagent_got(self):
        """One queue serves the session and its subagents: the notice of a subagent's own background command is no
        input of the session once its delivery to the subagent is proven; anything else in the queue is."""
        t0 = datetime.now(UTC) - timedelta(minutes=5)
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(sub, exist_ok=True)

        def at(s):
            return t0 + timedelta(seconds=s)

        def notice(task):
            return (f"<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_{task}</tool-use-id>\n"
                    "<status>completed</status>\n</task-notification>")

        def enqueue(s, text):
            return entry("queue-operation", at(s), operation="enqueue", content=text)

        def remove(s, text, uuid=None, reason="absorbed_mid_turn"):
            return entry("queue-operation", at(s), operation="remove", content=text, reason=reason,
                         **({"commandUuid": uuid, "deliveryId": "d-" + uuid} if uuid else {}))

        def handed(s, text, uuid, side=False):
            return entry("attachment", at(s), isSidechain=side,
                         attachment={"type": "queued_command", "prompt": text, "source_uuid": uuid})

        def seen(main, *agent):
            self.write(main)
            with open(os.path.join(sub, "agent-a1.jsonl"), "w") as fh:
                fh.writelines(json.dumps(e) + "\n" for e in agent)
            return [round((t - t0).total_seconds()) for t, _ in ka.inputs_since(self.path, t0)]

        n, report = notice("b1"), "<agent-message from=\"a1\">done</agent-message>"
        got = handed(-9, n, "u1", side=True)
        # the subagent's: queued before the hand-off, taken after it; both after it; an idle subagent woken by it
        self.assertEqual(seen([enqueue(-9, n), remove(5, n, "u1")], got), [])
        self.assertEqual(seen([enqueue(3, n), remove(5, n, "u1")], got), [])
        self.assertEqual(seen([enqueue(3, n), remove(5, n, reason="delivered_to_agent")]), [])
        # still waiting although the session stood idle: an idle session gets its own at once
        done = assistant(at(-10), text="HANDOFF SAVED")
        self.write([done, enqueue(3, n)])
        self.make_old()
        self.assertEqual(ka.inputs_since(self.path, t0), [])
        self.write([done, enqueue(3, report)])                    # a report is never left out
        self.make_old()
        self.assertEqual(len(ka.inputs_since(self.path, t0)), 1)
        # no proof: still waiting beside a turn or for a moment only, no trace of the delivery, no id, another delivery's id
        self.assertEqual(seen([done, enqueue(3, n)], got), [3])
        self.assertEqual(seen([enqueue(3, n)], got), [3])
        self.assertEqual(seen([enqueue(3, n), remove(5, n, "u1")]), [3, 5])
        self.assertEqual(seen([enqueue(3, n), remove(5, n)], got), [3, 5])
        self.assertEqual(seen([enqueue(3, n), remove(5, n, "u2")], got), [3, 5])
        # the session's own, also when a fork's transcript holds a copy of the delivery
        self.assertEqual(seen([enqueue(3, n), remove(5, n, "u1"), handed(3, n, "u1")], got), [3, 5])
        # the same notice queued for both: the session's stays
        self.assertEqual(seen([enqueue(3, n), enqueue(3, n), remove(4, n, "u2"), handed(3, n, "u2"),
                               remove(5, n, "u1")], got), [3, 4])
        self.assertEqual(seen([enqueue(3, n), enqueue(3, n), remove(5, n, "u1")], got), [3])
        # a subagent's report and the owner's message (queued without its text) always count
        for text, queued in ((report, report), ("owner: stop", None)):
            self.assertEqual(seen([enqueue(3, queued), remove(5, text, "u1")], handed(3, text, "u1", side=True)), [3, 5])


# ---------------------------------------------------------------- starts never compact (D-238)

class StartsNeverCompact(Env):
    KEY = "window-start-2026-10-07"

    def start(self, args=Armed()):
        at = NIGHT + timedelta(days=1)
        r = ka.handle_fire(SID, {"uuid": self.KEY, "timestamp": at, "budget": "budget for this run: +14%",
                                 "headroom": 14.0, "start_at": at}, "window start, CONTINUE: test", ka.load_state(), args)
        return r, ka.load_state()["handled"].get(self.KEY)

    def test_a_start_only_continues(self):
        """A big, old conversation at a start: only the continue goes out (no save prompt, no
        /compact, no hand-off); the run starts on the context the watcher left."""
        self.handoff("Unconsumed.")
        r, rec = self.start()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].startswith("[keep-alive] A new run starts"))
        self.assertNotIn("compaction", rec)
        self.assertEqual(rec["result"], "continued-in-place")
        self.assertIsNotNone(self.latest())

    def test_a_start_waits_for_a_running_compaction(self):
        """The cron's window-start (its own process) finds the session lock held: it waits up to
        COMPACT_LOCK_WAIT, then the start is aborted (an error, automation paused)."""
        ka.COMPACT_LOCK_WAIT = timedelta(0)
        lock = ka.session_lock(SID)
        try:
            r, rec = self.start()
        finally:
            ka.release_lock(lock)
        self.assertEqual((r, rec["result"]), ("failed", "start-failed"))
        self.assertIn("the session is still busy with a compaction", rec["error"])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.paused()["paused"])
        testenv.unpause()
        ka.save_state({"handled": {}, "fires": {}})
        r, rec = self.start()                                                  # free again: it fires
        self.assertEqual(rec["result"], "continued-in-place")

    def test_dry_run_start(self):
        r, rec = self.start(args=DryRun())
        self.assertEqual((self.sent, rec["result"]), ([], "dry-run"))
        self.assertNotIn("compaction", rec)


# ---------------------------------------------------------------- the owner-typing check and the start guard

CAPTURE_IDLE = ("\x1b[38;5;244m" + "─" * 80 + "\n"
                "\x1b[39m❯\xa0\x1b[2mb, run every night\x1b[0m\x1b[39m\x1b[49m\n"
                "\x1b[38;5;244m" + "─" * 80 + "\n"
                "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on\x1b[38;5;246m · ← 2 agents\n")
CAPTURE_DRAFT = ("─" * 80 + "\n"
                 + "❯ please also che\x1b[7m \x1b[27m\n"
                 + "─" * 80 + "\n  ⏵⏵ auto mode on\n")
CAPTURE_BOX = ("╭" + "─" * 78 + "╮\n"
               "│ > \x1b[7m \x1b[0m\x1b[2mTry \"refactor\"\x1b[0m" + " " * 50 + "│\n"
               "╰" + "─" * 78 + "╯\n")
CAPTURE_DIALOG = ("─" * 80 + "\n Select model\n ❯ 1. Opus\n   2. Sonnet\n\n"
                  " \x1b[2mEnter to confirm · Esc to exit\x1b[0m\n")
# A real idle task-manager pane (trimmed, Claude Code 2.1.283): the input box's top border carries
# the session's title, an "Update installed" line above it, the agents panel below the footer.
CAPTURE_TITLED = ("\x1b[38;5;246m✻\x1b[39m \x1b[38;5;246mWaiting for \x1b[1m1\x1b[0m\x1b[38;5;246m\x1b[49m background "
                  "agent to finish\x1b[39m\n"
                  "                                        \x1b[38;5;114m✔ Update installed · Restart to update\x1b[39m\n"
                  "\x1b[38;5;244m" + "─" * 48 + " task-manager keep-alive build ─\n"
                  "\x1b[39m❯\xa0\x1b[2mok\x1b[0m\x1b[39m\x1b[49m\n"
                  "\x1b[38;5;244m" + "─" * 80 + "\n"
                  "\x1b[39m  \x1b[38;5;220m⏵⏵ auto mode on\x1b[38;5;246m · \x1b[38;5;44m1 shell, 1 monitor\x1b[38;5;246m · "
                  "← 1 agent · ↓ to manage\x1b[39m\n\n"
                  "\x1b[1m  ● main\n"
                  "\x1b[0m\x1b[38;5;246m\x1b[49m  ◯ afclaude-worker\x1b[39m  \x1b[38;5;246mFix input-box detection\x1b[39m "
                  "\x1b[38;5;246m3m 17s · ↓ 70.6k tokens\x1b[39m\n\n")
CAPTURE_UNKNOWN = "Welcome back\n$ \n"


# ---------------------------------------------------------------- the same through the runner (phase 3a S6)

class ThroughTheRunner:
    """The compaction tests again with the resident runner as the caller: its compaction_check tick
    (keepalive.runner_pass in a fresh process) stores the act, then the runner starts the act under
    its run key (another fresh process). The decision a test sees is the check's. The runner's passes
    are always armed (as the watcher ran), so the dry-run test is the watcher's only."""
    def setUp(self):
        super().setUp()
        testenv.clear_watch()
        self.addCleanup(testenv.clear_watch)
        self.checks = []
        plan = ka.compaction_plan

        def spy(sid, now, args):
            out = plan(sid, now, args)
            self.checks.append(out[0])
            return out
        ka.compaction_plan = spy
        self.addCleanup(setattr, ka, "compaction_plan", plan)

    def compact(self, args=None, now=None, sid=None):
        if args is not None and not getattr(args, "arm", False):
            self.skipTest("the runner's passes are always armed")
        t = now or datetime.now(UTC)
        sid = sid or self.live                                            # after a /clear: the new id (D-328)
        self.checks.clear()
        res = testenv.runner_pass(ka, "compaction_check", now=t, session=sid)
        self.assertEqual(res["status"], "ok")
        d = self.checks[0]
        act = testenv.act_of(ka, "compaction", sid)
        if act is not None:
            self.assertEqual(act["key"], d.key)
            testenv.runner_act(ka, "compaction", now=t, session=sid)
            self.assertIsNone(testenv.act_of(ka, "compaction", sid))          # the act ended: its entry is dropped
        recs = ka.load_state().get("compactions") or {}
        return d, (recs.get(d.key) if d is not None and d.key else None)


class CompactWhenIdleRunner(ThroughTheRunner, CompactWhenIdle):
    def test_the_owner_holding_it_or_no_live_tmux_session(self):
        """As the watcher's; any other preflight problem is reported by the check itself (fail_stop),
        as run() reports it."""
        for problem, why in ((f"{ka.RC_HELD} thread (pid [7]); ...", "the owner holds the session"),
                             (None, "not live in its tmux session (plan resume)")):
            ka.preflight = (lambda sid, p=problem: (False, [p], None)) if problem else \
                (lambda sid: (True, [], "resume"))
            d, rec = self.compact()
            self.assertIn(why, d.reason)
            self.assertIsNone(rec)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.paused()["paused"])
        ka.preflight = lambda sid: (False, ["host process info unavailable (OSError: x)"], None)
        res = testenv.runner_pass(ka, "compaction_check", now=datetime.now(UTC), session=SID)
        self.assertEqual(res["note"], "the check failed")
        self.assertIn("compaction pass failed: RuntimeError", self.paused()["reason"])
        self.assertIsNone(testenv.act_of(ka, "compaction", SID))
        self.assertEqual(self.sent, [])


class CompactAtRunEndRunner(ThroughTheRunner, CompactAtRunEnd):
    pass


class RunStartedInChatRunner(ThroughTheRunner, RunStartedInChat):
    def watch(self, now=None):
        """The runner's `watch` job (a fresh process) instead of watch_pass alone."""
        res = testenv.runner_pass(ka, "watch", now=now or datetime.now(UTC), session=self.live)
        self.assertEqual(res["status"], "ok")
        return {k: v for k, v in ka.load_state().get("handled", {}).items() if v.get("kind") == "chat"}


class CompactMidRunRunner(ThroughTheRunner, CompactMidRun):
    def busy_after_the_check(self, checks=2):            # the check tick's and the act's own
        return super().busy_after_the_check(checks)


class CompactionFailuresRunner(ThroughTheRunner, CompactionFailures):
    def test_a_busy_session_after_the_check(self):
        """Mid-turn when the save prompt is due (after the check tick and the act's own check): a hold."""
        old = ka.session_idle
        calls = []

        def idle(path, now=None):
            calls.append(1)
            return len(calls) <= 2                                            # the two checks only
        ka.session_idle = idle
        ka.COMPACT_IDLE_WAIT = timedelta(0)
        try:
            d, rec = self.compact()
        finally:
            ka.session_idle = old
        self.assertEqual((d.due, rec, self.sent, self.alerts), (True, None, [], []))
        self.assertFalse(self.paused()["paused"])
        self.assertEqual(self.compact()[1]["status"], "compacted")


class RunnerActs(ThroughTheRunner, Env):
    def test_a_check_due_stores_the_act_and_a_changed_plan_is_not_run(self):
        t = datetime.now(UTC)
        testenv.runner_pass(ka, "compaction_check", now=t, session=SID)
        act = testenv.act_of(ka, "compaction", SID)
        self.assertEqual(act["key"], self.checks[0].key)
        self.assertEqual(ka.parse_ts(act["at"]), t)
        testenv.runner_pass(ka, "compaction_check", now=t + timedelta(minutes=1), session=SID)   # a minute on: still pending
        self.assertEqual(testenv.act_of(ka, "compaction", SID), act)                     # same run key: never twice
        res = testenv.runner_pass(ka, "compaction", "compact-other.20261005T000000", now=t, session=SID)
        self.assertIn("its plan changed", res["note"])
        self.assertEqual(self.sent, [])
        testenv.runner_act(ka, "compaction", now=t + timedelta(minutes=1), session=SID)
        self.assertEqual(len(self.sent), 3)

    def test_the_lock_held_by_a_start_drops_the_act_and_the_next_check_plans_again(self):
        t = datetime.now(UTC)
        testenv.runner_pass(ka, "compaction_check", now=t, session=SID)
        first = testenv.act_of(ka, "compaction", SID)
        lock = ka.session_lock(SID)
        try:
            testenv.runner_act(ka, "compaction", now=t, session=SID)
        finally:
            ka.release_lock(lock)
        self.assertIsNone(testenv.act_of(ka, "compaction", SID))
        testenv.runner_pass(ka, "compaction_check", now=t + timedelta(minutes=1), session=SID)
        again = testenv.act_of(ka, "compaction", SID)
        self.assertNotEqual(again["run"], first["run"])                              # a new run key
        testenv.runner_act(ka, "compaction", now=t + timedelta(minutes=1), session=SID)
        self.assertEqual(ka.load_state()["compactions"][again["key"]]["status"], "compacted")

    def test_a_hold_is_logged_once_across_the_runs(self):
        self.idle_transcript(idle=timedelta(minutes=30))
        lines = []
        old = ka.log
        ka.log = lines.append
        try:
            for k in range(3):
                testenv.runner_pass(ka, "compaction_check", now=self.now + timedelta(seconds=k), session=SID)
        finally:
            ka.log = old
        self.assertEqual(len([ln for ln in lines if "idle 30 min" in ln]), 1, lines)


class OwnerTyping(unittest.TestCase):
    def test_pane_input(self):
        self.assertEqual(ka.pane_input(CAPTURE_IDLE), ("box", ""))            # a dimmed suggestion
        self.assertEqual(ka.pane_input(CAPTURE_DRAFT), ("box", "pleasealsoche"))
        self.assertEqual(ka.pane_input(CAPTURE_BOX), ("box", ""))             # cursor + placeholder
        self.assertEqual(ka.pane_input(CAPTURE_DIALOG), ("dialog", ""))
        multi = "─" * 20 + "\n❯ first line\n  second\n" + "─" * 20 + "\n"
        self.assertEqual(ka.pane_input(multi), ("box", "firstlinesecond"))

    def test_a_titled_border(self):
        """14.10.: the input box's top border carries the session's title; it was read as no input
        box (a dialog), which held the idle compaction until the cache expired."""
        self.assertEqual(ka.pane_input(CAPTURE_TITLED), ("box", ""))
        draft = CAPTURE_TITLED.replace("\x1b[2mok\x1b[0m", "check the logs\x1b[7m \x1b[27m")
        self.assertEqual(ka.pane_input(draft), ("box", "checkthelogs"))
        left = "── my session " + "─" * 60 + "\n❯ \n" + "─" * 80 + "\n"     # a title on the left
        self.assertEqual(ka.pane_input(left), ("box", ""))

    def test_dialogs_and_unreadable_panes(self):
        permission = ("─" * 80 + "\n Bash command\n\n   ls\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n")
        self.assertEqual(ka.pane_input(permission), ("dialog", ""))
        self.assertEqual(ka.pane_input("─" * 80 + "\n Resume session\n\n ↑/↓ to navigate · esc to cancel\n"),
                         ("dialog", ""))
        self.assertEqual(ka.pane_input(CAPTURE_UNKNOWN), (None, ""))
        self.assertEqual(ka.pane_input(""), (None, ""))
        # the footer's own hints aren't a dialog; a hint far up in the chat isn't either
        self.assertEqual(ka.pane_input("─" * 80 + "\n  ⏵⏵ auto mode on · esc to interrupt\n"), (None, ""))
        chat = "press Esc to cancel it\n" + "─" * 80 + "\nsome text\n" + "─" * 80 + "\nmore\n" + "─" * 80 + "\nend\n"
        self.assertEqual(ka.pane_input(chat), (None, ""))
        self.assertEqual(ka.pane_input("── a note ──\n❯ hi\n" + "─" * 80 + "\n"), (None, ""))   # too short for a rule

    def run_typing(self, clients, pane, rc=0):
        calls = []

        def run(argv, **k):
            calls.append(argv)
            out = clients if argv[1] == "list-clients" else pane
            return types.SimpleNamespace(returncode=rc, stdout=out, stderr="boom")
        old = ka.host.run_on_host
        ka.host.run_on_host = run
        try:
            return ka.owner_typing(SID, datetime(2026, 10, 14, 12, 0, tzinfo=UTC)), calls
        finally:
            ka.host.run_on_host = old

    def test_owner_typing(self):
        testenv.tmux_row(SID)                    # its stored tmux name (3b S2), the one checked
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC).timestamp()
        why, calls = self.run_typing("", CAPTURE_IDLE)
        self.assertIsNone(why)
        self.assertEqual(calls, [["tmux", "list-clients", "-t", "=afc-abcdef01", "-F", "#{client_activity}"],
                                 ["tmux", "capture-pane", "-e", "-p", "-t", "=afc-abcdef01:"]])
        why, calls = self.run_typing(f"{int(now - 120)}\n", CAPTURE_IDLE)
        self.assertIn("the owner typed in a terminal attached to afc-abcdef01 2 min ago", why)
        self.assertEqual(len(calls), 1)
        why, _ = self.run_typing(f"{int(now - 3600)}\n", CAPTURE_DRAFT)
        self.assertEqual(why, "a draft in afc-abcdef01's input box (13 characters)")
        why, _ = self.run_typing("", CAPTURE_DIALOG)
        self.assertEqual(why, "a dialog or menu is open on afc-abcdef01's pane")
        why, _ = self.run_typing("", CAPTURE_TITLED)
        self.assertIsNone(why)
        with self.assertRaisesRegex(RuntimeError, r"can't read afc-abcdef01's pane: .*\(last lines: Welcome back \| \$\)"):
            self.run_typing("", CAPTURE_UNKNOWN)
        with self.assertRaisesRegex(RuntimeError, "tmux list-clients afc-abcdef01 failed rc=1"):
            self.run_typing("", "", rc=1)

    def test_the_bridge_shapes(self):
        import host
        self.assertEqual(host.bridge_argv(["tmux", "list-clients", "-t", "=afc-abcdef01", "-F", "#{client_activity}"]),
                         ["tmux-clients", "afc-abcdef01"])
        self.assertEqual(host.bridge_argv(["tmux", "capture-pane", "-e", "-p", "-t", "=afc-abcdef01:"]),
                         ["tmux-capture", "afc-abcdef01"])


class StartSoon(Env):
    def setUp(self):
        super().setUp()
        ka.start_soon = self.old["start_soon"]
        self.old_lm = ka.last_mile_next_start
        ka.last_mile_next_start = lambda now, usage=None: None

    def tearDown(self):
        ka.last_mile_next_start = self.old_lm
        super().tearDown()

    def test_start_soon(self):
        old_rs = ka.running_session
        ka.running_session = lambda now, st=None: SID                          # SID's run goes on: the start keeps it
        self.addCleanup(setattr, ka, "running_session", old_rs)
        before = NIGHT - timedelta(minutes=30)                                 # 22:30 Berlin
        self.assertIn("the session-window start", ka.start_soon(SID, before))
        self.assertIsNone(ka.start_soon(SID, NIGHT - timedelta(hours=3)))
        ka.defer_window_start("window-start-x", SID, NIGHT - timedelta(hours=3) + timedelta(minutes=10), "user active")
        self.assertIn("a postponed session-window start", ka.start_soon(SID, NIGHT - timedelta(hours=3)))
        ka.save_deferred({})
        ka.save_fillup({"plans": {SID: {"status": "wait", "start": (NIGHT - timedelta(hours=2, minutes=40)).isoformat()}}})
        self.assertIn("the fill-up run is planned", ka.start_soon(SID, NIGHT - timedelta(hours=3)))
        ka.save_fillup({"plans": {SID: {"status": "hold"}}})
        ka.last_mile_next_start = lambda now, usage=None: now + timedelta(minutes=20)
        self.assertIn("the last-stretch slot starts", ka.start_soon(SID, NIGHT - timedelta(hours=3)))

    # 3c S1: with two task-managers (testenv's A, rank 1, and SID, rank 2) only the session the start
    # continues is held
    A = testenv.SID

    def test_a_window_start_holds_only_the_picked_task_manager(self):
        before = NIGHT - timedelta(minutes=30)
        self.assertEqual(ka.start_continues(before), self.A)                  # the pick: rank 1
        self.assertIn("the session-window start", ka.start_soon(self.A, before))
        self.assertIsNone(ka.start_soon(SID, before))
        ka.last_mile_next_start = lambda now, usage=None: now + timedelta(minutes=20)
        t = NIGHT - timedelta(hours=3)
        self.assertIn("the last-stretch slot starts", ka.start_soon(self.A, t))
        self.assertIsNone(ka.start_soon(SID, t))

    def test_the_fill_up_plan_holds_only_its_session(self):
        t = NIGHT - timedelta(hours=3)
        ka.save_fillup({"plans": {self.A: {"status": "wait", "start": (t + timedelta(minutes=20)).isoformat()},
                                  SID: {"status": "skip"}}})
        self.assertIn("the fill-up run is planned", ka.start_soon(self.A, t))
        self.assertIsNone(ka.start_soon(SID, t))
        ka.save_fillup({"plan": {"status": "fire"}})                           # the global one before 3c S1: nobody's
        self.assertIsNone(ka.start_soon(self.A, t))

    def test_each_task_managers_fill_up_plan_is_kept(self):
        # the watch tick plans the fill-up of every task-manager of the registry in turn: each one's plan
        # stays its own (one global plan alternated between them, so start_soon saw the other's half the time)
        t = NIGHT - timedelta(hours=3)
        plans = {self.A: {"status": "wait", "reason": "planned", "start": t + timedelta(minutes=20),
                          "recheck_at": t + timedelta(minutes=20), "reset": t + timedelta(minutes=25),
                          "remaining": 5.0, "rate": 60.0, "rate_src": "default", "time_min": 5.0, "factor": 1.1,
                          "cost": 0.5, "ratio": 0.1},
                 SID: {"status": "skip", "reason": "no run in this session window"}}
        old = (ka.usage_cache_checked, ka.fillup_decision, ka._usage_young)
        self.addCleanup(lambda: (setattr(ka, "usage_cache_checked", old[0]), setattr(ka, "fillup_decision", old[1]),
                                 setattr(ka, "_usage_young", old[2])))
        ka.usage_cache_checked = lambda: {}
        ka.fillup_decision = lambda sid, now, u: dict(plans[sid])
        ka._usage_young = lambda u, now: True
        ka.save_fillup({"plan": {"status": "fire"}})                           # stored before 3c S1: dropped
        for _ in range(2):
            ka.fillup_plan(self.A, t)
            ka.fillup_plan(SID, t)
        f = ka.load_fillup()
        self.assertNotIn("plan", f)
        self.assertEqual({k: v["status"] for k, v in f["plans"].items()}, {self.A: "wait", SID: "skip"})
        self.assertIn("the fill-up run is planned", ka.start_soon(self.A, t))
        self.assertIsNone(ka.start_soon(SID, t))

    def test_a_planned_start_holds_the_session_its_pick_continues(self):
        # D-274: a start planned late in its session window (or postponed) fires from its deferred entry
        # with pick: True; the entry's session is only the anchor (store.start_manager), so the hold
        # follows the pick, not the entry
        t = NIGHT - timedelta(hours=3)
        self.assertEqual(ka.start_continues(t), self.A)                       # the pick: rank 1
        ka.defer_window_start("window-start-x", SID, t + timedelta(minutes=10), "planned", planned=True,
                              deadline=t + timedelta(hours=2))
        self.assertIn("a postponed session-window start", ka.start_soon(self.A, t))
        self.assertIsNone(ka.start_soon(SID, t))
        ka.save_deferred({})
        ka.defer_window_start("window-start-x", self.A, t + timedelta(minutes=10), "user active")
        self.assertIsNone(ka.start_soon(SID, t))                               # A's entry, but SID isn't picked either
        old_rs = ka.running_session
        ka.running_session = lambda now, st=None: SID                          # SID's run goes on: the start keeps it
        self.addCleanup(setattr, ka, "running_session", old_rs)
        self.assertIn("a postponed session-window start", ka.start_soon(SID, t))
        self.assertIsNone(ka.start_soon(self.A, t))

    def test_a_failed_pick_raises(self):
        old = ka._pick_candidates
        ka._pick_candidates = lambda chained: (_ for _ in ()).throw(RuntimeError("db gone"))
        self.addCleanup(setattr, ka, "_pick_candidates", old)
        with self.assertRaisesRegex(RuntimeError, "db gone"):
            ka.start_soon(SID, NIGHT - timedelta(minutes=30))

    def test_a_run_fire_without_its_session_is_nobodys(self):
        st = {"handled": {"old": {"at": (self.now - timedelta(hours=1)).isoformat(), "result": "fired"}}}
        self.assertIsNone(ka.latest_run_fire(SID, st, self.now))


class SeveralTaskManagers(Env):
    """3c S1: the compaction's texts, notes and run_log rows are the compacted session's own
    project's (StartSoon: a start holds only the session it continues)."""

    def setUp(self):
        super().setUp()
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM run_log WHERE component='compaction'")
        finally:
            conn.close()

    def rows(self):
        conn = store.connect()
        try:
            return [r for r in store.run_log(conn, "compaction", 100) if r["session_id"] == SID]
        finally:
            conn.close()

    def test_its_texts_and_notes_point_at_its_own_project(self):
        d = self.tmp.name
        afc = d + "-afc"                                                       # another project's (AFClaude's) doc
        ka.PROGRESS_FILE = os.path.join(afc, "PROGRESS.md")
        testenv.notes_project(afc)
        _, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")
        after = self.sent[-1][1]
        self.assertIn(f"latest Status line in {os.path.join(d, 'PROGRESS.md')}", after)
        self.assertNotIn(ka.PROGRESS_FILE, after)
        self.assertIn(f"cleared {SID[:8]} after a hand-off (idle", self.progress())
        self.assertNotIn("compacted", testenv.notes(afc))
        rows = self.rows()
        self.assertEqual([r["decision"] for r in rows], ["COMPACT"])
        key = next(k for k, v in ka.load_state()["compactions"].items() if v.get("session") == SID)
        self.assertTrue(rows[0]["reason"].startswith(f"compaction {key} of {SID[:8]}: idle:"), rows[0]["reason"])

    def test_one_row_per_attempt_key_none_in_dry_run_or_for_a_hold(self):
        self.soon = "a start soon"
        d, rec = self.compact()
        self.assertIsNone(rec)                                                 # held: nothing recorded
        self.assertEqual(self.rows(), [])
        self.soon = None
        d, rec = self.compact(args=DryRun())
        self.assertEqual((rec["status"], self.rows()), ("dry-run", []))
        ka._compaction_logged(SID, "k1", "MISSED", "idle: one")
        ka._compaction_logged(SID, "k1", "MISSED", "idle: again")             # a retry of the same key
        self.assertEqual([r["reason"] for r in self.rows()], [f"compaction k1 of {SID[:8]}: idle: one"])

    def test_missed_armed_writes_its_row(self):
        self.idle_transcript(idle=timedelta(minutes=58))
        _, rec = self.compact()
        self.assertEqual(rec["status"], "missed")
        self.assertEqual([r["decision"] for r in self.rows()], ["MISSED"])
        self.compact()                                                        # the next pass: no second row
        self.assertEqual(len(self.rows()), 1)

    def test_a_session_without_a_project_fails_before_anything_is_typed(self):
        testenv.managed_project("notes-" + os.path.basename(self.tmp.name), "")()
        _, rec = self.compact()
        self.assertEqual((rec["status"], self.sent), ("failed", []))
        self.assertIn("the session belongs to no project", rec["error"])
        self.assertTrue(self.paused()["paused"])
        self.assertTrue(any("compaction of abcdef01 failed" in a for a in self.alerts))
        self.assertEqual([r["decision"] for r in self.rows()], ["FAILED"])
        self.assertNotIn("FAILED", self.progress())                           # no project: no note anywhere

    def test_a_failed_row_write_is_a_fail_stop(self):
        old = ka._run_log
        ka._run_log = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("disk full"))
        self.addCleanup(setattr, ka, "_run_log", old)
        _, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")
        self.assertTrue(self.paused()["paused"])
        self.assertTrue(any("COMPACT row of the compaction" in a for a in self.alerts))


class FailStopAtStart(Env):
    """Every failure or timeout of a start (not only the compaction) is an error: alerted, recorded,
    automation paused; before the continue went out the start is aborted (start-failed)."""
    KEY = "window-start-2026-10-07"

    def start(self):
        at = NIGHT + timedelta(days=1)
        r = ka.handle_fire(SID, {"uuid": self.KEY, "timestamp": at, "budget": "b", "headroom": 1.0,
                                 "start_at": at}, "window start, CONTINUE: test", ka.load_state(), Armed())
        return r, ka.load_state()["handled"].get(self.KEY)

    def test_no_reply_within_the_verify_timeout_pauses(self):
        old = ka.verify_reply
        ka.verify_reply = lambda path, since, timeout=None: None
        try:
            r, rec = self.start()
        finally:
            ka.verify_reply = old
        self.assertEqual(rec["result"], "no-reply-within-timeout")             # the run counts (RUN_RESULTS)
        self.assertIn("keep-alive continue of abcdef01 failed: no-reply-within-timeout", self.paused()["reason"])
        self.assertEqual(self.alerts, ["AFClaude STOPPED: keep-alive continue of abcdef01 failed: "
                                       "no-reply-within-timeout"])

    def test_launcher_failure_pauses(self):
        ka.fire = lambda *a, **k: (1, "", "ka_resume.sh: no such session")
        r, rec = self.start()
        self.assertEqual(rec["result"], "launcher-failed")
        self.assertTrue(self.paused()["paused"])

    def test_fire_raising_aborts_the_start(self):
        """e.g. the bridge call timed out, or a take-over's holder did not exit."""
        def fire(*a, **k):
            raise ka.subprocess.TimeoutExpired("ka_resume.sh", 120)
        ka.fire = fire
        r, rec = self.start()
        self.assertEqual((r, rec["result"]), ("failed", "start-failed"))
        self.assertIn("TimeoutExpired", rec["error"])
        self.assertIn("keepalive: start of abcdef01 aborted: start failed", self.paused()["reason"])
        self.assertNotIn("fires", json.dumps(rec))
        self.assertIn("ABORTED", self.progress())

    def test_preflight_refusal_pauses(self):
        ka.preflight = lambda sid: (False, ["host process info unavailable (TimeoutExpired: x)"], None)
        r, rec = self.start()
        self.assertEqual((rec["result"], rec["held"]), ("preflight-failed", False))
        self.assertIn("keep-alive did NOT continue abcdef01: preflight failed", self.paused()["reason"])
        self.assertEqual(self.sent, [])

    def test_the_owner_holding_the_session_is_a_skip_not_a_failure(self):
        """Task-manager decision on D-234/D-235: Remote Control, an attached terminal, another live
        holder or a busy turn at a start is a normal skip (log + progress note), no alert, no pause."""
        for problem in (f"{ka.RC_HELD} thread (pid [7]); a take-over would fork ...",
                        f"{ka.OTHER_HELD} [8] (~/.claude/sessions, outside our tmux); ...",
                        "session is busy in another process (someone is using it)",
                        "held by an idle interactive process [9] outside tmux; a resume would FORK a copy"):
            ka.save_state({"handled": {}, "fires": {}})
            ka.preflight = lambda sid, p=problem: (False, [p], None)
            r, rec = self.start()
            self.assertEqual((rec["result"], rec["held"]), ("preflight-failed", True), problem)
            self.assertFalse(self.paused()["paused"], problem)
        self.assertEqual((self.alerts, self.sent), ([], []))
        self.assertIn("skipped: the owner holds the session", self.progress())
        self.assertFalse(ka.owner_holds(["host process info unavailable (OSError: x); not touching the session"]))
        self.assertFalse(ka.owner_holds([]))

    def test_an_unreadable_transcript_aborts_the_start(self):
        def boom(conn, sid, path=None):
            raise OSError("I/O error")
        old = ka.launch_cwd
        ka.launch_cwd = boom
        try:
            r, rec = self.start()
        finally:
            ka.launch_cwd = old
        self.assertEqual(rec["result"], "start-failed")
        self.assertIn("OSError: I/O error", rec["error"])
        self.assertEqual(self.sent, [])

    def test_a_failed_process_check_after_the_continue_pauses(self):
        def boom(sid):
            raise OSError("`claude agents` failed rc=1")
        ka.agent_entries = boom
        r, rec = self.start()
        self.assertEqual(rec["result"], "continued-in-place")
        self.assertIn("OSError", rec["env_error"])
        self.assertIn("process check after the continue of abcdef01 failed", self.paused()["reason"])

    def test_paused_window_start_neither_reads_usage_nor_fires(self):
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": "owner looks"}, actor="cli", via="cli")
        finally:
            conn.close()
        ka.fresh_usage = lambda now, force=False: self.fail("no /usage call while paused")
        d = ka.window_start_pass(SID, NIGHT + timedelta(days=1, seconds=40), types.SimpleNamespace(arm=True, now=False))
        self.assertFalse(d["go"])
        self.assertIn("PAUSED: automation is paused (owner looks)", d["reason"])
        self.assertEqual(self.sent, [])
        self.assertIn("tasks.py automation resume", self.progress())


    def test_paused_last_stretch_slot_waits_without_reading_usage(self):
        conn = store.connect()
        try:
            actions.perform(conn, "automation.set", {"paused": True, "reason": "owner looks"}, actor="cli", via="cli")
        finally:
            conn.close()
        wr = datetime(2026, 10, 8, 15, 0, tzinfo=UTC)
        self.usage["weekly"] = {"percent": 90.0, "resets_at": wr}
        ka.fresh_usage = lambda now, force=False: self.fail("no /usage call while paused")
        old = ka.last_mile_hours
        ka.last_mile_hours = lambda pct, r=None, n=None: 10
        try:
            now = wr - timedelta(hours=7)
            self.assertEqual(ka.last_mile_pass(SID, now, {"handled": {}}, Armed()), now + ka.LAST_MILE_RECHECK)
        finally:
            ka.last_mile_hours = old
        self.assertEqual(self.sent, [])


class KaResumeFailures(unittest.TestCase):
    """ka_resume.sh: a tmux call that fails exits 1 (the keep-alive sees it), never a silent
    "sent-keys" / "started" with exit 0 (D-234/D-235). A stub tmux on PATH; nothing real runs."""
    def run_script(self, fail_on, tmux_args=("--tmux", "afc-abcdef01"), extra=()):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            tmux = os.path.join(d, "tmux")
            with open(tmux, "w") as fh:
                fh.write("#!/bin/sh\n"
                         f'echo "$*" >> {d}/tmux.calls\n'
                         f'case "$1" in has-session) exit {0 if fail_on.startswith("send") else 1};; esac\n'
                         f'case "$1 $*" in *{fail_on}*) exit 1;; esac\nexit 0\n')
            os.chmod(tmux, 0o755)
            env = dict(os.environ, PATH=d + ":" + os.environ["PATH"], HOME=d, KA_TRUST_ROOT=d)
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ka_resume.sh")
            r = subprocess.run(["bash", script, "--session", SID, *tmux_args, "--message", "go", "--model", "haiku", "--cwd", d, *extra],
                               env=env, capture_output=True, text=True, timeout=60)
            calls = os.path.join(d, "tmux.calls")
            self.tmux_calls = open(calls).read().splitlines() if os.path.exists(calls) else []
            return r

    def test_send_keys_failure_exits_1(self):
        r = self.run_script("send-keys")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("send-keys to afc-abcdef01 failed", r.stderr)
        self.assertNotIn("sent-keys", r.stdout)

    def test_the_tmux_name_is_the_callers(self):
        """3b S2: --tmux names the session (readable afc-... or today's ka-<id8>); missing or
        anything else (a path, uppercase, a space, over 40 characters) exits 2, before any tmux call."""
        r = self.run_script("send-keys-ok", tmux_args=("--tmux", "afc-afclaude-task-manager"))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "sent-keys afc-afclaude-task-manager"))
        self.assertIn("has-session -t =afc-afclaude-task-manager", self.tmux_calls)
        for bad in ((), ("--tmux", "../../x"), ("--tmux", "afc-Upper"), ("--tmux", "afc-a b"),
                    ("--tmux", "afc-" + "x" * 37), ("--tmux", "ka-abcdef0"), ("--tmux", "")):
            r = self.run_script("send-keys-ok", tmux_args=bad)
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("need --tmux", r.stderr)
            self.assertEqual(self.tmux_calls, [], bad)

    def test_new_session_never_types_into_a_running_one(self):
        r = self.run_script("send-keys-ok", tmux_args=("--tmux", "afc-review"), extra=("--new",))
        self.assertEqual(r.returncode, 1)
        self.assertIn("tmux session afc-review already exists", r.stderr)
        self.assertFalse(any(c.startswith("send-keys") for c in self.tmux_calls), self.tmux_calls)


class FireFailures(unittest.TestCase):
    """keepalive.fire: a take-over whose holder does not exit, a bg worker that does not stop, and
    `claude agents` failing raise instead of resuming into a fork (D-234/D-235)."""
    def setUp(self):
        testenv.tmux_row(SID)                                            # its stored tmux name (3b S2)
        self.old = {n: getattr(ka, n) for n in ("pid_alive", "TAKE_OVER_WAIT")}
        self.old_host = {n: getattr(ka.host, n) for n in ("kill_claude", "run_on_host")}
        self.runs = []
        ka.host.run_on_host = lambda argv, **k: self.runs.append(argv) or types.SimpleNamespace(
            returncode=self.rc, stdout="[]", stderr="nope")
        ka.host.kill_claude = lambda pid: True
        self.rc = 0

    def tearDown(self):
        for n, v in self.old.items():
            setattr(ka, n, v)
        for n, v in self.old_host.items():
            setattr(ka.host, n, v)

    def test_take_over_holder_still_alive_raises(self):
        ka.pid_alive = lambda pid: True
        ka.TAKE_OVER_WAIT = 0
        with self.assertRaisesRegex(RuntimeError, r"pid\(s\) \[42\] still alive"):
            ka.fire(SID, "/tmp", "go", "take-over:42", driver="auto", prompt="test")
        self.assertEqual(self.runs, [])                                      # never resumed

    def test_bg_stop_failure_raises(self):
        self.rc = 1
        with self.assertRaisesRegex(RuntimeError, "claude stop abcdef01. failed rc=1"):
            ka.fire(SID, "/tmp", "go", "stop-bg-then-resume", driver="auto", prompt="test")
        self.assertEqual(len(self.runs), 1)                                  # only the stop, no resume

    def test_a_failed_usage_cache_read_raises_in_the_decision_paths(self):
        old = ka.CLAUDE_JSON
        ka.CLAUDE_JSON = "/nonexistent/claude.json"
        try:
            self.assertIsNone(ka.read_usage_cache())                        # the read-only views
            with self.assertRaises(OSError):
                ka.usage_cache_checked()                                    # the runners' decisions
            with self.assertRaises(OSError):
                ka.last_mile_pass(SID, datetime.now(UTC), {"handled": {}}, Armed())
        finally:
            ka.CLAUDE_JSON = old

    def test_agent_entries_failure_raises(self):
        self.rc = 1
        with self.assertRaisesRegex(OSError, "claude agents. failed rc=1"):
            ka.agent_entries(SID)
        self.rc = 0
        self.assertEqual(ka.agent_entries(SID), [])
        ka.host.run_on_host = lambda argv, **k: types.SimpleNamespace(returncode=0, stdout="not json", stderr="")
        with self.assertRaises(ValueError):
            ka.agent_entries(SID)


class ResetText(unittest.TestCase):
    """compact_resume.md's {compaction} (D-328): cleared after a hand-off, its time and the context before."""
    def test_what_the_clear_gave(self):
        done = "2026-11-02T15:33:09.033Z"
        self.assertEqual(ka.reset_text({"done_at": done, "pre_tokens": 229_463}),
                         "cleared after a hand-off (done at 16:33 CET, context 229k before it, a new one after it "
                         "(this message starts it))")
        self.assertEqual(ka.reset_text({"done_at": done, "pre_tokens": None}), "cleared after a hand-off (done at 16:33 CET)")
        self.assertEqual(ka.reset_text(None), "cleared after a hand-off")


class SessionChain(unittest.TestCase):
    def test_links_are_never_pruned(self):
        """Fix round S-A: a long chain stays whole (the MCP server keeps the first id)."""
        st = {}
        ids = [f"s{i:03d}" for i in range(80)]
        with mock.patch.object(ka, "load_state", return_value=st), mock.patch.object(ka, "save_state", return_value=True):
            for a, b in zip(ids, ids[1:]):
                ka.store_clear_link(a, b, f"2026-11-0{1 + int(a[1:]) // 20}T00:00:{int(a[1:]) % 60:02d}Z")
        self.assertEqual(len(st["cleared"]), 79)
        self.assertEqual(ka.current_session(ids[0], st), ids[-1])
        self.assertEqual(ka.session_chain(ids[-1], st), ids[::-1])
        self.assertIn("was cleared into s079", ka.cleared_refusal(ids[0], st))

    def test_chain_and_successors(self):
        st = {"cleared": {"a": {"to": "b"}, "b": {"to": "c"}, "x": {"to": "x"}}}
        self.assertEqual(ka.session_chain("c", st), ["c", "b", "a"])
        self.assertEqual(ka.session_successors("a", st), ["a", "b", "c"])
        self.assertEqual(ka.session_chain("x", st), ["x"])           # a self-link never loops

    def test_current_session_and_the_guard(self):
        """Review B1: the resolver, and preflight/fire refuse a pre-/clear id (D-234)."""
        st = {"cleared": {"a": {"to": "b"}, "b": {"to": "c"}}}
        self.assertEqual((ka.current_session("a", st), ka.current_session("c", st)), ("c", "c"))
        self.assertEqual(ka.cleared_refusal("a", st), "a was cleared into c; not resumed")
        self.assertIsNone(ka.cleared_refusal("c", st))
        with mock.patch.object(ka, "load_state", return_value=st), mock.patch.object(ka, "_preflight") as pf, \
                mock.patch.object(ka, "record_typed") as rec, mock.patch.object(ka.host, "run_on_host") as run:
            self.assertEqual(ka.preflight("b"), (False, ["b was cleared into c; not resumed"], None))
            with self.assertRaisesRegex(RuntimeError, "cleared into c; not resumed"):
                ka.fire("a", "/w", "go", "send-keys", driver="auto", prompt="x")
            pf.assert_not_called()
            rec.assert_not_called()
            run.assert_not_called()

    def test_a_start_that_waited_on_the_clear_starts_the_new_id(self):
        """Review B1: _start_session re-resolves the id after the compaction lock, and re-checks the pause."""
        st = {"handled": {}, "cleared": {}}
        stall = {"uuid": "k"}
        chain = {"cleared": {"old": {"to": "new"}}}
        with mock.patch.object(ka, "session_lock", return_value="L") as lk, mock.patch.object(ka, "release_lock"), \
                mock.patch.object(ka, "load_state", return_value=chain), \
                mock.patch.object(ka, "_preflight", return_value=(True, [], "send-keys")) as pf, \
                mock.patch.object(ka, "automation_paused", return_value=False), \
                mock.patch.object(ka, "_fire_start", return_value=None) as fs:
            ka._start_session("old", (True, [], "send-keys"), stall, "r", st, None, "k", "n")
        self.assertEqual([c.args[0] for c in lk.call_args_list], ["old", "new"])
        pf.assert_called_once_with("new", None)
        self.assertEqual(fs.call_args.args[0], "new")
        with mock.patch.object(ka, "session_lock", return_value="L"), mock.patch.object(ka, "release_lock"), \
                mock.patch.object(ka, "load_state", return_value={}), \
                mock.patch.object(ka, "automation_paused", return_value=True), \
                mock.patch.object(ka, "_fire_start") as fs:
            self.assertEqual(ka._start_session("old", (True, [], "send-keys"), stall, "r", st, None, "k", "n"), "paused")
        fs.assert_not_called()
        # a run-now fires although automation is paused (D-282), after the lock as before it
        with mock.patch.object(ka, "session_lock", return_value="L"), mock.patch.object(ka, "release_lock"), \
                mock.patch.object(ka, "load_state", return_value={}), \
                mock.patch.object(ka, "automation_paused", return_value=True) as paused, \
                mock.patch.object(ka, "_fire_start", return_value=None) as fs:
            self.assertIsNone(ka._start_session("old", (True, [], "send-keys"), dict(stall, run_now=True), "r", st,
                                                None, "k", "n"))
        paused.assert_not_called()
        self.assertEqual(fs.call_args.args[0], "old")


if __name__ == "__main__":
    unittest.main()
