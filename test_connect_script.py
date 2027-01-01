#!/usr/bin/env python3
"""Tests for the one file that sets up another computer (connect_script.py, D-730): run alone in an empty folder
against a stub server with a stub `claude`, and served by the dashboard.

Needs the venv: .venv/bin/python -m unittest test_connect_script
"""
import ast
import builtins
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import connect_script
from test_dashboard_login import PUBLIC, SKIP, Case

TOKEN = "afcm_1_" + "ab" * 32
CODE = "ABCDE-FGHJK-LMNPQ-RSTUV"
ANSWER = {"token": TOKEN, "token_id": 1, "user_id": 7, "label": "laptop", "reissued": False}
# a stand-in for the `claude` command: writes down how it was called; its answers come from files beside it
CLAUDE = """#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
has = lambda name: os.path.exists(os.path.join(here, name))
if sys.argv[2] == "get":
    if not has("entry"):
        sys.exit("No MCP server named afclaude")
    print("Status: " + ("Failed to connect" if has("down") else "Connected"))
else:
    if has("refuse"):
        sys.exit("policy says no")
    open(os.path.join(here, "entry"), "w").close()
"""


class Server(ThreadingHTTPServer):
    def __init__(self):
        self.posts = []
        self.used = set()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler):
                body = json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                self.posts.append(body)
                ok = body["code"] == CODE and CODE not in self.used
                self.used.add(body["code"])
                out = json.dumps(ANSWER if ok else {"error": {"message": "no"}}).encode()
                handler.send_response(200 if ok else 410)
                handler.send_header("Content-Length", str(len(out)))
                handler.end_headers()
                handler.wfile.write(out)

            def log_message(handler, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Alone(unittest.TestCase):
    """The served text, piped into Python as the copied line does, in an empty folder."""

    @classmethod
    def setUpClass(cls):
        cls.text = connect_script.build()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.server = Server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.empty, self.bin = os.path.join(self.dir, "empty"), os.path.join(self.dir, "bin")
        os.mkdir(self.empty)
        os.mkdir(self.bin)
        self.file = os.path.join(self.dir, "cfg", "machine.json")

    def claude(self, *flags):
        path = os.path.join(self.bin, "claude")
        with open(path, "w") as fh:
            fh.write(CLAUDE.format(python=sys.executable))
        os.chmod(path, 0o755)
        for flag in flags:
            open(os.path.join(self.bin, flag), "w").close()

    def calls(self):
        try:
            with open(os.path.join(self.bin, "calls")) as fh:
                return [json.loads(line) for line in fh]
        except FileNotFoundError:
            return []

    def run_it(self, text=None, code=CODE, args=None):
        env = {"PATH": self.bin, "HOME": self.dir, "AFCLAUDE_MACHINE_FILE": self.file}
        done = subprocess.run([sys.executable, "-I", "-", *(args if args is not None else [self.server.url, code])],
                              input=self.text if text is None else text, capture_output=True, text=True, cwd=self.empty,
                              env=env, timeout=60)
        self.assertNotIn(TOKEN, done.stdout + done.stderr + json.dumps(self.calls()))
        return done

    def test_one_line_connects(self):
        self.claude()
        done = self.run_it()
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertTrue(done.stdout.startswith("Connected: "), done.stdout)
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        with open(self.file) as fh:
            self.assertEqual(json.load(fh)["token"], TOKEN)
        add = self.calls()[1]
        self.assertEqual(add[:5], ["mcp", "add-json", "--scope", "user", "afclaude"])
        self.assertEqual(json.loads(add[5])["url"], f"{self.server.url}/mcp")
        self.assertEqual(os.listdir(self.empty), [])

    def test_a_wrong_and_a_used_code(self):
        self.claude()
        self.server.used.add(CODE)
        for code in ("WRONG", CODE):
            done = self.run_it(code=code)
            self.assertEqual((done.returncode, done.stderr), (1, ""))
            self.assertIn("the code can't be used", done.stdout)
            self.assertIn("Get a code", done.stdout)
        self.assertFalse(os.path.exists(self.file))
        self.assertEqual(self.calls(), [])

    def test_a_key_that_is_there_stays_and_the_code_is_not_spent(self):
        self.claude()
        os.makedirs(os.path.dirname(self.file), mode=0o700)
        with open(self.file, "w") as fh:
            fh.write("old")
        done = self.run_it()
        self.assertEqual(done.returncode, 1)
        self.assertIn("has a key already", done.stdout)
        with open(self.file) as fh:
            self.assertEqual(fh.read(), "old")
        self.assertEqual((self.server.posts, self.calls()), ([], []))

    def test_without_claude_or_with_one_that_says_no_the_key_stays_and_the_line_is_shown(self):
        for flags, says in ((None, "was not found"), (("refuse",), "policy says no"), (("entry",), "not changed")):
            with self.subTest(says):
                shutil.rmtree(self.bin)
                os.mkdir(self.bin)
                shutil.rmtree(os.path.dirname(self.file), ignore_errors=True)
                self.server.used.clear()
                if flags is not None:
                    self.claude(*flags)
                done = self.run_it()
                self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
                self.assertIn(says, done.stdout)
                self.assertIn("claude mcp add-json --scope user afclaude '", done.stdout)
                self.assertTrue(os.path.exists(self.file))
                if says == "not changed":
                    self.assertEqual([c[1] for c in self.calls()], ["get"])

    def test_no_connection_is_not_called_connected(self):
        self.claude("down")
        done = self.run_it()
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not report a connection", done.stdout)
        self.assertNotIn("Connected:", done.stdout)

    def test_a_plain_http_address_and_a_missing_code_do_nothing(self):
        self.claude()
        for args in (["http://example.invalid", CODE], [self.server.url]):
            self.assertNotEqual(self.run_it(args=args).returncode, 0)
        self.assertEqual((self.server.posts, self.calls(), os.path.exists(self.file)), ([], [], False))

    def test_a_download_cut_off_anywhere_does_nothing(self):
        self.claude()
        whole = self.text.rstrip("\n")
        ends = [m.start() for m in re.finditer("\n", whole)]
        # the last call cut at every length, and some places spread over the rest
        cuts = sorted(set(ends[::25] + list(range(0, len(whole), 1499)) + list(range(len(whole) - 20, len(whole)))))
        for cut in cuts:
            self.run_it(text=whole[:cut])
        self.assertEqual((self.server.posts, self.calls(), os.path.exists(self.file)), ([], [], False))
        self.assertEqual(os.listdir(self.empty), [])

    def test_every_name_it_uses_is_in_it(self):
        tree = ast.parse(self.text)
        notes = {id(n) for node in ast.walk(tree) for a in (getattr(node, "annotation", None),
                 getattr(node, "returns", None)) if a is not None for n in ast.walk(a)}
        known = set(dir(builtins)) | {"__file__", "__name__"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                known.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                known.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                known.update((a.asname or a.name).split(".")[0] for a in node.names)
            elif isinstance(node, ast.arg):
                known.add(node.arg)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                known.add(node.name)
        used = {n.id for n in ast.walk(tree)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in notes}
        self.assertEqual(used - known, set())


@unittest.skipIf(bool(SKIP), SKIP)
class Served(Case):
    def test_public_with_the_headers_and_no_secret_of_this_install(self):
        c = self.browser()
        r = c.get(connect_script.PATH)
        self.assertEqual((r.status_code, r.text), (200, connect_script.build()))
        self.assertTrue(r.headers["content-type"].startswith("text/x-python"), r.headers["content-type"])
        self.assertEqual((r.headers["x-content-type-options"], r.headers["cache-control"]), ("nosniff", "no-store"))
        self.assertIn("content-security-policy", r.headers)
        self.assertNotIn("set-cookie", r.headers)
        for private in (PUBLIC.split("//")[1], self.db, os.path.dirname(os.path.abspath(__file__))):
            self.assertNotIn(private, r.text)
        self.assertEqual(c.head(connect_script.PATH).status_code, 200)
        self.assertEqual(c.post(connect_script.PATH, headers={"Origin": PUBLIC}).status_code, 405)
        self.assertEqual(c.get(connect_script.PATH, headers={"Host": "evil.example"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
