#!/usr/bin/env python3
"""The dashboard's "Tidy up decisions" at 412 px with touch, in a real headless browser (D-714, D-716).

The host has no browser; this runs inside the Playwright image (throwaway container):

  docker run --rm --memory 1g -v "$PWD":/w -v DIR:/d -w /w mcr.microsoft.com/playwright/python:v1.48.0-jammy \\
    sh -c 'pip install -q playwright==1.48.0 && python3 tools/tidy_render_check.py --tidy /d/tidy.json --frames /d'

tidy.json is decision_compaction.page() of a COPY of a database. Fails (exit 1) when a box in the section
scrolls by itself, a text that changes or goes is not visible, the section is not open after a refresh or a
decision, Approve is not at hand, or a finger on a card does not move the page. Writes phone frames.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRAMES = (9, 16, 22, 46, 70)

SCROLLERS = """() => {
  const els = [...document.querySelectorAll('#s-tidy, #s-tidy *')];
  for (let e = document.getElementById('s-tidy').parentElement; e; e = e.parentElement)
    if (e !== document.documentElement && e !== document.body) els.push(e);
  const out = els.filter(e => { const s = getComputedStyle(e);
      return (/auto|scroll/.test(s.overflowY) && e.scrollHeight > e.clientHeight) ||
             (/auto|scroll/.test(s.overflowX) && e.scrollWidth > e.clientWidth); })
    .map(e => e.tagName + '.' + e.className);
  for (const e of [document.documentElement, document.body])
    if (e.scrollWidth > e.clientWidth) out.push('the page scrolls sideways');
  return out;
}"""


def texts(card):
    """Every text of a card that changes or goes, and what a remove holds against it."""
    out = [*card["lines"], card["reason"]]
    for r in card["rows"]:
        if r["type"] == "diff":
            out += [p[1] for p in r["parts"] if p[0] in ("del", "ins")]
        elif r["type"] == "gone":
            out.append(r["text"])
        elif r["type"] == "from":
            out += [p[1] for p in r["pieces"]]
        elif r["type"] == "lost":
            out += r["texts"]
        elif r["type"] == "list":
            out += r["added"] + r["removed"]
        elif r["type"] == "entry":
            out += [r["title"], r["text"], *(t for _, t in r["also"])]
    return [" ".join(t.split()) for t in out if t.strip()]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--page", default=os.path.join(HERE, "quickview", "AFClaude.html"))
    ap.add_argument("--tidy", required=True)
    ap.add_argument("--frames", default="")
    a = ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright is not installed: run this in the Playwright image (see the module doc)")
        return 2
    with open(a.page, encoding="utf-8") as fh:
        html = fh.read()
    with open(a.tidy, encoding="utf-8") as fh:
        data = json.load(fh)
    state = json.loads(json.dumps(data))
    errors = []

    def route(r):
        u = r.request.url
        if u.endswith("/private/AFClaude.html"):
            return r.fulfill(body=html, content_type="text/html")
        if "/api/decisions/tidy" in u:
            if r.request.method == "POST" and u.rstrip("/").endswith(("approve", "reject")):
                n = int(u.rstrip("/").split("/")[-2])
                state["open"] = [c for c in state["open"] if c["id"] != n]
                return r.fulfill(body=json.dumps({"page": state}), content_type="application/json")
            return r.fulfill(body=json.dumps(state), content_type="application/json")
        return r.fulfill(status=404, body="not found")

    def check(pg, where):
        errors.extend(f"{where}: scrolls by itself: {s}" for s in pg.evaluate(SCROLLERS))

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 412, "height": 780}, device_scale_factor=2, is_mobile=True,
                            has_touch=True, color_scheme="dark")
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errors.append(f"page error: {e}"))
        pg.route("**/*", route)
        pg.goto("http://quickview.test/private/AFClaude.html")
        pg.wait_for_selector("#tidy .tidy")

        # one at a time, through all of them
        for i, c in enumerate(data["open"]):
            shown = " ".join(pg.inner_text("#tidy .tidy").split())
            errors.extend(f"#{c['id']}: not visible: {t[:80]!r}" for t in texts(c) if t not in shown)
            check(pg, f"#{c['id']}")
            if i < len(data["open"]) - 1:
                pg.click("#tidy button[data-step='1']")

        pg.click("#tidy-list")
        check(pg, "list")
        cdp = ctx.new_cdp_session(pg)
        for n in FRAMES:
            card = pg.query_selector(f"#tidy .tidy[data-n='{n}']")
            if not card:
                continue
            card.evaluate("e => e.scrollIntoView()")
            if a.frames:
                pg.screenshot(path=os.path.join(a.frames, f"{n}-top.png"))
            # a finger on the card moves the page, and Approve is on the screen while the card is read
            before = pg.evaluate("scrollY")
            for kind, y in (("touchStart", 500), *(("touchMove", 500 - 25 * k) for k in range(1, 13)), ("touchEnd", 0)):
                cdp.send("Input.dispatchTouchEvent",
                         {"type": kind, "touchPoints": [] if kind == "touchEnd" else [{"x": 200, "y": y}]})
                pg.wait_for_timeout(16)
            pg.wait_for_timeout(300)
            if pg.evaluate("scrollY") - before < 100:
                errors.append(f"#{n}: a finger on the card did not move the page")
            if a.frames:
                pg.screenshot(path=os.path.join(a.frames, f"{n}-scrolled.png"))
            tall = card.bounding_box()
            acts = card.query_selector(".tidy-acts").bounding_box()
            if tall["y"] < 600 and not 0 <= acts["y"] <= 780 - acts["height"] + 1:
                errors.append(f"#{n}: Approve / Reject not at hand: {acts}")

        pg.click("#reload")
        pg.wait_for_timeout(500)
        if not pg.is_visible("#tidy .tidy"):
            errors.append("the section is not open after a refresh")
        # a decision: the section stays open, the next card starts at its top
        for view in ("list", "one"):
            pg.click(f"#tidy-{view}")
            cards = pg.query_selector_all("#tidy .tidy")
            at = min(2, len(cards) - 1)
            following = cards[at + 1].get_attribute("data-n") if view == "list" else None
            cards[at].query_selector("button[data-tidy='reject']").click()
            pg.wait_for_timeout(500)
            if not pg.is_visible("#tidy .tidy"):
                errors.append(f"{view}: the section is not open after a decision")
            sel = f"#tidy .tidy[data-n='{following}']" if following else "#tidy .tidy-nav"
            top = pg.query_selector(sel).bounding_box()["y"]
            if not -2 <= top <= 40:
                errors.append(f"{view}: after a decision the next card starts at {top}, not at the top")
        b.close()
    for e in errors[:30]:
        print(e)
    print(f"{len(data['open'])} cards, {len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
