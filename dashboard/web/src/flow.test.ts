import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { drainShapes, floodShapes, isOn } from "./flow.ts";

const size = { w: 120, h: 40 };
const points = (shape: string): [number, number][] => shape.slice(8, -1).split(", ")
  .map((pair) => pair.split(" ").map((value) => parseFloat(value)) as [number, number]);

test("the liquid starts at nothing where it was touched and ends over the whole button", () => {
  const shapes = floodShapes(size, { x: 30, y: 10 }, 1);
  const first = points(shapes[0]!);
  assert.ok(first.every(([x]) => x === 30), shapes[0]);
  const last = points(shapes.at(-1)!);
  const half = last.length / 2;
  assert.ok(last.slice(0, half).every(([x]) => x >= size.w) && last.slice(half).every(([x]) => x <= 0));
  // every step the same number of points, so the browser moves one into the next
  assert.equal(new Set(shapes.map((shape) => points(shape).length)).size, 1);
});

test("the front is uneven", () => {
  const middle = points(floodShapes(size, { x: 0, y: 20 }, 1)[2]!);
  const right = middle.slice(0, middle.length / 2).map(([x]) => x);
  assert.ok(Math.max(...right) - Math.min(...right) > 8);
});

test("draining goes from full to nothing, first where it was touched", () => {
  const shapes = drainShapes(size, { x: 0, y: 20 }, 2);
  const surface = (shape: string) => points(shape).slice(0, -2);
  assert.ok(surface(shapes[0]!).every(([, y]) => y < 0));
  assert.ok(surface(shapes.at(-1)!).every(([, y]) => y >= size.h));
  const half = surface(shapes[3]!);
  assert.ok(half[0]![1] > half.at(-1)![1]);
});

test("aria-current counts as on whatever it names", () => {
  assert.deepEqual([null, "false", "true", "page"].map(isOn), [false, false, true, true]);
});

test("everything that can be pressed has a look for the press, also without movement", async () => {
  const css = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  const rule = css.split("\n").find((line) => line.includes(":is(:active,[data-pressing])::before {")) ?? "";
  for (const kind of ["button", "summary", "a[href]", '[role="button"]']) assert.ok(rule.includes(kind), kind);
  // not gated by the animation setting: it is a tint, not a movement
  assert.ok(!rule.includes("data-motion"));
});
