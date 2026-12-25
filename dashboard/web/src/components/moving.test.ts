// While the finger or pointer moves, the hint keeps its size and wobbles (D-542).
import assert from "node:assert/strict";
import { test } from "node:test";
import { holdDrop, endDrop, stirDrop } from "./lens.ts";
import { comeOut } from "./tooltip.ts";

/** A bubble that records every way it could be made smaller. */
function fake(left: number) {
  const calls: string[] = [];
  const style: Record<string, unknown> = { setProperty: () => {} };
  const bubble = { style, offsetWidth: 240, offsetHeight: 80, isConnected: true,
    setAttribute: () => {}, removeAttribute: () => {}, hasAttribute: () => false, matches: () => false,
    getBoundingClientRect: () => ({ left, top: 200, width: 240, height: 80 }),
    animate: () => { calls.push("animate"); return {}; } };
  return { calls, style, element: bubble as unknown as HTMLElement };
}

const box = { left: 100, top: 500, width: 90, height: 40 };

/** The frame calls of a page, run by hand. */
const frames: ((time: number) => void)[] = [];
Object.assign(globalThis, { cancelAnimationFrame: () => {},
  requestAnimationFrame: (frame: (time: number) => void) => frames.push(frame) });

test("D-542: one that takes over from another is not poured out of a drop again", () => {
  const bubble = fake(60);
  comeOut(bubble.element, box, { left: 500, top: 200, width: 200, height: 60 } as DOMRect);
  assert.deepEqual(bubble.calls, []);
  // a mouse's starts over towards the last one, near its own place
  assert.match(String(bubble.style["translate"]), /^4[0-9]\.\dpx -?\d/);
  endDrop();
});

test("D-542: a held hint is only moved and stretched, never shrunk, and even a little stirring shows", (t) => {
  Object.assign(globalThis, { document: { querySelector: () => null, documentElement: { clientWidth: 390 } },
    window: { innerHeight: 800, scrollX: 0, scrollY: 0 } });
  t.after(() => {
    endDrop();
    Object.assign(globalThis, { document: undefined, window: undefined });
  });
  frames.length = 0;
  const bubble = fake(60);
  holdDrop(bubble.element, { x: 190, y: 500 }, false);
  const shapes: string[] = [];
  for (let step = 1; step <= 60; step += 1) {
    stirDrop({ x: 190 + (step % 6 < 3 ? 5 : -5), y: 500 }, 0.2, [1, 0]);
    frames.shift()?.(step * 16);
    shapes.push(String(bubble.style["transform"]));
  }
  assert.deepEqual(bubble.calls, []);
  assert.ok(shapes.filter((shape) => shape !== "none").length > 30, "it wobbles");
  for (const shape of shapes) {
    // a stretch one way is made up the other way: the area stays
    const found = /scale\(([\d.]+), ([\d.]+)\)/.exec(shape);
    if (found !== null) assert.ok(Number(found[1]) * Number(found[2]) > 0.95, shape);
  }
});
