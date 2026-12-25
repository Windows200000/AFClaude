// The guide behind "?" on each kind of page (D-249): it never picks its own button, only things with a hint, and
// every step done moves on; a page with fewer than two says so and asks for nothing.
import assert from "node:assert/strict";
import { test } from "node:test";
import { endGuide, guideClosed, guideOpened, guiding, startGuide } from "./guide.ts";

interface Thing {
  readonly top: number;
  /** Where it stands: the frame around the page, or the page itself. */
  readonly place?: "bare-help" | "topbar" | "preview-banner";
  readonly button?: boolean;
  readonly folded?: boolean;
}

const card = (top: number, button = false): Thing => ({ top, button });
const HELP: Thing = { top: 20, place: "bare-help", button: true };
const BANNER: Thing = { top: 60, place: "preview-banner", button: true };

const PAGES: Readonly<Record<string, readonly Thing[]>> = {
  "sign-in": [BANNER, HELP, card(300), card(590, true), card(660, true), card(720, true)],
  "code step": [HELP, card(300), card(520, true), card(600, true), card(660, true)],
  "sign-up: passkey offer": [HELP, card(300), card(440, true), card(500, true), card(560, true)],
  "sign-up: name and password": [HELP, card(300), card(560, true), card(620, true)],
  "sign-up: app": [HELP, card(300), card(360), card(640, true), card(700, true)],
  "sign-up: recovery codes": [HELP, card(300), card(360), card(600, true), card(660, true)],
  "a short card": [HELP, card(120), card(180), card(240, true)],
  "account": [{ top: 10, place: "topbar", button: true }, card(330, true), card(430, true)],
  "a page of the app": [{ top: 10, place: "topbar", button: true }, card(330), card(400)],
};

function page(t: { after: (run: () => void) => void }, things: readonly Thing[]) {
  const made: any[] = [];
  const element = (thing?: Thing): any => {
    const top = thing?.top ?? 0;
    const one: any = new Proxy({
      textContent: "", className: "", hidden: false, isConnected: true,
      style: { setProperty: () => {} }, dataset: {},
      contains: (other: unknown) => other === one,
      closest: (selector: string) => thing?.place !== undefined && selector.includes(`.${thing.place}`) ? one : null,
      querySelector: (selector: string) => thing?.button === true && selector.includes("button") ? one : null,
      checkVisibility: () => thing?.folded !== true,
      matches: () => false, childNodes: [], children: [], querySelectorAll: () => [], parentElement: null,
      getBoundingClientRect: () => ({ left: 40, top, width: 200, height: 40, bottom: top + 40, right: 240 }),
    } as Record<string, unknown>, { get: (target, name) => name in target ? target[name as string] : () => element() });
    made.push(one);
    return one;
  };
  const parts = things.map((thing) => element(thing));
  Object.assign(globalThis, {
    requestAnimationFrame: () => 0, getComputedStyle: () => new Proxy({ getPropertyValue: () => "" } as Record<string, unknown>, { get: (target, name) => name in target ? target[name as string] : "" }),
    window: { innerHeight: 800, scrollY: 0, addEventListener: () => {} },
    document: { createElement: () => element(), createElementNS: () => element(), body: element(), documentElement: element(),
      addEventListener: () => {}, querySelector: () => null,
      querySelectorAll: (which: string) => which === ".tooltip" ? parts
        : which === ".tooltip[data-stop]" ? parts.filter((_, at) => things[at]!.button !== true) : [] },
  });
  t.after(() => {
    endGuide();
    Object.assign(globalThis, { document: undefined, window: undefined, requestAnimationFrame: undefined,
      getComputedStyle: undefined });
  });
  const from = element(HELP);
  return { parts, from, caption: () => made.filter((one) => one.className === "guide-caption").at(-1),
    text: () => made.filter((one) => one.className === "guide-skip").length };
}

for (const [name, things] of Object.entries(PAGES)) {
  test(`${name}: two things with a hint, not the "?", and each step moves on to the end`, (t) => {
    const { parts, from } = page(t, things);
    let now = 1_000;
    t.mock.method(Date, "now", () => now);
    startGuide(from, false);
    // only a part of the page answers the guide
    const ours = parts.filter((part) => guideOpened(part, "keys") === null && guideOpened(part, "touch") !== null);
    assert.ok(ours.length >= 1, "the first thing answers");
    endGuide();
    startGuide(from, false);
    const answer = (part: unknown) => guideOpened(part as Element, "touch");
    const first = parts.findIndex((part) => answer(part) !== null);
    const outside = things[first]!.place;
    assert.equal(outside, undefined, "never the frame or the \"?\"");
    now += 10_000;
    const second = parts.findIndex((part, at) => at !== first && answer(part) !== null);
    assert.ok(second >= 0, "a second thing answers");
    assert.equal(things[second]!.place, undefined);
    now += 10_000;
    guideClosed(parts[second]! as Element, "burst", "touch");
    assert.equal(guiding(), false, "shaken away: over");
  });
}

test("fewer than two things with a hint: it says so and asks for nothing", (t) => {
  const { from, caption } = page(t, [HELP, card(300), { top: 400, folded: true }]);
  startGuide(from, false);
  assert.equal(guiding(), true);
  assert.equal(guideOpened(from, "touch"), null);
  assert.ok(caption());
});
