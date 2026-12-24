#!/usr/bin/env python3
"""Tests for another computer registering itself (phase 6a S10, docs/phase6a_plan.md §5; D-195, D-198): the public
endpoint machines/register against the app with real rows, its client (machine_remote.py) and
`tasks.py machine register <URL>` run from a checkout without a database against a real server.

Needs the venv: .venv/bin/python -m unittest test_machine_register
"""
import dataclasses
import glob
import json
import logging
import os
import shlex
import shutil
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from test_dashboard_login import HERE, HOME, OTHER, PUBLIC, SKIP, Case

import actions
import machine_remote
import roles
import store
if not SKIP:
    from dashboard import machines, sessions
    from dashboard.app import create_app

PATH = "/api/v1/machines/register"
TOKEN = "afcm_1_" + "ab" * 32


@unittest.skipIf(bool(SKIP), SKIP)
class Endpoint(Case):
    def mint(self, actor="cli", **params):
        code = roles.new_registration_code()
        r = actions.perform(self.conn, "machine.code", {"code_sha256": roles.code_sha256(code), **params},
                            actor=actor, via="cli")
        return code, r

    def register(self, code, hostname="laptop", address=HOME, client=None, **headers):
        c = client or self.browser(address)
        return c.post(PATH, json={"code": code, "hostname": hostname}, headers={"Origin": PUBLIC, **headers})

    def test_a_code_gives_a_token_once_without_session_or_cookie(self):
        code, _ = self.mint()
        c = self.browser()
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("afclaude.web").debug("marker")
            r = self.register(code.lower().replace("-", " "), client=c)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body["label"], body["reissued"]), ("laptop", False))
        self.assertNotIn("set-cookie", r.headers)
        self.assertEqual(len(c.cookies), 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0], 0)
        found, why = actions.check_machine_token(self.conn, body["token"])
        self.assertEqual((found["user_id"], why), (body["user_id"], "ok"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM grants WHERE user_id=?",
                                           (body["user_id"],)).fetchone()[0], 0)        # D-195: no rights
        secret = body["token"].rsplit("_", 1)[1]
        rows = self.conn.execute("SELECT * FROM audit_log").fetchall()
        self.assertIn("machine.register", [x["action"] for x in rows])
        everything = json.dumps([dict(x) for x in rows], default=str) + "\n".join(logs.output)
        self.assertNotIn(secret, everything)
        self.assertNotIn(code, everything)
        self.error(self.register(code), 410, "gone")

    def test_used_expired_unknown_and_revoked_codes_get_one_answer(self):
        used, _ = self.mint()
        self.assertEqual(self.register(used).status_code, 200)
        owner = self.register(self.mint()[0], "owner-box").json()["user_id"]
        actions.perform(self.conn, "grant.set", {"user_id": owner, "scope": "owner"}, actor="cli", via="cli")
        issued, _ = self.mint(actor=f"machine:{owner}")
        actions.perform(self.conn, "machine.revoke", {"user_id": owner}, actor="cli", via="cli")
        gone = self.register(self.mint()[0], "old-box").json()["user_id"]
        reissue, _ = self.mint(user_id=gone)
        actions.perform(self.conn, "machine.revoke", {"user_id": gone}, actor="cli", via="cli")
        expired, _ = self.mint(ttl_minutes=1)
        self.clock.advance(minutes=2)
        machines_before = len(store.list_users(self.conn, "machine"))
        answers = [self.register(c, address=OTHER) for c in (used, expired, roles.new_registration_code(), issued,
                                                             reissue, "")]
        self.assertEqual({a.status_code for a in answers}, {410})
        self.assertEqual(len({a.text for a in answers}), 1)
        self.assertEqual(len(store.list_users(self.conn, "machine")), machines_before)

    def test_refused_codes_are_limited_per_address_and_nothing_else(self):
        good, _ = self.mint()
        for _ in range(machines.RULE.max_failures):
            self.error(self.register("AAAAA-AAAAA"), 410, "gone")
        full = self.register(good)                            # a right code gets the same as a wrong one
        self.error(full, 429, "rate_limited")
        self.assertEqual(full.text, self.register("AAAAA-AAAAA").text)
        self.assertIn("retry-after", full.headers)
        self.assertEqual(len(self.alerts), 1)
        # neither the sign-in from that address, nor another address, nor the host's own command line
        self.assertEqual(self.sign_in(self.browser()).status_code, 200)
        self.assertEqual(self.register(good, address=OTHER).status_code, 200)
        actions.register_machine(self.conn, self.mint()[0], "h", actor="cli", via="cli")
        counted = dict(self.conn.execute("SELECT action, count(*) FROM audit_log WHERE action LIKE "
                                         "'machine.register%' GROUP BY action").fetchall())
        self.assertEqual(counted, {"machine.register": 2, "machine.register_refused": 1})
        self.clock.advance(minutes=16)
        self.assertEqual(self.register(self.mint()[0], "later").status_code, 200)

    def test_the_cli_limit_does_not_block_the_web(self):
        for _ in range(actions.REGISTER_MAX_FAILURES):
            with self.assertRaises(actions.RegistrationRefused):
                actions.register_machine(self.conn, "nope", "h", actor="cli", via="cli")
        self.assertEqual(self.register(self.mint()[0]).status_code, 200)

    def test_bad_requests(self):
        code, _ = self.mint()
        for name in ("", "a b", "x\n", "hé", "a" * 129):
            self.error(self.register(code, name), 422, "validation")
        self.error(self.register("a_b"), 422, "validation")
        c = self.browser()
        self.error(c.post(PATH, json={"code": code, "hostname": "h"}), 403, "forbidden")           # no Origin
        self.error(c.post(PATH, json={"code": code, "hostname": "h"},
                          headers={"Origin": "https://evil.example.test"}), 403, "forbidden")
        self.error(self.register(code, **{"Sec-Fetch-Site": "cross-site"}), 403, "forbidden")
        self.assertEqual(self.register(code).status_code, 200)                                    # still unused

    def test_only_this_endpoint_skips_the_session(self):
        from dashboard.routes import ENDPOINTS
        self.assertEqual([ep.name for ep in ENDPOINTS if ep.no_session], ["machines_register"])
        with self.assertRaises(ValueError):
            dataclasses.replace(next(ep for ep in ENDPOINTS if ep.name == "me"), no_session=True)

    def test_a_host_name_is_no_markup_or_shell_text(self):
        code, _ = self.mint()
        for name in ("<img/src=x>", "$(id)", "`id`", "[a](https://evil.example.test)", "a;b", "a'b"):
            self.error(self.register(code, name), 422, "validation")
        self.assertEqual(self.register(code, "my_box-1.example.test").status_code, 200)

    def test_a_code_of_someone_who_is_no_owner_any_more_is_refused(self):
        boxes = [self.register(self.mint()[0], n).json()["user_id"] for n in ("issuer", "target")]
        for uid in boxes:
            actions.perform(self.conn, "grant.set", {"user_id": uid, "scope": "owner"}, actor="cli", via="cli")
        codes = [self.mint(actor=f"machine:{boxes[0]}")[0],
                 self.mint(actor=f"machine:{boxes[0]}", user_id=boxes[1])[0]]
        actions.perform(self.conn, "grant.remove", {"user_id": boxes[0], "scope": "owner"}, actor="cli", via="cli")
        for code in codes:             # the second would have been an owner's token
            self.error(self.register(code), 410, "gone")

    def test_a_database_error_uses_no_code(self):
        code, _ = self.mint()
        busy = sqlite3.OperationalError("database is locked")
        with mock.patch.object(store, "add_machine_token", side_effect=busy), \
                mock.patch.object(store, "_sleep"), self.assertLogs("afclaude.web", level="ERROR") as logs:
            r = self.register(code)
        self.error(r, 503, "unavailable")
        self.assertNotIn(code, r.text + "\n".join(logs.output))
        self.assertEqual(store.list_users(self.conn, "machine"), [])
        self.assertEqual(self.register(code).status_code, 200)

    def test_two_at_once_one_wins(self):
        code, _ = self.mint()
        start, got = threading.Barrier(2), []

        def go(name):
            c = self.browser()
            start.wait(10)
            got.append(self.register(code, name, client=c).status_code)
        threads = [threading.Thread(target=go, args=(n,)) for n in ("one", "two")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(got), [200, 410])
        self.assertEqual(len(store.list_users(self.conn, "machine")), 1)

    def test_from_a_checkout_without_a_database(self):
        import uvicorn
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(url, self.dist, sessions.SessionStore(self.db), db_path=self.db)
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.addCleanup(sock.close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 10
        while not server.started:
            self.assertLess(time.monotonic(), deadline, "the server did not start")
            time.sleep(0.02)

        checkout = os.path.join(self.tmp, "checkout")
        os.makedirs(os.path.join(checkout, "dashboard", "auth"))
        for pattern in ("*.py", "dashboard/*.py", "dashboard/auth/*.py"):
            for f in glob.glob(os.path.join(HERE, pattern)):
                shutil.copy(f, os.path.join(checkout, os.path.relpath(f, HERE)))
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        token_file = os.path.join(home, ".config", "afclaude", "machine.json")
        env = {"PATH": os.environ["PATH"], "HOME": home}

        def cli(*args, stdin=""):
            return subprocess.run([shutil.which("python3"), os.path.join(checkout, "afclaude.py"), "machine",
                                   "register", *args], input=stdin, env=env, capture_output=True, text=True,
                                  timeout=60)
        code, _ = self.mint()
        p = cli(url, stdin=code + "\n")                                  # the code asked for
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(token_file) as fh:
            rec = json.load(fh)
        self.assertEqual(os.stat(token_file).st_mode & 0o777, 0o600)
        self.assertNotIn(rec["token"].rsplit("_", 1)[1], p.stdout + p.stderr)
        self.assertIn(f"{url}/mcp", p.stdout)
        self.assertEqual(actions.check_machine_token(self.conn, rec["token"])[1], "ok")
        self.assertEqual([f for f in glob.glob(os.path.join(checkout, "**"), recursive=True)
                          if f.endswith((".db", ".sqlite", ".sqlite3"))], [])

        # the printed line holds no token; its helper gives Claude Code both headers
        line = next(x for x in p.stdout.splitlines() if x.startswith("  claude mcp "))
        config = json.loads(shlex.split(line)[-1])
        self.assertEqual((config["type"], config["url"]), ("http", f"{url}/mcp"))
        out = subprocess.run(["sh", "-c", config["headersHelper"]], capture_output=True, text=True, timeout=60).stdout
        self.assertEqual(json.loads(out), {"Authorization": f"Bearer {rec['token']}",
                                           "X-AFClaude-Hostname": socket.gethostname()})

        second, _ = self.mint()
        kept = cli(url, second)                                          # an existing token stays
        self.assertEqual(kept.returncode, 1, kept.stdout)
        self.assertIn("--force", kept.stderr)
        with open(token_file) as fh:
            self.assertEqual(json.load(fh), rec)
        forced = cli(url, second, "--force", "--json")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertNotIn("afcm_", forced.stdout)
        with open(token_file) as fh:
            self.assertNotEqual(json.load(fh)["token"], rec["token"])
        used = cli(url, second, "--force")
        self.assertEqual(used.returncode, 1)
        self.assertIn("new one", used.stderr)
        mine, _ = self.mint(user_id=rec["user_id"])
        full = cli(url, mine, "--file", "/dev/full/x")
        self.assertEqual(full.returncode, 1)                              # nowhere to write: before the code is sent
        self.assertIn("directory", cli(url, mine, "--force", "--file", home).stderr)
        swapped = cli(mine, url)
        self.assertEqual(swapped.returncode, 1)
        self.assertNotIn(mine, swapped.stdout + swapped.stderr)
        self.assertEqual(self.register(mine).status_code, 200)            # still unused
        for args, word in ((("http://dashboard.example.test", "X"), "https"), ((url, "X", "--print"), "--print")):
            refused = cli(*args)
            self.assertEqual(refused.returncode, 1, refused.stdout)
            self.assertIn(word, refused.stderr)


class Url(unittest.TestCase):
    def test_parse(self):
        for url, origin in (("https://afc.example.test/", "https://afc.example.test"),
                            ("https://AFC.example.test:443", "https://afc.example.test"),
                            ("https://afc.example.test:8443", "https://afc.example.test:8443"),
                            ("http://localhost:8000", "http://localhost:8000"),
                            ("http://[::1]:8000", "http://[::1]:8000")):
            self.assertEqual(machine_remote.parse_url(url).origin, origin)
        for url in ("http://afc.example.test", "http://192.0.2.1", "ftp://localhost", "https://", "https://a/b",
                    "https://u:p@afc.example.test", "http://localhost.example.test", "http://127.0.0.1.example.test",
                    "http://127.1", "http://localhost@evil.example.test", "http://evil.example.test#@localhost",
                    "https://b\u00fccher.example.test", "https://a b", "https://a%2fb", "https://afc.example.test:x",
                    "https://[::1%25eth0]", "https://a\\b", "https://afc.example.test?x=1", "afc.example.test"):
            with self.assertRaises(ValueError, msg=url):
                machine_remote.parse_url(url)


class Answers(unittest.TestCase):
    """machine_remote against a server that answers what it is told to."""
    status, body, headers = 200, b"", ()

    def setUp(self):
        test = self
        self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                test.seen.append((self.path, self.headers["Origin"], self.rfile.read(int(self.headers["Content-Length"]))))
                if test.status is None:
                    self.close_connection = True
                    return
                self.send_response(test.status)
                for k, v in test.headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(test.body)))
                self.end_headers()
                self.wfile.write(test.body)

            def log_message(self, *args):
                pass
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.http.server_close)

    def serve(self):
        t = threading.Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        t.start()
        self.addCleanup(self.http.shutdown)
        return f"127.0.0.1:{self.http.server_address[1]}"

    def fails(self, url, status, body=b"", headers=()):
        self.status, self.body, self.headers = status, body, headers
        with self.assertRaises(machine_remote.RegisterError) as e:
            machine_remote.register(machine_remote.parse_url(url), "CODE-1", "h", timeout=10)
        self.assertNotIn("CODE-1", str(e.exception))
        self.assertNotIn("ab" * 32, str(e.exception))
        return str(e.exception)

    def test_each_answer(self):
        url = "http://" + self.serve()
        err = json.dumps({"error": {"message": "no\x1b[31m more"}}).encode()
        self.assertIn("redirects", self.fails(url, 307, headers=(("Location", url + "/elsewhere"),)))
        self.assertEqual(len(self.seen), 1)                        # not followed
        self.assertIn("new one", self.fails(url, 410, err))
        said = self.fails(url, 429, err)
        self.assertIn("not used", said)
        self.assertNotIn("\x1b", said)
        said = self.fails(url, 403, err)
        self.assertIn("not used", said)
        self.assertIn("public address", said)
        for status, body in ((500, err), (502, b"<html>"), (None, b""), (200, b"<html>"),
                             (200, json.dumps({"token": TOKEN}).encode())):
            said = self.fails(url, status, body)
            self.assertIn("machine revoke", said)
        for body in (b"[" * 60000, json.dumps({"token": TOKEN + "\n", "token_id": 1, "user_id": 2, "label": "h",
                                               "reissued": False}).encode(),
                     json.dumps({"token": TOKEN, "token_id": 1, "user_id": 2, "label": "h", "reissued": False})
                     .replace("2", "1e999", 1).encode()):
            self.assertIn("not a registration", self.fails(url, 200, body))
        self.fails(url, 500, b"[" * 60000)
        ok = {"token": TOKEN, "token_id": 1, "user_id": 2, "label": "h", "reissued": False}
        self.status, self.body, self.headers = 200, json.dumps(ok).encode(), ()
        self.assertEqual(machine_remote.register(machine_remote.parse_url(url), "C", "h").token, TOKEN)
        self.assertEqual(self.seen[-1][:2], (machine_remote.PATH, url))

    def test_a_trickling_server_does_not_hold_the_client(self):
        done = threading.Event()
        self.addCleanup(done.set)

        def serve(sock):
            peer, _ = sock.accept()
            with peer:
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n")
                while not done.wait(0.1):
                    try:
                        peer.sendall(b" ")
                    except OSError:
                        return
        sock = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(sock.close)
        threading.Thread(target=serve, args=(sock,), daemon=True).start()
        began = time.monotonic()
        with self.assertRaisesRegex(machine_remote.RegisterError, "machine revoke"):
            machine_remote.register(machine_remote.parse_url(f"http://127.0.0.1:{sock.getsockname()[1]}"), "C", "h",
                                    timeout=1)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_host_name_the_server_refuses_is_not_sent(self):
        with self.assertRaisesRegex(machine_remote.RegisterError, "not used"):
            machine_remote.register(machine_remote.parse_url("http://" + self.serve()), "C", "a\nb")
        self.assertEqual(self.seen, [])

    def test_nothing_listening(self):
        address = "127.0.0.1:%d" % self.http.server_address[1]
        self.http.server_close()
        self.assertIn("not used", self.fails("http://" + address, 200))

    @unittest.skipIf(bool(SKIP), SKIP)
    def test_a_bad_certificate_is_an_error_and_nothing_is_sent(self):
        import datetime
        import tempfile

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
        with tempfile.NamedTemporaryFile(suffix=".pem") as pem:
            pem.write(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            pem.flush()
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(pem.name)
        self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.http.handle_error = lambda *a: None
        self.assertIn("certificate", self.fails("https://" + self.serve(), 200))
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
