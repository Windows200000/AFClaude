#!/usr/bin/env python3
"""Offline tests for permission_log.py (D-425): what is kept of a refused call and what is taken out, the import into
the database and its grouping, the task-manager's command and line."""
import contextlib
import io
import json
import os
import stat
import time
import unittest
from datetime import timedelta
from unittest import mock

import testenv  # noqa: F401 - the tests' own data folder, before anything reads it
import actions
import permission_log as pl
import permission_prompt as pp
import store
import tasks
from test_compaction import SID, Env, assistant, entry

SECRETS = {
    "curl -H 'Authorization: Bearer abc.def-123' https://x.example": "abc.def-123",
    'curl -H "X-Api-Key: qwertz12" https://x.example': "qwertz12",
    "curl -u bob:hunter2 https://x.example": "hunter2",
    "git clone https://bob:hunter2@x.example/r.git": "hunter2",
    "DB_PASSWORD=hunter2 ./run": "hunter2",
    "export API_TOKEN='hunter 2 x'": "hunter 2",
    "tool --password hunter2 --verbose": "hunter2",
    "tool --api-key=hunter2": "hunter2",
    "mysql -phunter2 db": "hunter2",
    "sshpass -p hunter2 ssh h": "hunter2",
    "redis-cli -h x -a hunter2 ping": "hunter2",
    "openssl enc -aes-256-cbc -k hunter2": "hunter2",
    'DB_PASSWORD="a\\"hunter2" x': "hunter2",
    'curl -d "{\\"password\\": \\"hunt er2\\"}" https://x.example': "er2",
    "curl https://hooks.slack.com/" + "services/T0A/B0A/hunter2": "hunter2",
    "echo '{\"client_secret\": \"hunter2\"}'": "hunter2",
    "echo " + "ghp_" + "a1B2" * 6: "a1B2a1B2",
    "echo " + "0123456789abcdef" * 3: "0123456789abcdef",
    "echo " + "aB3" * 16: "aB3aB3",
    "echo '-----BEGIN PRIVATE " + "KEY-----\nMIIabc\n-----END PRIVATE " + "KEY-----'": "MIIabc",
}


class What(unittest.TestCase):
    def test_secrets_are_taken_out(self):
        for text, secret in SECRETS.items():
            got = pl.wanted("Bash", {"command": text})
            self.assertNotIn(secret, got, text)
            self.assertIn(pl.GONE, got)

    def test_a_long_line_is_quick(self):
        start = time.monotonic()
        for text in ("a-" * 10_000, "key" * 6_000):
            pl.redact(text)
        self.assertLess(time.monotonic() - start, 25)         # the hook has 30 seconds; without the bound it was 45

    def test_ordinary_commands_and_paths_stay_readable(self):
        for text in ("git push origin main", "ls -la /srv/data/Projects/some-Long-folder-name/with/2026/parts/and/more",
                     "python3 -m unittest test_x", "mkdir -p /srv/a", "ps -p 1234", "tail -n 5 keys.md"):
            self.assertEqual(pl.wanted("Bash", {"command": text}), text)

    def test_a_secret_at_the_cut_is_gone_too(self):
        text = "x" * (pl.WANTED_MAX - 10) + " TOKEN=" + "hunter2" * 10
        self.assertNotIn("hunter", pl.wanted("Bash", {"command": text}))

    def test_no_contents_and_no_values_of_unknown_tools(self):
        self.assertEqual(pl.wanted("Write", {"file_path": "/a/b.txt", "content": "private"}), "/a/b.txt")
        self.assertEqual(pl.wanted("mcp__x__send", {"to": "bob", "body": "private"}), "with body, to")
        self.assertEqual(pl.wanted("WebFetch", {"url": "https://me:pw@x.example/p?key=1#f"}), "https://x.example/p")

    def test_the_cause_is_what_one_permanent_way_would_solve(self):
        for command, want in (("cd /x && git push origin main", "git push"), ("FOO=1 sudo rm -rf /x", "rm"),
                              ("python3 /x/tools/deploy.py --now", "python3 deploy.py"), ("git -C /x status", "git"),
                              ("echo 'open\nquote'", "echo"), ("", "a command")):
            self.assertEqual(pl.cause("Bash", {"command": command}), "run a command: " + want)
        a, b = (pl.cause("Read", {"file_path": f"/tmp/s/{i}/shots/x{i}.png"}) for i in (123456, 98765432))
        self.assertEqual((a, b), ("open a file in /tmp/s/*/shots",) * 2)
        self.assertEqual(pl.cause("AskUserQuestion", {}), "ask you a question")

    def test_the_reason_as_far_as_the_payload_tells(self):
        rules = [{"type": "addRules"}]
        self.assertIn("outside", pl.reason("Read", {"file_path": "/b/x"}, "/a", rules))
        self.assertIn("outside", pl.reason("Read", {"file_path": "/a/../b/x"}, "/a", rules))
        self.assertEqual(pl.reason("Read", {"file_path": "/a/x"}, "/a", rules), "no permission rule allows it")
        self.assertEqual(pl.reason("Bash", {"command": "x"}, "/a", None), "")


class Store(Env):
    def setUp(self):
        super().setUp()
        self.data = os.path.join(self.tmp.name, "logdata")
        os.makedirs(self.data)
        p = mock.patch.dict(os.environ, {"AFCLAUDE_DATA": self.data})
        p.start()
        self.addCleanup(p.stop)
        self.conn = store.connect()
        with store.transaction(self.conn):                    # one database for all tests of this process
            self.conn.execute("DELETE FROM permission_refusals")
            self.conn.execute("DELETE FROM refusal_causes")
        self.addCleanup(self.conn.close)

    @property
    def queue(self):
        return os.path.join(self.data, pl.QUEUE)

    def refuse(self, command="git push", ago=10, **kw):
        pl.record({"session_id": SID, "tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/nowhere", **kw},
                  self.now - timedelta(minutes=ago))

    def causes(self, **kw):
        return store.list_refusal_causes(self.conn, **kw)

    def test_the_file_is_private_and_imported_once(self):
        self.refuse()
        self.refuse("git push --force")
        self.refuse("rm x", agent_id="a1", agent_type="afclaude-worker")
        self.assertEqual(stat.S_IMODE(os.stat(self.queue).st_mode), 0o600)
        self.assertIn("3 new", pl.import_queue(self.conn, self.now))
        self.assertIn("0 new", pl.import_queue(self.conn, self.now))
        self.assertEqual({c["cause"]: c["count"] for c in self.causes()}, {"run a command: git push": 2, "run a command: rm": 1})
        r = store.list_refusals(self.conn, next(c["id"] for c in self.causes() if c["cause"].endswith("rm")))[0]
        self.assertEqual((r["session_id"], r["agent_id"], r["tool"], r["wanted"]), (SID, "a1", "Bash", "rm x"))

    def test_the_hooks_second_copy_counts_once(self):
        """A session AFClaude started in this repo has the hook twice: the repo's settings and the launch's."""
        self.refuse()
        self.refuse(ago=10 - 1 / 60)
        self.refuse(ago=10, agent_id="a1")                     # another agent's is its own
        self.refuse(ago=9)                                     # and so is a later try
        self.assertIn("3 new", pl.import_queue(self.conn, self.now))
        self.assertIn("0 new", pl.import_queue(self.conn, self.now))

    def test_an_unreadable_line_shows_and_a_half_written_one_waits(self):
        with open(self.queue, "w") as fh:
            fh.write('not json\n{"uid": "half')
        self.assertIn("1 new", pl.import_queue(self.conn, self.now))
        self.assertIn("0 new", pl.import_queue(self.conn, self.now + timedelta(minutes=10)))
        self.assertEqual([c["cause"] for c in self.causes()], [pl.UNREADABLE])

    def test_a_full_file_is_moved_aside_without_a_loss(self):
        self.refuse()
        with mock.patch.object(pl, "QUEUE_MAX", 10):
            pl.import_queue(self.conn, self.now)
            self.assertFalse(os.path.exists(self.queue))
            with open(self.queue + ".1", "a") as fh:         # a hook that had it open already
                fh.write(json.dumps(pl.entry({"session_id": SID, "tool_name": "Bash", "tool_input": {"command": "late"}},
                                             self.now)) + "\n")
            self.assertIn("1 new", pl.import_queue(self.conn, self.now))

    def test_solved_stays_solved_until_it_is_refused_again(self):
        self.refuse()
        pl.import_queue(self.conn, self.now)
        cid = self.causes()[0]["id"]
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "refusal.solve", {"cause_id": cid, "note": " "}, actor="owner", via="cli")
        actions.perform(self.conn, "refusal.solve", {"cause_id": cid, "note": "a rule"}, actor="owner", via="cli")
        pl.import_queue(self.conn, self.now)
        self.assertEqual(self.causes(state="open"), [])
        self.refuse(ago=5)
        pl.import_queue(self.conn, self.now)
        c = self.causes(state="open")[0]
        self.assertEqual((c["id"], c["note"], c["count"]), (cid, "a rule", 2))

    def test_what_the_session_did_instead(self):
        def use(minutes, uid, command):
            return assistant(self.now - timedelta(minutes=minutes), stop="tool_use", content=[
                {"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": command}}])

        def refused(minutes, uid):
            return entry("user", self.now - timedelta(minutes=minutes), message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": uid, "is_error": True, "content": pp.MESSAGE}]})
        self.write([use(11, "u1", "git push"), refused(10, "u1"), use(9, "u2", "TOKEN=hunter2 git fetch")])
        self.refuse(ago=10)
        self.refuse("never seen", ago=1)                      # too young to look
        self.assertIn("1 followed", pl.import_queue(self.conn, self.now))
        rows = {r["wanted"]: r for c in self.causes() for r in store.list_refusals(self.conn, c["id"])}
        self.assertEqual(rows["git push"]["did_next"], f"Bash: TOKEN={pl.GONE} git fetch")
        self.assertIsNone(rows["never seen"]["followed_at"])
        pl.import_queue(self.conn, self.now + timedelta(hours=7))
        self.assertEqual(store.refusals_to_follow(self.conn), [])

    def test_the_command_and_the_task_managers_line(self):
        pid = store.add_project(self.conn, "Shed", path="/shed")["id"]
        self.assertIsNone(pl.open_insert(self.conn, pid))
        self.refuse(cwd="/shed/sub", session_id="99999999-0000-4000-8000-000000000009")
        pl.import_queue(self.conn, self.now)
        cid = self.causes(project_id=pid)[0]["id"]
        line = pl.open_insert(self.conn, pid)
        self.assertIn(f"#{cid} run a command: git push (1x)", line)
        self.assertNotIn("\n", line)                          # it is typed into a terminal

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(tasks.main(["refusals", *argv]) or 0, 0)
            return out.getvalue()
        self.assertIn(f"#{cid} [open] 1x", run())
        self.assertIn("main session: Bash: git push", run("show", str(cid)))
        run("solve", str(cid), "--note", "pushes go through the deploy command")
        self.assertIn("no refused", run())
        self.assertIn("pushes go through", run("--all"))
        self.assertIsNone(pl.open_insert(self.conn, pid))


if __name__ == "__main__":
    unittest.main()
