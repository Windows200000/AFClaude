#!/usr/bin/env python3
"""Offline tests for memory_watch.py (D-659, D-663, D-667; docs/memory_protection_plan.md, stage 3): the runner's look at the
memory guard. No process is started or signalled: the bridge and tmux are fakes, the data folder is a temp one."""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
import memory_guard  # noqa: E402
import memory_watch as mw  # noqa: E402
import owner_text  # noqa: E402
import runner_jobs  # noqa: E402
import runner_state  # noqa: E402
import store  # noqa: E402
import test_memory_guard as guard_tests  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "docker", "host-kit"))
import afclaude_host  # noqa: E402

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
SID = "abcdef01-0000-4000-8000-0000000000aa"
RAM = 24 * 1024
MINUTE = timedelta(minutes=1)


def stamp(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Watch(unittest.TestCase):
    def setUp(self) -> None:
        testenv.unpause()
        self.addCleanup(testenv.unpause)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        for sql in ("DELETE FROM notices", "DELETE FROM driven_sessions", "DELETE FROM host_checks",
                    f"DELETE FROM runner_state WHERE component='{mw.COMPONENT}'", "DELETE FROM settings WHERE key LIKE 'memory_%'"):
            self.conn.execute(sql)
        self.conn.commit()
        self.data = runner_state.data_dir()
        for name in os.listdir(self.data):
            if name.startswith(("memory_guard", "elsewhere")):
                os.unlink(os.path.join(self.data, name))
        self.now, self.kit = NOW, "16"
        self.alive, self.asked, self.ensured = True, 0, 0
        self.answer = (0, "memory guard started")
        self.alerts: List[str] = []
        self.serial = 0
        self.guard_writes = True
        for p in (mock.patch.object(mw.host, "has_guard_kit", self.has_guard_kit), mock.patch.object(mw.host, "run_on_host", self.bridge),
                  mock.patch.object(mw.driven, "tmux_alive", lambda name: self.alive), mock.patch.object(mw.host, "in_container", lambda: False),
                  mock.patch.object(failstop, "_notify", lambda subject, body: self.alerts.append(subject)),
                  mock.patch.object(failstop, "_stderr_log", lambda line: None),
                  mock.patch.object(actions, "host_ram_mb", lambda *a: RAM)):
            p.start()
            self.addCleanup(p.stop)

    def has_guard_kit(self, timeout: int = 30) -> bool:
        self.asked += 1
        if self.kit == "down":
            raise host.HostKitError("the bridge is down")
        return int(self.kit) >= host.GUARD_KIT

    def bridge(self, argv: List[str], timeout: Optional[int] = None) -> Any:
        self.assertEqual(argv, ["guard-ensure"])
        self.ensured += 1
        if self.answer[0] == 0 and self.guard_writes:
            self.beat(self.now)
        return mock.Mock(returncode=self.answer[0], stdout="", stderr=self.answer[1] + "\n" if self.answer[1] else "")

    def session(self, config_dir: Optional[str] = "/srv/w/.claude-afclaude") -> None:
        testenv.tmux_row(SID, "afc-t")
        self.conn.execute("UPDATE driven_sessions SET config_dir=?, ended_at=NULL WHERE session_id=?", (config_dir, SID))
        self.conn.commit()

    def recorded(self, version: str) -> None:
        actions.hostcheck_put(self.conn, [{"name": "kit", "status": "ok", "detail": "", "fix": "", "duration_ms": 1, "kit_version": version,
                                           "blocking": True}], actor="runner:host_check", via="runner")

    def beat(self, at: datetime, **more: Any) -> None:
        self.write(mw.BEAT_FILE, json.dumps({"at": stamp(at), "pid": 1, "dry_run": False, "limits_error": "", "sessions": [], **more}))

    def write(self, name: str, text: str, mode: str = "w") -> None:
        with open(os.path.join(self.data, name), mode, encoding="utf-8") as fh:
            fh.write(text)

    def event(self, kind: str = "ended", at: Optional[datetime] = None, **more: Any) -> Dict[str, Any]:
        self.serial += 1
        base: Dict[str, Any] = {"id": f"7-{self.serial}", "at": stamp(at or self.now), "kind": kind}
        if kind == "ended":
            base.update(limit="session", allowed_mb=6144, measured_mb=6400, session_pid=100, session_cwd="/srv/p", pid=5, program="python3",
                        size_mb=6349, processes=3)
        base.update(more)
        self.write(mw.EVENTS_FILE, json.dumps(base) + "\n", "a")
        return base

    def look(self, after: timedelta = timedelta(0)) -> Any:
        self.now += after
        with mock.patch.object(store, "_utcnow", lambda: self.now):
            return mw.look(self.conn, self.now)

    def paused(self) -> str:
        p = failstop.paused()
        return str(p["reason"]) if p["paused"] else ""

    def notices(self) -> List[Any]:
        return [(r["title"], r["text"]) for r in self.conn.execute("SELECT title, text FROM notices ORDER BY id")]


class Heartbeat(Watch):
    def test_a_fresh_one_asks_nobody(self) -> None:
        self.session()
        self.beat(NOW - timedelta(seconds=59))
        line, failures = self.look()
        self.assertEqual((failures, self.asked, self.ensured, self.paused()), ({}, 0, 0, ""), line)

    def test_an_old_one_without_a_session_is_fine(self) -> None:
        self.beat(NOW - timedelta(days=1))
        self.assertEqual(self.look()[1], {})
        self.session()
        self.alive = False
        self.assertEqual((self.look()[1], self.ensured, self.paused()), ({}, 0, ""))

    def test_a_session_in_the_default_folder_is_not_covered(self) -> None:
        for folder in (None, "default"):
            self.session(folder)
            self.assertEqual((self.look()[1], self.ensured), ({}, 0))

    def test_an_old_one_is_brought_back_once_without_a_pause(self) -> None:
        self.session()
        self.beat(NOW - timedelta(seconds=61))
        line, failures = self.look()
        self.assertEqual((failures, self.ensured, self.paused(), self.alerts), ({}, 1, "", []))
        self.assertIn("the guard was gone", line)

    def test_one_that_cannot_be_started_pauses_and_alerts_once(self) -> None:
        self.session()
        self.beat(NOW - timedelta(seconds=61))
        self.answer = (1, "the memory guard does not run: its test run ended with exit code 1")
        self.assertIn("its test run ended", self.look()[1][mw.NOT_RUNNING])
        self.assertIn(mw.NOT_RUNNING, self.paused())
        self.assertEqual(self.alerts, ["AFClaude STOPPED: " + mw.NOT_RUNNING])
        self.look(MINUTE)
        self.assertEqual((self.ensured, len(self.alerts)), (1, 1))          # paused: the next try waits
        self.look(mw.RETRY)
        self.assertEqual((self.ensured, len(self.alerts)), (2, 1))
        testenv.unpause()                                                   # the pause was lifted: tried at once, and the cause is gone
        self.answer = (0, "memory guard started")
        self.assertEqual((self.look(MINUTE)[1], self.ensured, self.paused()), ({}, 3, ""))

    def test_none_at_all_a_stopped_one_garbage_and_a_dry_run_count_as_none(self) -> None:
        self.session()
        self.answer = (1, "no")
        for text in (None, "{", "[]", json.dumps({"at": stamp(NOW), "stopped": True}), json.dumps({"at": stamp(NOW), "dry_run": True}),
                     json.dumps({"at": stamp(NOW + timedelta(hours=1))}), json.dumps({"at": "2026-12-31T12:00:00"})):
            with self.subTest(text):
                testenv.unpause()
                if text is not None:
                    self.write(mw.BEAT_FILE, text)
                self.assertIn(mw.NOT_RUNNING, self.look()[1])

    def test_one_that_comes_back_twice_in_an_hour_pauses(self) -> None:
        self.session()
        self.look()
        self.assertIn(mw.KEEPS_STOPPING, self.look(timedelta(minutes=50))[1])
        self.assertIn(mw.KEEPS_STOPPING, self.paused())
        testenv.unpause()
        self.assertEqual(self.look(timedelta(hours=2))[1], {})

    def test_a_hanging_bridge_pauses(self) -> None:
        self.session()
        self.recorded("16")
        with mock.patch.object(mw.host, "run_on_host", side_effect=subprocess.TimeoutExpired("ssh", 120)):
            self.assertIn("TimeoutExpired", self.look()[1][mw.LOOK_FAILED])
        self.assertIn(mw.LOOK_FAILED, self.paused())

    def test_a_guard_that_reports_in_another_folder_is_a_guard(self) -> None:
        self.session()
        self.answer, self.guard_writes = (0, ""), False
        line, failures = self.look()
        self.assertEqual(failures, {})
        self.assertIn("another install", line)

    def test_limits_it_cannot_use_pause(self) -> None:
        self.beat(NOW, limits_error="limits not taken over")
        self.assertIn(mw.GUARD_ERROR, self.look()[1])


class OldKit(Watch):
    def test_nothing_pauses_and_the_bridge_is_not_asked(self) -> None:
        self.session()
        self.recorded("15")
        self.kit = "15"
        self.event("error", what="x")
        self.write(mw.EVENTS_FILE, "{broken\n", "a")
        line, failures = self.look()
        self.assertEqual((failures, self.asked, self.ensured, self.paused(), self.alerts), ({}, 0, 0, "", []))
        self.assertIn("waits for the kit install", line)

    def test_a_heartbeat_file_makes_it_ask_the_kit(self) -> None:
        self.session()
        self.recorded("15")
        self.beat(NOW - timedelta(hours=1))
        self.kit = "15"
        self.assertEqual((self.look()[1], self.asked, self.ensured), ({}, 1, 0))
        self.kit, self.answer = "16", (1, "no")
        self.assertIn(mw.NOT_RUNNING, self.look()[1])

    def test_a_bridge_that_is_down_counts_only_when_the_guard_was_there(self) -> None:
        self.session()
        self.kit = "down"
        with mock.patch("sys.stderr"):
            self.assertEqual((self.look()[1], self.paused()), ({}, ""))
        self.recorded("16")
        self.assertIn(mw.LOOK_FAILED, self.look()[1])
        self.assertIn(mw.LOOK_FAILED, self.paused())


class Events(Watch):
    def setUp(self) -> None:
        super().setUp()
        self.beat(NOW + timedelta(seconds=30))

    def keep(self) -> None:
        self.beat(self.now + timedelta(seconds=30))

    def test_one_notice_per_event_in_plain_words_and_no_pause(self) -> None:
        self.event()
        self.look()
        self.look()
        self.assertEqual(self.notices(), [(mw.TITLE_MEMORY,
                         'AFClaude ended the program "python3" in one of its Claude sessions: it had grown to 6.2 GB. The commands of one Claude session '
                         "may use 6 GB together, so that the server keeps answering. The work goes on.")])
        self.assertEqual((self.paused(), self.alerts), ("", []))

    def test_every_limit_has_its_words_and_names_the_project(self) -> None:
        with mock.patch.object(store, "get_project", lambda conn, ref, nearest=True: {"name": "my_app"}):
            self.event(limit="total", allowed_mb=12288, program="a", session_pid=1)
            self.event(limit="floor", allowed_mb=3072, measured_mb=2150, size_mb=700, program="b", session_pid=2)
            self.event(limit="procs", program="c", allowed=500, measured=812, session_pid=3)
            self.assertEqual(self.look()[1], {})
        texts = [text for _, text in self.notices()]
        self.assertIn("The commands of all Claude sessions of AFClaude may use 12 GB together", texts[0])
        self.assertIn("in the project my app: it had grown to 700 MB while the server had only 2.1 GB of memory left. AFClaude always keeps 3 GB free.",
                      texts[1])
        self.assertIn("812 processes were running in its session. One session may run 500", texts[2])
        self.assertEqual(self.notices()[2][0], mw.TITLE_PROCS)

    def test_a_container_is_named_as_one_and_said_to_stay_off(self) -> None:
        """RF-168: docker starts a container it was told to kill again only by hand, whatever its restart policy."""
        self.event(program="postgres", container="ab12cd34ef56", container_name="shop_db", limit="session", allowed_mb=6144, size_mb=6300)
        self.event(program="postgres", session_pid=2)
        self.look()
        self.assertEqual(self.notices(), [
            (mw.TITLE_BOX, 'AFClaude ended the container "shop db" in one of its Claude sessions: it had grown to 6.2 GB. The commands of one Claude '
                           "session may use 6 GB together, so that the server keeps answering. The container stays off until somebody starts it again."),
            (mw.TITLE_MEMORY, mock.ANY)])
        for more, said in (({}, 'a container with the program "postgres"'), ({"program": "ab12cd34ef"}, "ended a container in")):
            title, text = mw.notice_for({"program": "postgres", "container": "x", "limit": "procs", "size_mb": 9, "measured": 900, "allowed": 500, **more}, None, 0)
            self.assertIn(said, text)
            self.assertEqual((title, actions.notice_unreadable(title, text)), (mw.TITLE_BOX_PROCS, []))

    def test_a_program_named_like_a_file_is_still_told(self) -> None:
        for program, said in (("run_tests.sh", '"run tests"'), ("ab12cd34ef", "ended a program in"), ("a`b\n<c>", '"a b c"'), ("", "ended a program in")):
            title, text = mw.notice_for({"program": program, "limit": "session", "size_mb": 2048, "allowed_mb": 1024}, None, 0)
            self.assertIn(said, text)
            self.assertEqual(actions.notice_unreadable(title, text), [])
        for title, text in ((mw.TITLE_MANY, mw.TEXT_MANY), (mw.TITLE_CONTAINER, mw.TEXT_CONTAINER.format(limit=" of 2 GB"))):
            self.assertEqual(actions.notice_unreadable(title, text), [])

    def test_a_loop_is_one_notice_and_the_next_day_says_how_often(self) -> None:
        for n in range(40):
            self.event(at=NOW + timedelta(seconds=n), session_pid=1000 + n)
        self.look()
        self.assertEqual(len(self.notices()), 1)
        self.now += timedelta(hours=25)
        self.keep()
        self.event()
        self.look()
        self.assertEqual(len(self.notices()), 2)
        self.assertIn("Since the last message about it, this happened 39 more times.", self.notices()[1][1])

    def test_many_different_ones_end_in_one_last_notice(self) -> None:
        for n in range(20):
            self.event(program=f"tool{chr(97 + n)}", session_pid=1000 + n)
        self.look()
        self.assertEqual(len(self.notices()), mw.NOTICES_MAX + 1)
        self.assertEqual(self.notices()[-1], (mw.TITLE_MANY, mw.TEXT_MANY))

    def test_the_same_session_three_times_in_an_hour_alerts_without_a_pause(self) -> None:
        for minutes in (0, 70, 100):
            self.event(at=NOW + timedelta(minutes=minutes))
        self.now += timedelta(minutes=101)
        self.keep()
        self.look()
        self.assertEqual(self.alerts, [])
        self.event()
        self.event()
        self.look()
        self.assertEqual((self.alerts, self.paused()), ([mw.KEEPS_HITTING], ""))

    def test_what_the_guard_could_not_do_pauses(self) -> None:
        self.event("not_ended", pid=5, program="x", why="still there 10 s after SIGKILL (state D)")
        self.event("error", what="Traceback: PermissionError")
        failures = self.look()[1]
        self.assertIn("still there", failures[mw.NOT_ENDED])
        self.assertIn("PermissionError", failures[mw.GUARD_ERROR])
        self.assertIn(mw.NOT_ENDED, self.paused())
        self.assertIn(mw.GUARD_ERROR, self.paused())
        testenv.unpause()
        self.assertEqual((self.look(MINUTE / 6)[1], self.paused()), ({}, ""))     # told once

    def test_no_command_to_end_only_alerts(self) -> None:
        for _ in range(3):
            self.event("no_victim", limit="floor", allowed_mb=3072, measured_mb=100)
        self.assertEqual((self.look()[1], self.alerts, self.paused()), ({}, [mw.NO_VICTIM], ""))

    def test_no_command_to_end_names_what_else_is_big(self) -> None:
        """RF-174."""
        self.event("no_victim", limit="floor", allowed_mb=3072, measured_mb=100, other_program="my_server.py", other_mb=9216, other_pid=600)
        self.look()
        (subject,) = self.alerts
        text = owner_text.matched(subject)
        assert text is not None
        self.assertEqual(text, 'The server is short of memory, and no command of AFClaude\'s is big enough to end for it. The program "my server" '
                               "uses the most: 9 GB.")
        self.assertEqual(actions.notice_unreadable("", text), [])
        self.assertEqual(owner_text.push_line(subject), "AFClaude: " + text)

    def test_a_command_that_may_be_the_owners_only_alerts(self) -> None:
        for _ in range(3):
            self.event("outside", size_mb=7000, pids=[5, 6])
        self.assertEqual((self.look()[1], self.alerts, self.paused()), ({}, [mw.OUTSIDE], ""))

    def test_broken_lines_pause_once_and_hide_nothing(self) -> None:
        self.write(mw.EVENTS_FILE, "{\n[1]\n" + json.dumps({"kind": "ended", "at": stamp(NOW)}) + "\n", "a")
        self.event()
        self.assertIn("3 line(s)", self.look()[1][mw.LOOK_FAILED])
        self.assertEqual(len(self.notices()), 1)
        testenv.unpause()
        self.assertEqual(self.look()[1], {})

    def test_the_file_that_moves_away_is_read_to_its_end(self) -> None:
        self.event(program="one")
        self.look()
        self.event(program="two")
        path = os.path.join(self.data, mw.EVENTS_FILE)
        os.replace(path, path + ".1")
        self.event(program="three")
        self.write(mw.EVENTS_FILE, '{"half', "a")
        self.look()
        self.assertEqual([t.split('"')[1] for _, t in self.notices()], ["one", "two", "three"])

    def test_more_than_one_look_reads(self) -> None:
        for n in range(6):
            self.event(program=f"tool{chr(97 + n)}", session_pid=n, at=NOW - timedelta(days=2) if n < 4 else NOW)
        path = os.path.join(self.data, mw.EVENTS_FILE)
        with mock.patch.object(mw, "READ_MAX", 700):
            self.look()
            os.replace(path, path + ".1")
            self.event(program="last", session_pid=9)
            for _ in range(5):
                self.look()
        self.assertEqual([t.split('"')[1] for _, t in self.notices()], ["toole", "toolf", "last"])

    def test_a_link_in_the_shared_folder_is_not_followed(self) -> None:
        self.write("elsewhere.txt", "{}\n")
        os.symlink(os.path.join(self.data, "elsewhere.txt"), os.path.join(self.data, mw.EVENTS_FILE))
        self.assertIn(mw.LOOK_FAILED, self.look()[1])

    def test_a_reported_failure_ends_the_job_as_reported(self) -> None:
        self.event("error", at=datetime.now(timezone.utc), what="x")
        self.beat(datetime.now(timezone.utc))
        with self.assertRaises(runner_jobs.Reported):
            mw.job()

    def test_every_subject_has_the_owners_words(self) -> None:
        for subject in (mw.NOT_RUNNING, mw.KEEPS_STOPPING, mw.NOT_ENDED, mw.GUARD_ERROR, mw.BAD_LIMITS, mw.LOOK_FAILED, mw.KEEPS_HITTING, mw.NO_VICTIM, mw.OUTSIDE):
            text = owner_text.matched(subject)
            self.assertTrue(text, subject)
            self.assertEqual(actions.notice_unreadable("", text), [])


class LimitsFile(Watch):
    def setUp(self) -> None:
        super().setUp()
        self.beat(NOW)
        self.path = os.path.join(self.data, mw.LIMITS_FILE)

    def set(self, key: str, value: Any) -> None:
        actions.perform(self.conn, "setting.set", {"key": key, "value": value}, actor="cli", via="cli")

    def written(self) -> Any:
        with open(self.path) as fh:
            return json.load(fh)

    def test_only_what_is_set_is_written_and_the_guard_and_the_shell_limit_take_it(self) -> None:
        self.look()
        self.assertFalse(os.path.exists(self.path))
        for key, value in (("memory_session_mb", 4096), ("memory_floor_mb", 2048), ("memory_procs", 300)):
            self.set(key, value)
        self.look()
        self.assertEqual(self.written(), {"session_mb": 4096, "floor_mb": 2048, "procs": 300})
        ram = RAM * 1024 ** 2
        self.assertEqual(memory_guard.read_limits(self.path, ram), memory_guard.Limits(4096 * 1024 ** 2, ram // 2, 2048 * 1024 ** 2, 300))
        self.assertEqual(afclaude_host.limit_kb(self.path, RAM * 1024), 3072 * 1024)
        inode = os.stat(self.path).st_ino
        self.look()
        self.assertEqual(os.stat(self.path).st_ino, inode)
        for key in mw.SETTINGS:
            actions.perform(self.conn, "setting.reset", {"key": key}, actor="cli", via="cli")
        self.look()
        self.assertEqual(memory_guard.read_limits(self.path, ram), memory_guard.default_limits(ram))

    def test_values_that_would_stop_everything_are_refused(self) -> None:
        for key, bad in (("memory_session_mb", (0, -1, 64, 1023, RAM + 1, "4096", True, None, float("nan"), 2000.5, [1])),
                         ("memory_total_mb", (0, 1023, RAM + 1, "half")), ("memory_floor_mb", (0, 255, RAM // 4 + 1, RAM, RAM * 2, "x")),
                         ("memory_procs", (0, 20, 99, 10_001, "many", 100.5))):
            for value in bad:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.set(key, value)
        for key, good in (("memory_session_mb", (1024, RAM, "auto")), ("memory_total_mb", (1024, RAM)), ("memory_floor_mb", (256, RAM // 4)),
                          ("memory_procs", (100, 10_000, "AUTO"))):
            for value in good:
                self.set(key, value)
                self.look()
                if os.path.exists(self.path):
                    memory_guard.read_limits(self.path, RAM * 1024 ** 2)

    def test_a_saved_value_that_does_not_fit_this_host_writes_nothing_and_pauses(self) -> None:
        self.set("memory_session_mb", 2048)
        self.look()
        self.set("memory_session_mb", 3072)
        self.set("memory_floor_mb", 5000)
        with mock.patch.object(actions, "host_ram_mb", lambda *a: 8192):
            self.assertIn("memory_floor_mb", self.look()[1][mw.BAD_LIMITS])
        self.assertEqual(self.written(), {"session_mb": 2048})
        self.assertIn(mw.BAD_LIMITS, self.paused())

    def test_a_write_that_fails_leaves_the_old_file_and_pauses(self) -> None:
        self.set("memory_session_mb", 2048)
        self.look()
        self.set("memory_session_mb", 3072)
        with mock.patch.object(mw.os, "fsync", side_effect=OSError(28, "No space left on device")):
            self.assertIn("No space left", self.look()[1][mw.LOOK_FAILED])
        self.assertEqual(self.written(), {"session_mb": 2048})

    def test_a_link_in_its_place_is_replaced_not_followed(self) -> None:
        self.write("elsewhere.txt", "mine")
        os.symlink(os.path.join(self.data, "elsewhere.txt"), self.path)
        self.set("memory_procs", 200)
        self.assertEqual(self.look()[1], {})
        self.assertFalse(os.path.islink(self.path))
        with open(os.path.join(self.data, "elsewhere.txt")) as fh:
            self.assertEqual(fh.read(), "mine")


class Container(Watch):
    def setUp(self) -> None:
        super().setUp()
        self.beat(NOW)
        self.events, self.limit = (os.path.join(self.data, n) for n in ("memory_guard_t_events", "memory_guard_t_limit"))
        for p in (mock.patch.object(mw, "CGROUPS", (("/nonexistent/a", "/nonexistent/b"), (self.events, self.limit))),
                  mock.patch.object(mw.host, "in_container", lambda: True)):
            p.start()
            self.addCleanup(p.stop)

    def counts(self, kills: Optional[int], limit: str = str(2 * 1024 ** 3)) -> None:
        self.write(os.path.basename(self.events), "oom_kill_disable 0\nunder_oom 0\n" + ("" if kills is None else f"oom_kill {kills}\n"))
        self.write(os.path.basename(self.limit), limit + "\n")

    def test_a_kill_is_one_notice_and_no_pause(self) -> None:
        self.counts(0)
        self.look()
        self.assertEqual(self.notices(), [])
        self.counts(2)
        self.look()
        self.counts(3)
        self.look()
        ((title, text),) = self.notices()
        self.assertEqual(title, mw.TITLE_CONTAINER)
        self.assertIn("over their memory limit of 2 GB.", text)
        self.assertEqual((self.paused(), self.alerts), ("", []))

    def test_a_new_container_starts_from_nothing_and_no_limit_is_not_named(self) -> None:
        self.counts(5)
        self.look()
        self.conn.execute("DELETE FROM notices")
        self.conn.commit()
        self.counts(1, "max")
        with mock.patch.object(mw.socket, "gethostname", lambda: "another"):
            self.beat(NOW + timedelta(hours=25))
            self.assertIn("1 job(s) ended", self.look(timedelta(hours=25))[0])
        self.assertIn("over their memory limit. The", self.notices()[0][1])

    def test_a_kernel_that_does_not_count_is_said(self) -> None:
        self.counts(None)
        self.assertIn("container kills not visible", self.look()[0])


class WhatTheGuardWrites(guard_tests.Host):
    def test_its_events_make_the_notices(self) -> None:
        """The guard's own lines, not copies of them: one for a cap, one for the number of processes."""
        self.tool(2000, mb=6 * guard_tests.GB + 1, args=("python3", "--password=hunter2"))
        (event,) = self.tick()
        self.assertIn('ended the program "python3" in one of its Claude sessions: it had grown to 6 GB.', mw.notice_for(event, None, 0)[1])
        self.assertNotIn("hunter2", json.dumps(event))
        for n in range(501):
            self.tool(3000 + n, 3000 if n else guard_tests.SESSION, comm="bomb")
        (event,) = self.tick()
        self.assertIn("501 processes were running in its session. One session may run 500", mw.notice_for(event, None, 0)[1])


class HasGuardKit(unittest.TestCase):
    def test_the_answers(self) -> None:
        with mock.patch.object(host, "in_container", lambda: True):
            for info, want in ((None, False), ({"kit_version": "15"}, False), ({"kit_version": "16"}, True), ({"kit_version": "17"}, True)):
                with mock.patch.object(host, "kit_info", lambda timeout, info=info: info):
                    self.assertIs(host.has_guard_kit(), want)
        with mock.patch.object(host, "in_container", lambda: False):
            self.assertTrue(host.has_guard_kit())


if __name__ == "__main__":
    unittest.main()
