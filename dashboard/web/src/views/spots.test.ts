// A button's paint keeps its spot (D-517, D-641): every button of every page of the preview is read, the page's
// buttons are pressed one after another, and whatever is still there must come from where it came before.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { spotOf } from "../flow.ts";
import { PreviewApp } from "../preview/previewApp.ts";
import { SCENARIOS } from "../preview/samples.ts";
import { FakeElement, settle } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";

const PATHS = ["/", "/account", "/settings", "/settings/config", "/decisions", "/docs", "/window", "/status", "/history",
  "/chats", "/queue", "/queue/garden", "/queue/recipes", "/queue/self", "/queue/new", "/priority", "/people", "/prompts",
  "/host"];
const nothing = (): void => {};

// what the pages ask a browser for beyond the test DOM: nothing to measure or listen for here
const open = (node: unknown) => {
  const page = mount(node);
  Object.assign((globalThis as unknown as { window: object }).window, { addEventListener: nothing,
    removeEventListener: nothing, innerHeight: 800, innerWidth: 400,
    matchMedia: () => ({ matches: false, addEventListener: nothing, removeEventListener: nothing }) });
  return page;
};
const query = FakeElement.prototype.querySelector;
const queryAll = FakeElement.prototype.querySelectorAll;
FakeElement.prototype.querySelectorAll = function (selector: string) {
  return /^[a-z0-9]+$/.test(selector) ? queryAll.call(this, selector) : [];
};
FakeElement.prototype.querySelector = function (selector: string) {
  return /^[a-z0-9]+$/.test(selector) ? query.call(this, selector) : null;
};

const origin = (element: FakeElement): string =>
  element.getAttribute("data-side") ?? JSON.stringify(spotOf(element as unknown as Element));
const painted = (all: readonly FakeElement[]): FakeElement[] => all.filter((element) =>
  element.localName === "button" || element.localName === "summary"
  || element.getAttribute("data-on") !== null || element.getAttribute("data-spot") !== null);

test("every button of every page keeps its spot through what its page does", async () => {
  const moved: string[] = [];
  let pressed = 0;
  for (const scenario of SCENARIOS.map((item) => item.id).filter((id) => ["typical", "problem", "editor"].includes(id))) {
    for (const path of PATHS) {
      const env = { pathname: () => path, pushState: nothing, replaceState: nothing, onPopState: () => nothing };
      const page = open(h(PreviewApp, { env, scenario }));
      await settle();
      const seen = new Map<FakeElement, string>();
      const done = new Set<FakeElement>();
      for (let round = 0; round < 150; round += 1) {
        const now = painted(page.root.all());
        for (const element of now) {
          const spot = origin(element);
          const before = seen.get(element);
          if (before !== undefined && before !== spot) {
            moved.push(`${scenario} ${path}: ${element.localName} "${element.textContent.slice(0, 50)}"`);
          }
          seen.set(element, spot);
        }
        const next = now.find((element) => element.localName === "button" && !done.has(element)
          && element.getAttribute("disabled") === null);
        if (next === undefined) break;
        done.add(next);
        // light and dark is a browser's business from end to end (themeTurn.test.ts); it keeps no spot
        if (next.getAttribute("aria-label") === "Dark mode") continue;
        try {
          next.dispatch("click");
        } catch {
          // what needs a real browser does nothing here
          continue;
        }
        pressed += 1;
        await settle();
      }
    }
  }
  assert.ok(pressed > 500, `only ${pressed} presses`);
  assert.deepEqual([...new Set(moved)], []);
});

test("On / Paused comes from the left wherever it is drawn (D-641)", async () => {
  for (const [path, names] of [["/", ["Pause AFClaude"]], ["/queue/garden", ["Pause AFClaude"]]] as const) {
    const env = { pathname: () => path, pushState: nothing, replaceState: nothing, onPopState: () => nothing };
    const page = open(h(PreviewApp, { env, scenario: "typical" }));
    await settle();
    const buttons = page.root.all().filter((element) => element.localName === "button");
    for (const name of names) {
      assert.equal(buttons.find((button) => button.getAttribute("aria-label") === name)?.getAttribute("data-side"), "left");
    }
    if (path !== "/") {
      const own = buttons.filter((button) => ["On", "Paused"].includes(button.textContent)
        && button.getAttribute("aria-pressed") !== null);
      assert.ok(own.length > 0 && own.every((button) => button.getAttribute("data-side") === "left"), "the project's own");
    }
  }
});
