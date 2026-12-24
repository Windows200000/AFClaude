#!/usr/bin/env python3
"""The real build, served by create_app() on localhost, from a setup link to Home (phase 6a S8,
docs/phase6a_plan.md §S8): uvicorn on a free port, the page and its assets fetched, then the calls the page
makes, in its order, over HTTP with its headers and cookies. No browser: what the built JS does on a press
is test_dashboard_web's node:test suite. Home has no data of its own before 6c: `me` is all it asks for.

Needs the venv and the built frontend (dashboard/web/dist, from test_dashboard_web or `npm run build`);
skips without either, except that AFCLAUDE_REQUIRE_NODE=1 makes a missing build a failure (D-235). The
file sorts after test_dashboard_web, which builds it.
    .venv/bin/python -m unittest test_dashboard_web_e2e
"""
from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import store  # noqa: E402

DIST = os.path.join(HERE, "dashboard", "web", "dist")
_MISSING = [m for m in ("starlette", "uvicorn", "pydantic", "cryptography", "segno")
            if importlib.util.find_spec(m) is None]
SKIP = ""
if _MISSING or sys.version_info < (3, 12):
    SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
            "run with .venv/bin/python -m unittest test_dashboard_web_e2e")
elif not os.path.isfile(os.path.join(DIST, "index.html")):
    SKIP = f"no built frontend in {DIST}: run test_dashboard_web (or `npm run build` in dashboard/web) first"
    if os.environ.get("AFCLAUDE_REQUIRE_NODE") == "1":
        raise RuntimeError(f"AFCLAUDE_REQUIRE_NODE=1: {SKIP}")

PASSWORD = "correct horse battery staple 9"


class Browser:
    """What the page does on the wire: its headers, the cookies it was given and the CSRF token it holds."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"
        self.cookies: dict[str, str] = {}
        self.csrf: str | None = None

    def fetch(self, method: str, path: str, body: Any = None) -> tuple[int, dict[str, str], bytes]:
        headers = {"Sec-Fetch-Site": "same-origin"}
        data = None
        if method == "POST":
            headers.update({"Origin": self.origin, "Content-Type": "application/json"})
            if self.csrf is not None:
                headers["X-CSRF-Token"] = self.csrf
            data = json.dumps({} if body is None else body).encode()
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, body=data, headers=headers)
            reply = conn.getresponse()
            content = reply.read()
            for line in reply.headers.get_all("Set-Cookie") or []:
                self._keep(line)
            return reply.status, {k.lower(): v for k, v in reply.headers.items()}, content
        finally:
            conn.close()

    def _keep(self, line: str) -> None:
        pair, *attributes = [part.strip() for part in line.split(";")]
        name, _, value = pair.partition("=")
        if name.startswith("__Host-"):      # a browser drops one without these (localhost counts as secure)
            lower = {a.lower() for a in attributes}
            if not {"secure", "path=/"} <= lower or any(a.startswith("domain=") for a in lower):
                raise AssertionError(f"a browser would refuse the cookie {name}: {attributes}")
        if "max-age=0" in (a.lower() for a in attributes) or value in ("", '""'):
            self.cookies.pop(name, None)
        else:
            self.cookies[name] = value

    def api(self, method: str, name: str, body: Any = None) -> Any:
        status, _, content = self.fetch(method, f"/api/v1/{name}", body)
        if status != 200:
            raise AssertionError(f"{method} {name}: {status} {content[:300]!r}")
        reply = json.loads(content)
        self.csrf = reply.get("csrf_token", self.csrf)
        return reply


@unittest.skipIf(bool(SKIP), SKIP)
class LinkToHome(unittest.TestCase):
    def setUp(self) -> None:
        import uvicorn

        import masterkey
        from dashboard import login, sessions, setup
        from dashboard.app import create_app

        tmp = tempfile.mkdtemp(prefix="afc-e2e-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for patcher in (mock.patch.dict(os.environ), mock.patch.object(login, "send_alert", lambda s, b: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("AFCLAUDE_MASTER_KEY", None)
        db = os.path.join(tmp, "afclaude.db")
        self.conn = store.connect(db, create=True)
        self.addCleanup(self.conn.close)
        masterkey.ensure(tmp, self.conn)
        self.addCleanup(masterkey.forget)

        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        public = f"http://127.0.0.1:{self.port}"
        app = create_app(public, DIST, sessions.SessionStore(db), db_path=db)
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def stop() -> None:
            server.should_exit = True
            thread.join(10)
            self.assertFalse(thread.is_alive(), "the server did not stop")
        self.addCleanup(stop)
        deadline = time.monotonic() + 10
        while not server.started:
            self.assertTrue(thread.is_alive() and time.monotonic() < deadline, "the server did not start")
            time.sleep(0.02)
        self.link = setup.mint_first_owner_link(self.conn, public, env={})

    def page(self, c: Browser, path: str) -> str:
        """The served shell at `path`, with every script and stylesheet it names."""
        status, headers, content = c.fetch("GET", path)
        self.assertEqual((status, headers["content-type"].split(";")[0]), (200, "text/html"), path)
        self.assertIn("default-src 'none'", headers["content-security-policy"])
        html = content.decode()
        with open(os.path.join(DIST, "index.html"), encoding="utf-8") as fh:
            self.assertEqual(html, fh.read(), "not the built page")
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
        self.assertEqual(sorted({a.rsplit(".", 1)[1] for a in assets}), ["css", "js"], assets)
        for asset in assets:
            status, headers, content = c.fetch("GET", asset)
            self.assertEqual(status, 200, asset)
            self.assertIn("css" if asset.endswith(".css") else "javascript", headers["content-type"], asset)
            self.assertTrue(content, asset)
        return html

    def test_from_the_setup_link_to_home(self) -> None:
        from dashboard.auth import totp

        c = Browser(self.port)
        address, _, token = self.link.partition("#")
        self.assertEqual(address, f"{c.origin}/setup")
        self.page(c, "/setup")                                  # the fragment never leaves the browser

        self.assertIsNone(c.api("GET", "me")["user"])           # the pre-session and its token
        self.assertEqual(c.api("POST", "setup/check", {"token": token})["state"], "open")
        begun = c.api("POST", "setup/begin", {"token": token, "username": "owner", "password": PASSWORD})
        seed = base64.b32decode(begun["seed_base32"])
        step = totp.step_at(time.time())
        done = c.api("POST", "setup/confirm", {"code": totp.code_at(seed, step)})
        self.assertEqual((done["username"], len(done["recovery_codes"])), ("owner", 10))
        self.assertEqual(c.api("GET", "setup/status"), {"status": "done"})

        self.assertIsNone(c.api("GET", "me")["user"])           # registering does not sign in
        first = c.api("POST", "auth/login", {"username": "owner", "password": PASSWORD})
        self.assertEqual((first["signed_in"], "totp" in first["second_factors"]), (False, True))
        second = c.api("POST", "auth/factor",                  # the next step's code: the last one is used up
                       {"kind": "totp", "code": totp.code_at(seed, step + 1), "remember_device": False})
        self.assertTrue(second["signed_in"])

        me = c.api("GET", "me")
        self.assertEqual((me["user"]["name"], me["user"]["role"], me["user"]["time_zone_set"],
                          me["user"]["time_zone_moves_run_hours"]), ("owner", "owner", False, True))
        self.assertEqual(c.api("POST", "account/time-zone", {"time_zone": "Pacific/Auckland"}),
                         {"time_zone": "Pacific/Auckland"})

        self.page(c, "/inbox")                                  # Home's address, opened again while signed in
        me = c.api("GET", "me")
        self.assertEqual((me["user"]["role"], me["user"]["time_zone_set"], me["time_zone"]),
                         ("owner", True, "Pacific/Auckland"))
        self.assertEqual(actions.effective_setting(self.conn, "window_tz")[0], "Pacific/Auckland")

        self.page(c, "/account")                                # the account page, and new codes made on it
        own = c.api("GET", "account")
        self.assertEqual((own["name"], own["codes_left"], [s["current"] for s in own["sessions"]]),
                         ("owner", 10, [True]))
        made = c.api("POST", "account/recovery-codes/begin")   # signed in just now: no step-up asked
        self.assertEqual(len(made["recovery_codes"]), 10)
        before = (dict(c.cookies), c.csrf)
        c.api("POST", "account/recovery-codes/confirm", {"set_id": made["set_id"]})
        self.assertNotEqual((c.cookies, c.csrf), before)        # another session from here on
        self.assertEqual(c.api("GET", "account")["codes_left"], 10)
        after, c.cookies = c.cookies, before[0]
        self.assertEqual(c.fetch("GET", "/api/v1/account")[0], 401)     # the old cookie is dead
        c.cookies = after


if __name__ == "__main__":
    unittest.main()
