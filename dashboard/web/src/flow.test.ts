import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { cornerFor, isOn, paintShape, spring, springAt, washWay } from "./flow.ts";

const size = { w: 120, h: 40 };
const points = (shape: string): [number, number][] => shape.slice(8, -1).split(", ")
  .map((pair) => pair.split(" ").map((value) => parseFloat(value)) as [number, number]);
const front = (shape: string) => points(shape).slice(1, -1);

test("the paint comes from the corner nearest the finger, without one from the bottom left", () => {
  assert.deepEqual(cornerFor(size, { x: 100, y: 5 }), { right: 1, bottom: 0 });
  assert.deepEqual(cornerFor(size, null), { right: 0, bottom: 1 });
});

test("none of it, all of it, and between them a slanted front that leads at the corner's edge", () => {
  const corner = { right: 0, bottom: 1 } as const;
  assert.ok(front(paintShape(size, corner, 0, 1)).every(([x]) => x <= 0));
  assert.ok(front(paintShape(size, corner, 1, 1)).every(([x]) => x >= size.w));
  const half = front(paintShape(size, corner, 0.5, 1));
  const at = (y: number) => half.reduce((best, point) => Math.abs(point[1] - y) < Math.abs(best[1] - y) ? point : best);
  assert.ok(at(size.h)[0] - at(0)[0] > 25, "further along the bottom");
  // every shape the same number of points, so the browser moves one into the next
  assert.equal(new Set([0, 0.3, 1].map((k) => points(paintShape(size, corner, k, 2)).length)).size, 1);
});

test("turning round starts where the paint is, at its speed", () => {
  const way = spring({ k: 0, v: 0 }, 1, 15);
  const middle = way[12]!;
  assert.ok(middle.k > 0.3 && middle.k < 0.8 && middle.v > 0);
  const back = spring(middle, 0, 15);
  assert.deepEqual(back[0], middle);
  assert.ok(back[1]!.k > middle.k, "no jerk: it first runs on");
  assert.equal(back.at(-1)!.k, 0);
  assert.ok(Math.abs(springAt(middle, 0, 15, 8).k - middle.k) < 0.06);
});

test("a wash fills the whole button and drains, in one way", () => {
  const way = washWay({ k: 0.2, v: 1 });
  assert.equal(way[0]!.k, 0.2);
  assert.ok(way.some((level) => level.k > 0.95));
  assert.equal(way.at(-1)!.k, 0);
  assert.ok(way.every((level, at) => at === 0 || Math.abs(level.k - way[at - 1]!.k) < 0.15));
});

test("aria-current counts as on whatever it names", () => {
  assert.deepEqual([null, "false", "true", "page"].map(isOn), [false, false, true, true]);
});

test("everything that can be pressed has a look for the press, also without movement", async () => {
  const css = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  const rule = css.split("\n").find((line) => line.includes(":is(:active,[data-pressing])::before {")) ?? "";
  for (const kind of ["button", "summary", "a[href]", '[role="button"]']) assert.ok(rule.includes(kind), kind);
  // only where nothing moves: elsewhere the paint that starts with the touch is the press's look
  assert.ok(rule.startsWith(':root[data-motion="off"] '));
});
