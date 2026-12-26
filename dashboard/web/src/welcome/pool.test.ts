// The paint behind the screens before the app (pool.ts): the outline of the drops and how the end opens.
import assert from "node:assert/strict";
import { test } from "node:test";
import { setMotion } from "../motion.ts";
import { fieldOf, LEVEL, moved, newBlobs, outline, refused, sendingNow, splash, splashAt, step } from "./pool.ts";

/** The points of the outline's polygons. */
function points(lumps: readonly { x: number; y: number; r: number }[]): [number, number][] {
  const found: [number, number][] = [];
  outline(fieldOf(lumps, 41, 41, 5), 41, 41, 5, (x, y) => found.push([x, y]), () => {});
  return found;
}

test("a drop alone is as big as its radius", () => {
  const far = Math.max(...points([{ x: 100, y: 100, r: 50 }]).map(([x, y]) => Math.hypot(x - 100, y - 100)));
  assert.ok(Math.abs(far - 50) < 3, `${far}`);
});

test("two drops close by run into one; far apart they stay two", () => {
  const between = (gap: number): number => fieldOf([{ x: 100 - gap / 2, y: 100, r: 30 },
    { x: 100 + gap / 2, y: 100, r: 30 }], 41, 41, 5)[20 * 41 + 20]!;
  assert.ok(between(68) >= LEVEL);
  assert.ok(between(110) < LEVEL);
});

test("the drops give way to a finger and fall when refused", () => {
  const calm = { width: 400, height: 800, time: 0, finger: null, stir: false, drain: 0 };
  const run = (forces: Parameters<typeof step>[1], frames = 120) => {
    const blobs = newBlobs(400, 800);
    for (let at = 0; at < frames; at += 1) step(blobs, forces, 1 / 60);
    return blobs;
  };
  const rest = run(calm);
  const finger = { x: rest[0]!.x + 20, y: rest[0]!.y + 20 };
  const pushed = run({ ...calm, finger })[0]!;
  assert.ok(Math.hypot(pushed.x - finger.x, pushed.y - finger.y) > Math.hypot(20, 20) + 10);
  assert.ok(run({ ...calm, drain: 0.9 }, 40).every((blob, at) => blob.y >= rest[at]!.y - 30));
});

test("the end: paint spreads first, then opens to nothing over the whole window", () => {
  assert.deepEqual(splashAt(0), { paint: 0, hole: 0 });
  assert.equal(splashAt(0.42).paint, 1);
  assert.ok(splashAt(0.42).hole < 0.01);
  assert.equal(splashAt(1).hole, 1);
});

test("a next step bursts only when something sent led to it, once, and only in Vivid", (t) => {
  let bursts = 0;
  const canvas = { getContext: () => ({}), setAttribute: () => {}, remove: () => {}, className: "" };
  Object.assign(globalThis, {
    requestAnimationFrame: () => 0, window: { innerWidth: 400, innerHeight: 800 },
    document: { createElement: () => canvas, body: { append: () => { bursts += 1; } } },
  });
  t.after(() => Object.assign(globalThis, { requestAnimationFrame: undefined, window: undefined,
    document: undefined }));
  t.after(() => setMotion(null));
  setMotion("vivid");
  moved();
  assert.equal(bursts, 0, "nothing was sent");
  sendingNow();
  refused(false);
  moved();
  assert.equal(bursts, 0, "refused");
  sendingNow();
  moved();
  moved();
  assert.equal(bursts, 1);
  sendingNow();
  splash();
  moved();
  assert.equal(bursts, 2, "the set-up's own burst is not doubled");
  for (const quiet of ["minimal", "off"] as const) {
    setMotion(quiet);
    sendingNow();
    moved();
  }
  assert.equal(bursts, 2);
});
