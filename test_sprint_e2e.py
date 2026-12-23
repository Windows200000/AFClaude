#!/usr/bin/env python3
"""End-to-end test of sprint mode (docs/sprint_plan.md §3, S4): the real runner loop (runner.Runner) starts its real
child processes (runner_jobs.py's main, the real keep-alive) on a temp DB. Fake is only what lies outside AFClaude: the
clock, and every call to the host (tmux, ka_resume.sh, `claude -p /usage`), answered by a fake session that types into
a transcript. This file is also the children's script: with $SPRINT_E2E_WORLD set it runs one job in that world.
No claude, no tmux, no live DB."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
UTC = timezone.utc
MIN = timedelta(minutes=1)
WORLD = "SPRINT_E2E_WORLD"                  # the world's file: the children's clock, meters and session
BOX = "╭" + "─" * 78 + "╮\n│ > " + " " * 74 + "│\n╰" + "─" * 78 + "╯\n  ? for shortcuts\n"


def entry(path, t, kind, text="ok"):
    """One transcript line: assistant (a model request) or user."""
    ts = t.astimezone(UTC).isoformat().replace("+00:00", "Z")
    e = {"timestamp": ts, "uuid": f"u-{kind}-{ts}", "isSidechain": False, "sessionId": os.path.basename(path)[:-6],
         "cwd": os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(path))), "alpha")}
    if kind == "user":
        e.update(type="user", message={"role": "user", "content": text})
    else:
        e.update(type="assistant", requestId=f"r-{ts}", isApiErrorMessage=False, message={
            "id": f"m-{ts}", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 2, "output_tokens": 5, "cache_read_input_tokens": 90000,
                      "cache_creation_input_tokens": 100}})
    with open(path, "a") as f:
        f.write(json.dumps(e) + "\n")
    os.utime(path, (t.timestamp(), t.timestamp()))


def child():
    """One child of the runner: runner_jobs.main in the world of $SPRINT_E2E_WORLD."""
    path = os.environ[WORLD]
    with open(path) as fh:
        w = json.load(fh)
    clock = [datetime.fromisoformat(w["now"])]
    import datetime as dt
    real = dt.datetime

    class Meta(type):
        def __instancecheck__(cls, x):
            return isinstance(x, real)

    class Clock(real, metaclass=Meta):
        @classmethod
        def now(cls, tz=None):
            clock[0] += timedelta(microseconds=100)
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)
    dt.datetime = Clock
    time.time = lambda: Clock.now(UTC).timestamp()

    def sleep(s):
        clock[0] += timedelta(seconds=s)
    time.sleep = sleep
    import host
    import notify
    import store
    notify.push = lambda text: "test: push not sent"
    store.NOTIFY = lambda subject, body="": "test: not sent"

    def seen(what, **k):
        with open(w["log"], "a") as f:
            f.write(json.dumps({"at": clock[0].isoformat(), "what": what, **k}) + "\n")

    def on_host(cmd, **k):
        cmd = [str(c) for c in cmd]
        out = ""
        if cmd[0] == "tmux" and cmd[1] == "list-panes":
            out = "4242\n"
        elif cmd[0] == "tmux" and cmd[1] == "capture-pane":
            out = BOX
        elif cmd[0] == "tmux" and cmd[1] in ("has-session", "list-clients"):
            pass
        elif cmd[:2] == ["claude", "agents"]:
            out = "[]"
        elif cmd[0] == "claude" and cmd[-1] == "/usage":
            seen("usage")
            meter(w, clock[0])
        elif os.path.basename(cmd[0]) == "ka_resume.sh":
            text = cmd[cmd.index("--message") + 1]
            seen("typed", text=text)
            entry(w["transcript"], clock[0], "user", text)
            clock[0] += timedelta(seconds=5)
            entry(w["transcript"], clock[0], "assistant")
        else:
            seen("unexpected", cmd=cmd[:6])
            return types.SimpleNamespace(returncode=1, stdout="", stderr="unexpected in the test")
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    host.run_on_host = on_host

    def refuse(event, args):
        if event in ("subprocess.Popen", "os.kill", "os.killpg"):
            seen("unexpected", cmd=[event, str(args)[:200]])
            raise PermissionError(f"no {event} in this test")
    sys.addaudithook(refuse)
    import actions
    actions.SPRINT_READY = True
    import keepalive
    import runner_jobs
    keepalive.CLAUDE_JSON = w["claude_json"]
    try:
        return runner_jobs.main()
    finally:
        with open(path) as fh:
            w = json.load(fh)
        with open(path, "w") as fh:
            json.dump(dict(w, now=max(clock[0], datetime.fromisoformat(w["now"])).isoformat()), fh)


def meter(w, now):
    """`claude -p /usage`: the live meters into the usage cache of the fake ~/.claude.json."""
    limits = [{"kind": k, "percent": w[p], "resets_at": w[r]} for k, p, r in
              (("session", "session", "reset"), ("weekly_all", "week", "week_reset"))]
    with open(w["claude_json"], "w") as fh:
        json.dump({"cachedUsageUtilization": {"fetchedAtMs": now.timestamp() * 1000, "utilization": {"limits": limits}}}, fh)


if __name__ == "__main__" and os.environ.get(WORLD):
    sys.exit(child())

import unittest  # noqa: E402  (after the child: runner_state.guard_tests refuses it in a runner's process)
from unittest import mock  # noqa: E402
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import failstop  # noqa: E402
import keepalive as ka  # noqa: E402
import runner  # noqa: E402
import runner_state  # noqa: E402
import store  # noqa: E402
import workroot  # noqa: E402
import test_runner  # noqa: E402  (its schedule)

SID = "5b5b5b5b-0000-4000-8000-0000000000e2"
T0 = datetime(2026, 12, 22, 4, 0, tzinfo=UTC)
RESET = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
WEEK = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
OWNS = frozenset({"watch", "sprint", "fillup", "last_stretch", "deferred_start"})      # what may type or start a run


class EndToEnd(unittest.TestCase):
    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(testenv.unpause)
        testenv.clear_watch()
        self.addCleanup(testenv.clear_watch)
        d = tempfile.TemporaryDirectory(prefix="afclaude-sprint-e2e-")
        self.addCleanup(d.cleanup)
        self.dir = os.path.realpath(d.name)
        proj = os.path.join(self.dir, "alpha")
        os.makedirs(os.path.join(self.dir, "projects", "alpha"))
        os.makedirs(os.path.join(self.dir, "sessions"))
        os.makedirs(proj)
        testenv.managed_project("alpha", SID, path=proj)
        testenv.tmux_row(SID)
        testenv.set_setting("sprint_keepwarm_min", 50)
        conn = store.connect()             # the children launch by the real rules: a chosen root, no testenv plan
        for k, v in (("working_root", self.dir), ("working_root_origin", workroot.ORIGIN_LEGACY),
                     ("claude_config_mode", workroot.MODE_SHARED)):
            store.put_setting(conn, k, v)
        conn.commit()
        conn.close()
        self.now, self.fails, self.children = T0, [], []
        self.world = os.path.join(self.dir, "world.json")
        self.transcript = os.path.join(self.dir, "projects", "alpha", f"{SID}.jsonl")
        self.log = os.path.join(self.dir, "seen.jsonl")
        self.w = {"now": T0.isoformat(), "session": 20.0, "week": 60.0, "reset": RESET.isoformat(),
                  "week_reset": WEEK.isoformat(), "transcript": self.transcript, "log": self.log,
                  "claude_json": os.path.join(self.dir, "claude.json")}
        self.save()
        meter(self.w, T0)
        self.work(T0 - 10 * MIN)
        env = {WORLD: self.world, "KEEPALIVE_PROJECTS_DIR": os.path.join(self.dir, "projects"),
               "KEEPALIVE_SESSIONS_DIR": os.path.join(self.dir, "sessions")}
        for m in (mock.patch.dict(os.environ, env), mock.patch.object(actions, "SPRINT_READY", True),
                  mock.patch.object(runner, "RUNNER_JOBS", os.path.abspath(__file__)),
                  mock.patch.object(ka, "STATE_FILE", runner_state.live_path("keepalive")),   # the children's: this DB
                  mock.patch.object(ka, "PROJECTS_DIR", env["KEEPALIVE_PROJECTS_DIR"]),
                  mock.patch.object(ka, "CLAUDE_JSON", self.w["claude_json"])):
            m.start()
            self.addCleanup(m.stop)

    def save(self, **k):
        self.w.update(k, now=self.now.isoformat())
        with open(self.world, "w") as fh:
            json.dump(self.w, fh)

    def work(self, t):
        entry(self.transcript, t, "assistant")

    def seen(self, what):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return [e for e in map(json.loads, fh) if e["what"] == what]

    def typed(self):
        return [e["text"] for e in self.seen("typed")]

    def row(self):
        conn = store.connect()
        try:
            return dict(conn.execute("SELECT * FROM sprints ORDER BY id DESC LIMIT 1").fetchone())
        finally:
            conn.close()

    def boot(self, conn):
        case = self

        class Children(runner.SubprocessSpawner):
            async def run(self, argv, timeout_s, on_pid):
                case.save()
                out = await super().run(argv, timeout_s, on_pid)
                case.children.append((argv[3], out.returncode, out.stderr[-1500:]))
                with open(case.world) as fh:
                    case.now = max(case.now, datetime.fromisoformat(json.load(fh)["now"]))
                return out
        r = runner.Runner(conn, owns=OWNS, clock=lambda: self.now, log_fn=lambda *a: None,
                          fail=lambda *a, **k: self.fails.append(a), schedule_cfg=test_runner.CFG, supervise={},
                          spawner=Children(), sock=os.path.join(self.dir, "r.sock"))
        r.boot()
        return r

    async def drive(self, r, until, step=10 * MIN):
        """The runner's loop up to `until`; between two passes the clock jumps to the sprint's next act, at most `step`."""
        while self.now < until:
            for due in r.plan(self.now):
                r.start(due, self.now)
                while r.tasks:
                    await asyncio.gather(*r.tasks.values())
            self.assertEqual([c for c in self.children if c[1] != 0], [])
            self.assertEqual((self.fails, self.seen("unexpected")), ([], []))
            act = (ka.load_watch().get("acts") or {}).get(ka.act_name("sprint", SID))
            ahead = ka.parse_ts(act["at"]) if act else self.now + 2 * MIN
            self.now = min(max(ahead, self.now + MIN), self.now + step, until)

    def test_start_keep_warm_resume_week_full_extra_reset_end(self):
        conn = store.connect()
        self.addCleanup(conn.close)
        asyncio.run(self.scenario(conn))

    async def scenario(self, conn):
        sprint = actions.perform(conn, "sprint.start", {"project": "alpha", "mode": "extra-reset"}, actor="owner", via="cli")
        store.update_sprint(conn, sprint["id"], started_at=T0.isoformat(), weekly_reset_at=WEEK.isoformat())
        conn.commit()
        r = self.boot(conn)
        told = []

        def new(n, *words):
            """`n` more messages were typed since; the last one has these words."""
            texts = self.typed()
            self.assertEqual(len(texts) - len(told), n, texts[len(told):])
            told[:] = texts
            for word in words:
                self.assertIn(word, texts[-1])
        # the start, then a keep-warm message 50 min after the last request
        await self.drive(r, T0 + 6 * MIN)
        new(1, "[keep-alive]", f"Sprint #{sprint['id']}")
        self.save(session=93.0)
        await self.drive(r, T0 + 60 * MIN)
        new(1, "keep")
        # idle at its stop: no other start, warm until the reset, then the resume; the runner restarts in between
        actions.runner_state_put(conn, {"clean_exit": True}, actor="runner", via="runner")
        r = self.boot(conn)
        while self.now < RESET - 50 * MIN:
            self.work(self.now)
            await self.drive(r, self.now + 40 * MIN, 20 * MIN)
        told[:] = self.typed()
        self.work(RESET - 30 * MIN)
        self.now = RESET
        self.save(session=0.0, reset=(RESET + 300 * MIN).isoformat())
        await self.drive(r, RESET + 4 * MIN)
        new(1, "the session window was reset")
        # the week is full: the message, then readings that type nothing
        self.work(self.now)
        self.save(week=99.5, session=40.0)
        meter(self.w, self.now)
        await self.drive(r, self.now + 6 * MIN, MIN)
        self.assertEqual(self.row()["status"], "waiting_extra_reset")
        new(1, "week is full")
        n = len(self.seen("usage"))
        await self.drive(r, self.now + 15 * MIN)
        new(0)
        self.assertGreater(len(self.seen("usage")), n)
        self.assertIsNotNone(ka.run_active(SID, self.now))
        # the owner uses the extra reset: seen by a reading, resumed at once
        self.save(week=1.0, session=0.0, reset=(self.now + 300 * MIN).isoformat(),
                  week_reset=(WEEK + timedelta(days=3)).isoformat())
        await self.drive(r, self.now + 9 * MIN, MIN)
        self.assertEqual(self.row()["status"], "open")
        new(1, "the owner's extra reset")
        # full again: the row ends first, its end message is typed after it
        self.work(self.now)
        self.save(week=99.5, session=60.0)
        meter(self.w, self.now)
        await self.drive(r, self.now + 6 * MIN, MIN)
        row = self.row()
        self.assertEqual(row["status"], "ended")
        new(1, "sprint")
        self.assertGreaterEqual(datetime.fromisoformat(self.seen("typed")[-1]["at"]), ka.parse_ts(row["ended_at"]))
        # what the session does now is no run and nothing is typed for the sprint any more
        self.assertEqual(ka.load_state()["run_stops"], {ka.parse_ts(row["ended_at"]).isoformat(): SID})
        self.assertEqual(ka.load_watch().get("sprint") or {}, {})
        self.work(self.now)
        await self.drive(r, self.now + 10 * MIN)
        new(0)
        self.assertIsNone(ka.run_active(SID, self.now))
        self.assertFalse(failstop.paused(session=SID)["paused"])
        self.assertEqual({c[0] for c in self.children} & {"watch", "sprint"}, {"watch", "sprint"})


if __name__ == "__main__":
    unittest.main()
