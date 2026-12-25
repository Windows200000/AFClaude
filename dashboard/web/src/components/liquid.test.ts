// The liquid a tooltip comes out as: where its shapes are, early, on the way and at the end.
import assert from "node:assert/strict";
import { test } from "node:test";
import { POUR_MS, pourAlpha, pourShapes, TRAVEL_MS, type Ends, type Shape } from "./liquid.ts";

const ends: Ends = { from: { left: 100, top: 500, width: 90, height: 40 },
  bubble: { left: 60, top: 200, width: 240, height: 80 }, glass: { left: 60, top: 330, width: 200, height: 88 },
  last: null };

const highest = (shapes: readonly Shape[]): number => Math.min(...shapes.map((shape) => shape.y));

test("it swells at the element, shoots up, and divides into bubble and window", () => {
  assert.ok(highest(pourShapes(0.05, ends)) > 470, "at the element first");
  assert.ok(highest(pourShapes(0.25, ends)) < 420, "on its way");
  const last = pourShapes(0.55, ends);
  const sizes = last.filter((shape) => shape.w > 150).map((shape) => [Math.round(shape.x), Math.round(shape.y)]);
  assert.equal(sizes.length, 2, JSON.stringify(last));
  assert.ok(sizes.every(([x]) => Math.abs(x! - 170) < 20));
});

test("it is quick: what is underneath shows from the middle on, and the paint is gone soon after", () => {
  assert.ok(POUR_MS >= 260 && POUR_MS <= 320 && TRAVEL_MS <= POUR_MS);
  assert.deepEqual(pourAlpha(0.3), { under: 0, paint: 1 });
  assert.equal(pourAlpha(160 / POUR_MS).under, 1);
  assert.deepEqual(pourAlpha(0.7), { under: 1, paint: 0 });
});

test("from the one before it travels, and a bulge reaches out to meet it", () => {
  const over = { ...ends, last: { left: 20, top: 100, width: 200, height: 60 } };
  const start = pourShapes(0, over);
  assert.ok(highest(start) < 150, "starts where the last one stood");
  assert.ok(highest(pourShapes(0.2, over).filter((shape) => shape.y > 300)) < 495, "reached out of the element");
});
