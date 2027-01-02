"""A headless Firefox for the dashboard's tests, driven over WebDriver BiDi with the standard library alone
(test_dashboard_web_pages). It uses the host's Firefox and installs nothing; `firefox()` is None without one.

One browser, several tabs; what each tab reports (console errors, requests) is kept by tab in `events`."""
from __future__ import annotations

import base64
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from typing import Any

START_S = 60
REPLY_S = 60
EVENTS = ["log.entryAdded", "network.beforeRequestSent", "network.responseCompleted", "network.fetchError"]
# collected in the page itself: the browser reports a refused load to the document
WATCH_CSP = ("() => { window.__csp = []; document.addEventListener('securitypolicyviolation', "
             "e => window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || e.sourceFile))); }")


def firefox() -> str | None:
    return shutil.which("firefox")


class Browser:
    def __init__(self, binary: str) -> None:
        self.home = tempfile.mkdtemp(prefix="afc-firefox-")
        self.events: list[dict[str, Any]] = []
        self.sent = 0
        self.process: subprocess.Popen[bytes] | None = None
        self.sock: socket.socket | None = None
        try:
            self._start(binary)
        except BaseException:
            self.close()
            raise

    def _start(self, binary: str) -> None:
        profile = os.path.join(self.home, "profile")
        os.makedirs(profile)
        with open(os.path.join(profile, "user.js"), "w", encoding="utf-8") as fh:
            fh.write('user_pref("dom.meta-viewport.enabled", true);\n')
        log = os.path.join(self.home, "firefox.log")
        with open(log, "wb") as out:
            self.process = subprocess.Popen(
                [binary, "--headless", "--no-remote", "--profile", profile, "--remote-debugging-port", "0",
                 "about:blank"], env=dict(os.environ, HOME=self.home, TMPDIR=self.home), stdout=out, stderr=out)
        deadline = time.monotonic() + START_S
        port = None
        while port is None:
            with open(log, encoding="utf-8", errors="replace") as fh:
                found = re.search(r"listening on ws://127\.0\.0\.1:(\d+)", fh.read())
            if found:
                port = int(found.group(1))
            elif self.process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Firefox did not start its BiDi port")
            else:
                time.sleep(0.2)
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=REPLY_S)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /session HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self._read(1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError(f"no BiDi session: {head!r}")
        self.call("session.new", {"capabilities": {}})
        self.call("session.subscribe", {"events": EVENTS})
        self.call("script.addPreloadScript", {"functionDeclaration": WATCH_CSP})

    def _read(self, n: int) -> bytes:
        assert self.sock is not None
        out = b""
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise RuntimeError("Firefox closed the connection")
            out += chunk
        return out

    def _receive(self) -> dict[str, Any]:
        data = b""
        while True:
            first, second = self._read(2)
            n = second & 127
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            data += self._read(n)
            if first & 128:
                message: dict[str, Any] = json.loads(data)
                return message

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.sock is not None
        self.sent += 1
        payload = json.dumps({"id": self.sent, "method": method, "params": params}).encode()
        mask, n = os.urandom(4), len(payload)
        head = bytes([0x81])
        if n < 126:
            head += bytes([128 | n])
        elif n < 65536:
            head += bytes([128 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([128 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload)))
        while True:
            message = self._receive()
            if message.get("id") == self.sent:
                if message.get("type") == "error":
                    raise RuntimeError(f"{method}: {message}")
                result: dict[str, Any] = message.get("result", {})
                return result
            self.events.append(message)

    def drain(self) -> None:
        """Takes in the events that arrived while nothing was asked."""
        assert self.sock is not None
        while select.select([self.sock], [], [], 0)[0]:
            self.events.append(self._receive())

    def tab(self) -> str:
        return str(self.call("browsingContext.create", {"type": "tab"})["context"])

    def viewport(self, tab: str, width: int, height: int) -> None:
        self.call("browsingContext.activate", {"context": tab})        # a tab behind the others never answers
        self.call("browsingContext.setViewport", {"context": tab, "viewport": {"width": width, "height": height}})

    def go(self, tab: str, url: str, wait: str = "complete") -> None:
        self.call("browsingContext.navigate", {"context": tab, "url": url, "wait": wait})

    def js(self, tab: str, expression: str) -> Any:
        """The value of `expression` in the tab, through JSON; a promise is awaited."""
        reply = self.call("script.evaluate", {"expression": f"(async () => JSON.stringify(await ({expression})))()",
                                              "target": {"context": tab}, "awaitPromise": True})
        if reply["type"] != "success":
            raise RuntimeError(f"{expression[:80]}: {reply}")
        value = reply["result"].get("value")
        return None if value is None else json.loads(value)

    def cookie(self, name: str, value: str, domain: str) -> None:
        self.call("storage.setCookie", {"cookie": {
            "name": name, "value": {"type": "string", "value": value}, "domain": domain, "path": "/",
            "secure": True, "httpOnly": True, "sameSite": "strict"}})

    def shot(self, tab: str, path: str) -> None:
        self.call("browsingContext.activate", {"context": tab})
        # a tab that was behind paints what arrived meanwhile only now
        self.js(tab, "new Promise(done => requestAnimationFrame(() => setTimeout(done, 600)))")
        reply = self.call("browsingContext.captureScreenshot", {"context": tab})
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(reply["data"]))

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
        if self.process is not None:
            self.process.kill()
            self.process.wait()
        shutil.rmtree(self.home, ignore_errors=True)       # a profile is ~30 MB: never left behind
