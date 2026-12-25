import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import {
  animatedFlush, motionLevel, MS, setMotion, smear, smearShapes, SpecialGate, splat, splatShapes,
  tracked,
} from "./motion.ts";

const css = await readFile(new URL("./styles.css", import.meta.url), "utf8");

function withReduced(reduced: boolean, run: () => void): void {
  Object.assign(globalThis, { window: { matchMedia: () => ({ matches: reduced }) } });
  try {
    run();
  } finally {
    Reflect.deleteProperty(globalThis, "window");
    setMotion("vivid");
  }
}

test("a device set to reduce motion has it off, whatever the switch says", () => {
  withReduced(false, () => {
    for (const setting of ["vivid", "minimal", "off"] as const) {
      setMotion(setting);
      assert.equal(motionLevel(), setting);
    }
  });
  withReduced(true, () => {
    setMotion("vivid");
    assert.equal(motionLevel(), "off");
  });
});

test("one special moment at a time, with a pause after it", () => {
  let now = 1000;
  const gate = new SpecialGate(() => now);
  assert.equal(gate.take(MS.splat), true);
  assert.equal(gate.take(MS.smear), false);
  now += MS.splat + MS.cooldown - 1;
  assert.equal(gate.take(MS.smear), false);
  now += 1;
  assert.equal(gate.take(MS.smear), true);
});

test("minimal and off make no paint: nothing of the page is even asked for", () => {
  // there is no document here: painting would throw
  for (const setting of ["minimal", "off"] as const) {
    setMotion(setting);
    splat(1, 1, "#000");
    smear(1, 1, 100, "#000");
  }
  setMotion("vivid");
});

test("the page changes at once: an animation never holds a redraw back", () => {
  const order: string[] = [];
  const redraw = (): void => animatedFlush(() => order.push("draw"), () => { order.push("look"); return 1; },
    () => order.push("move"));
  redraw();
  redraw();
  assert.deepEqual(order, ["look", "draw", "move", "look", "draw", "move"]);
  order.length = 0;
  assert.throws(() => animatedFlush(() => order.push("draw"), () => { throw new Error("no look"); },
    () => order.push("move")), /no look/);
  assert.deepEqual(order, ["draw"], "drawn all the same, and the error is not hidden");
  setMotion("off");
  order.length = 0;
  redraw();
  assert.deepEqual(order, ["draw"]);
  setMotion("vivid");
});

test("a second change leaves the fading picture of the first alone", () => {
  const piece = (layer: object | null) => ({ closest: (selector: string) => selector === ".motion-layer" ? layer : null });
  const [own, ghost] = [piece(null), piece({})];
  assert.deepEqual(tracked({ querySelectorAll: () => [own, ghost] } as unknown as ParentNode), [own]);
});

test("paint is irregular and stays near its middle", () => {
  let seed = 7;
  const random = (): number => (seed = (seed * 48271) % 2147483647) / 2147483647;
  const { pool, fingers, drops } = splatShapes(random);
  assert.match(pool, /^M[-\d. ]+(Q[-\d. ]+)+Z$/);
  assert.ok(fingers.length >= 4 && drops.length >= 8);
  assert.ok(drops.every((drop) => Math.hypot(drop.x, drop.y) < 100 && drop.r > 0));
  assert.ok(smearShapes(200, random).every((streak) => streak.width > 0 && streak.delay < 100));
});

test("the style sheet: paint is behind the page, no layer takes a press, the durations are the same", () => {
  const block = (selector: string): string => css.slice(css.indexOf(`\n${selector} {`)).split("}")[0] ?? "";
  assert.match(block(".motion-layer"), /pointer-events: none/);
  assert.match(block(".motion-layer--paint"), /z-index: -1/);
  for (const [name, ms] of [["press", MS.press], ["move", MS.move], ["soft", MS.soft], ["wave", MS.wave]] as const) {
    assert.ok(css.includes(`--m-${name}: ${ms}ms;`), name);
  }
});

test("every movement of the style sheet is off for reduced motion and for the switch", () => {
  const from = css.indexOf("/* ---- motion (D-459");
  const start = css.indexOf("@media (prefers-reduced-motion: no-preference) {", from);
  const inside = css.slice(start, css.indexOf("\n}\n", start));
  const selectors = [...inside.matchAll(/^ {2}(:root[^{]*)\{/gm)].map((match) => match[1] ?? "");
  assert.ok(selectors.length > 10);
  for (const selector of selectors) {
    assert.ok(selector.includes('data-motion="off"') || selector.includes(".motion-recolor"), selector);
  }
  // before it, in the motion section, only the layers and shapes, none of which moves by itself
  assert.doesNotMatch(css.slice(from, start), /animation: (?!none)|transition:/);
});
