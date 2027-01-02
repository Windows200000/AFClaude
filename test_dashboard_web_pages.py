#!/usr/bin/env python3
"""Every page of the real build in a headless browser, served by create_app() over the fixture database of
test_dashboard_page_matrix (docs/phase6c_plan.md §5 S15): as owner and as viewer, at phone and desktop width,
dark and light. A page fails on a CSP violation, a console error, a failed request, being wider than the screen
or staying on loading (or on "could not be loaded").

Needs the venv, the built frontend (dashboard/web/dist, from test_dashboard_web or `npm run build`) and the
host's Firefox; without one of them it skips and says so (AFCLAUDE_REQUIRE_NODE=1 makes a missing build a
failure, D-235). The file sorts after test_dashboard_web, which builds it. AFCLAUDE_FRAMES=<folder> keeps one
picture per page (owner, phone, dark), outside the repo.
    .venv/bin/python -m unittest test_dashboard_web_pages
"""
from __future__ import annotations

import os
import re
import socket
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import browser_testkit  # noqa: E402
from test_dashboard import SKIP  # noqa: E402
from test_dashboard_page_matrix import Fixture  # noqa: E402
from test_dashboard_sessions import KEY  # noqa: E402

DIST = os.path.join(HERE, "dashboard", "web", "dist")
FIREFOX = browser_testkit.firefox()
WHY = SKIP
if not WHY and not os.path.isfile(os.path.join(DIST, "index.html")):
    WHY = f"no built frontend in {DIST}: run test_dashboard_web (or `npm run build` in dashboard/web) first"
    if os.environ.get("AFCLAUDE_REQUIRE_NODE") == "1":
        raise RuntimeError(f"AFCLAUDE_REQUIRE_NODE=1: {WHY}")
if not WHY and FIREFOX is None:
    WHY = "no firefox on this machine: the pages were NOT drawn"
if WHY:
    print(f"\nSKIPPED test_dashboard_web_pages: {WHY}", file=sys.stderr)

SIZES = {"phone": (390, 844), "desktop": (1280, 800)}
TABS = 6
BLANK = "data:text/html,<meta name=viewport content='width=device-width'>"
SETTLE_S = 20
# what a settled page has: nothing being read, and the frame's own view
STATE = """(() => {
  const main = document.querySelector('main');
  const text = main ? main.innerText : '';
  return {
    ready: document.readyState === 'complete' && main !== null,
    loading: /Loading[.…]|Checking(…|\\.\\.\\.)|Not loaded yet\\./.test(document.body.innerText),
    failed: [...document.querySelectorAll('.load-state--failed')].map(e => e.innerText),
    placeholder: text.includes("This page isn't ready yet."),
    text: text.length,
  };
})()"""
# wider than the screen: the page itself, or a part cut off by no scrolling box of its own
WIDE = """(() => {
  const out = [];
  if (document.documentElement.scrollWidth > innerWidth) out.push('page ' + document.documentElement.scrollWidth);
  for (const e of document.querySelectorAll('main input, main select, main textarea, main button, main a, main p, '
                                            + 'main h1, main h2, main h3, main li, main label')) {
    const r = e.getBoundingClientRect();
    if (r.width === 0 || (r.right <= innerWidth + 1 && r.left >= -1)) continue;
    let held = false;
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement)
      if (getComputedStyle(p).overflowX !== 'visible') { held = true; break; }
    if (!held) out.push(e.tagName + '.' + e.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  return out;
})()"""


@unittest.skipIf(bool(WHY), WHY)
class Pages(Fixture):
    def setUp(self):
        super().setUp()
        import uvicorn

        from dashboard import sessions
        from dashboard.app import create_app

        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        self.origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(self.origin, DIST, sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off", proxy_headers=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def stop():
            server.should_exit = True
            thread.join(10)
            self.assertFalse(thread.is_alive(), "the server did not stop")
        self.addCleanup(stop)
        deadline = time.monotonic() + 10
        while not server.started:
            self.assertTrue(thread.is_alive() and time.monotonic() < deadline, "the server did not start")
            time.sleep(0.02)

        assert FIREFOX is not None
        self.browser = browser_testkit.Browser(FIREFOX)
        self.addCleanup(self.browser.close)

    def pages(self):
        return ["/", "/chats", "/queue", f"/queue/{self.a}", "/priority", "/window", "/decisions", "/decisions/D-002",
                "/prompts", "/settings", "/settings/config", "/settings/colours", "/settings/sign-in", "/account",
                "/people", "/audit", "/host", "/host/computer"]

    def test_every_route_of_the_frontend_is_drawn(self):
        with open(os.path.join(HERE, "dashboard", "web", "src", "router.ts"), encoding="utf-8") as fh:
            routes = set(re.findall(r'\{ name: "[a-z_]+", path: "([^"]+)" \}', fh.read()))
        self.assertGreater(len(routes), 10)
        self.assertEqual(routes - {"/login", "/setup"} - set(self.pages()), set())     # signed-out pages

    def faults(self, tab, path):
        """Waits until the tab's page has settled and says what is wrong with it."""
        deadline = time.monotonic() + SETTLE_S
        last = None
        while True:
            state = self.browser.js(tab, STATE)
            if state["ready"] and not state["loading"] and state == last:
                break
            if time.monotonic() > deadline:
                return [f"stays on loading: {state}"]
            last = state
            time.sleep(0.25)
        found = [f"could not be loaded: {text}" for text in state["failed"]]
        found += [f"CSP: {v}" for v in self.browser.js(tab, "window.__csp")]
        found += [f"wider than the screen: {w}" for w in self.browser.js(tab, WIDE)]
        return found

    def reported(self, tabs):
        """The console errors and failed requests the browser reported, by tab."""
        found = []
        self.browser.drain()
        for event in self.browser.events:
            method, data = event.get("method"), event.get("params", {})
            if method == "log.entryAdded" and data.get("level") == "error":
                found.append((data.get("source", {}).get("context"), f"console: {data.get('text')}"))
            elif method == "network.fetchError":
                found.append((data.get("context"), f"request failed: {data['request']['url']} {data.get('errorText')}"))
            elif method == "network.responseCompleted" and data["response"]["status"] >= 400:
                found.append((data.get("context"),
                              f"request {data['response']['status']}: {data['request']['url']}"))
        self.browser.events.clear()
        return [f"{tabs.get(tab, '?')}: {what}" for tab, what in found]

    def test_someone_without_a_role_is_refused_nothing(self):
        """D-622: the app's frame with an empty Home and the own account; no request the server refuses."""
        from dashboard.sessions import COOKIE as cookie_name
        browser = self.browser
        tab = browser.tab()
        browser.cookie(cookie_name, self.raws["no grant"], "127.0.0.1")
        frames = os.environ.get("AFCLAUDE_FRAMES")
        faults = []
        for size, (width, height) in SIZES.items():
            browser.go(tab, BLANK)
            browser.viewport(tab, width, height)
            for path in ("/", "/settings", "/account"):
                self.reported({})
                browser.go(tab, self.origin + path, wait="interactive")
                where = f"no grant, {size}, {path}"
                faults += [f"{where}: {f}" for f in self.faults(tab, path)]
                shown = browser.js(tab, "[document.body.innerText, "
                                        "[...document.querySelectorAll('.nav a')].map(a => a.getAttribute('href'))]")
                if path == "/":
                    self.assertIn("You're signed in. An owner has to give you access.", shown[0])
                self.assertEqual(shown[1], ["/", "/settings"], where)
                if frames and size == "phone":
                    os.makedirs(frames, exist_ok=True)
                    browser.shot(tab, os.path.join(frames, f"norole-{path.strip('/') or 'home'}.png"))
                faults += self.reported({tab: where})
        self.assertEqual(faults, [], "\n" + "\n".join(faults))

    def test_every_page_draws(self):
        browser = self.browser
        frames = os.environ.get("AFCLAUDE_FRAMES")
        if frames:
            os.makedirs(frames, exist_ok=True)
        tabs = [browser.tab() for _ in range(TABS)]
        faults, drawn, placeholders = [], 0, set()
        pages = self.pages()
        from dashboard.sessions import COOKIE as cookie_name
        for who in ("owner", "viewer a"):
            browser.cookie(cookie_name, self.raws[who], "127.0.0.1")
            for size, (width, height) in SIZES.items():
                for tab in tabs:
                    browser.go(tab, BLANK)                          # a viewport can't be set on about:blank or a live page
                    browser.viewport(tab, width, height)
                for theme in ("dark", "light"):
                    browser.go(tabs[0], f"{self.origin}/account")
                    browser.js(tabs[0], f"localStorage.setItem('afclaude-theme', '{theme}')")
                    self.reported({})
                    for start in range(0, len(pages), TABS):
                        batch = dict(zip(tabs, pages[start:start + TABS]))
                        for tab, path in batch.items():
                            browser.go(tab, self.origin + path, wait="interactive")
                        for tab, path in batch.items():
                            where = f"{who}, {size}, {theme}, {path}"
                            faults += [f"{where}: {f}" for f in self.faults(tab, path)]
                            drawn += 1
                            if browser.js(tab, STATE)["placeholder"]:
                                placeholders.add(path)
                            if frames and (who, size, theme) == ("owner", "phone", "dark"):
                                name = path.strip("/").replace("/", "-") or "home"
                                browser.shot(tab, os.path.join(frames, f"{name}.png"))
                        faults += self.reported({tab: f"{who}, {size}, {theme}, {path}" for tab, path in batch.items()})
        self.assertEqual(drawn, len(pages) * 8)
        self.assertEqual(faults, [], "\n" + "\n".join(faults))
        # the run sees a violation when there is one
        browser.js(tabs[0], "(new Image().src = 'https://elsewhere.example.test/x.png', "
                            "new Promise(done => setTimeout(done, 200)))")
        self.assertTrue(browser.js(tabs[0], "window.__csp"), "a refused load was not reported")
        print(f"\n{drawn} pages drawn; not built yet: {sorted(placeholders)}", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
