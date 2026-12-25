// Set-up's guide can't be skipped (D-624), and everyone can finish it: with a finger, a mouse, the keyboard or
// a screen reader (one button, one step a press) and with animations off; each step waits to be read.
import assert from "node:assert/strict";
import { test } from "node:test";
import { endGuide, guideClosed, guideOpened, guiding, readMs, SETUP_WORDS, startSetupGuide } from "./guide.ts";

function page(t: { after: (run: () => void) => void }) {
  const made: any[] = [];
  const events: Record<string, ((event: unknown) => void)[]> = {};
  const element = (top = 0): any => {
    const attrs: Record<string, string> = {};
    const on: Record<string, () => void> = {};
    const one: any = new Proxy({
      textContent: "", className: "", hidden: false, isConnected: true, focused: false, attrs, on,
      style: { setProperty: () => {} }, childNodes: [], children: [], parentElement: null,
      contains: (other: unknown) => other === one, closest: () => null, querySelector: () => null,
      querySelectorAll: () => [], matches: () => false, checkVisibility: () => true,
      setAttribute: (name: string, value: string) => { attrs[name] = value; },
      addEventListener: (type: string, run: () => void) => { on[type] = run; },
      focus: () => { one.focused = true; },
      getBoundingClientRect: () => ({ left: 40, top, width: 200, height: 40, bottom: top + 40, right: 240 }),
    } as Record<string, unknown>, {
      get: (target, name) => name in target ? target[name as string] : () => element(),
      set: (target, name, value) => { target[name as string] = value; return true; },
    });
    made.push(one);
    return one;
  };
  const parts = [element(300), element(360)];
  Object.assign(globalThis, {
    requestAnimationFrame: () => 0,
    getComputedStyle: () => new Proxy({ getPropertyValue: () => "" } as Record<string, unknown>,
      { get: (target, name) => name in target ? target[name as string] : "" }),
    window: { innerHeight: 800, scrollY: 0, addEventListener: () => {} },
    document: { createElement: () => element(), createElementNS: () => element(), body: element(),
      documentElement: element(), querySelector: () => null,
      querySelectorAll: (which: string) => which === ".tooltip" ? parts : [],
      addEventListener: (type: string, run: (event: unknown) => void) => (events[type] ??= []).push(run) },
  });
  t.after(() => {
    endGuide();
    Object.assign(globalThis, { document: undefined, window: undefined, requestAnimationFrame: undefined,
      getComputedStyle: undefined });
  });
  const named = (name: string) => made.filter((one) => String(one.className).startsWith(name)).at(-1);
  return { parts, from: element(), events, named };
}

function setup(t: { after: (run: () => void) => void; mock: any }, keyboard = false) {
  const made = page(t);
  const clock = { now: 1_000 };
  t.mock.method(Date, "now", () => clock.now);
  const state = { done: 0 };
  startSetupGuide(made.from, () => { state.done += 1; }, keyboard);
  return { ...made, clock, state };
}

for (const by of ["touch", "mouse"] as const) {
  for (const motion of ["vivid", "off"] as const) {
    test(`${by}, animations ${motion}: no Skip, Escape does nothing, let go starts over, shaking finishes`, (t) => {
      Object.assign(globalThis, { localStorage: { getItem: () => motion, setItem: () => {} } });
      t.after(() => Object.assign(globalThis, { localStorage: undefined }));
      const { parts, clock, state, events, named } = setup(t);
      assert.equal(named("guide-skip"), undefined);
      for (const run of events["keydown"] ?? []) run({ key: "Escape" });
      assert.equal(guiding(), true);
      const [first, second] = parts as [Element, Element];
      assert.equal(guideOpened(first, by), SETUP_WORDS.first);
      clock.now += 10_000;
      assert.equal(guideOpened(second, by), SETUP_WORDS.second);
      // let go before it was read: back to the start
      guideClosed(second, "pop", by);
      assert.equal(state.done, 0);
      assert.equal(guideOpened(first, by), SETUP_WORDS.first);
      clock.now += 10_000;
      guideOpened(second, by);
      clock.now += 10_000;
      guideClosed(second, "burst", by);
      assert.deepEqual([state.done, guiding()], [1, false]);
    });
  }
}

for (const [who, keyboard] of [["keyboard only", true], ["screen reader", false]] as const) {
  test(`${who}: one button goes through every step, each after its words can be read`, (t) => {
    const { clock, state, named } = setup(t, keyboard);
    const button = named("guide-step");
    assert.equal(button.type, "button");
    assert.equal(button.attrs["aria-hidden"], undefined, "a screen reader finds it");
    assert.equal(button.focused, keyboard, "a keyboard start puts the focus on it");
    assert.equal(button.className.includes("guide-step--shown"), keyboard);
    button.on["click"]!();
    button.on["click"]!();
    assert.equal(state.done, 0, "pressing fast skips nothing");
    clock.now += readMs(SETUP_WORDS.first);
    button.on["click"]!();
    assert.equal(state.done, 0, "the last words are read first");
    clock.now += readMs(SETUP_WORDS.second);
    button.on["click"]!();
    assert.deepEqual([state.done, guiding()], [1, false]);
  });
}
