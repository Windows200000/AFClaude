import assert from "node:assert/strict";
import { test } from "node:test";
import { duration, empty, flowWay, full, gone, liquid, overMiddle, shapes, sideFacing, SPOTS, STEP_MS, washWay,
  type Liquid, type Origin, type Paint, type Size } from "./ooze.ts";

type Point = [number, number];
const points = (shape: string): Point[] => shape.slice(8, -1).split(", ")
  .map((pair) => pair.split(" ").map((value) => parseFloat(value)) as Point);

function inside(outline: readonly Point[], x: number, y: number): boolean {
  let found = false;
  outline.forEach(([ax, ay], at) => {
    const [bx, by] = outline[(at + 1) % outline.length]!;
    if (ay > y !== by > y && x < ax + (bx - ax) * (y - ay) / (by - ay)) found = !found;
  });
  return found;
}

/** The share of the button under the paint. */
function covered(shape: string, { w, h }: Size): number {
  const outline = points(shape);
  let hit = 0;
  for (let i = 0; i < 40; i += 1) {
    for (let j = 0; j < 20; j += 1) {
      if (inside(outline, (i + 0.5) * w / 40, (j + 0.5) * h / 20)) hit += 1;
    }
  }
  return hit / 800;
}

const SIZES: readonly Size[] = [{ w: 44, h: 44 }, { w: 120, h: 40 }, { w: 350, h: 56 }];
const corner = { x: 0, y: 1 };
const run = (of: Liquid, from: Paint, to: Paint, seed = 1) =>
  shapes(of, flowWay(of, from, to, duration(of.size), seed));

test("from every spot the paint starts there, and going back that is where it is last", () => {
  for (const size of SIZES) {
    for (const spot of SPOTS) {
      const of = liquid(size, spot, 3);
      const near: Point = [0.5 + spot.x * (size.w - 1), 0.5 + spot.y * (size.h - 1)];
      for (const way of [run(of, empty(of), full(of), 3), run(of, full(of), empty(of), 4)]) {
        // the last of the way that shows a share between nothing and a third: the spot is under it
        const small = way.filter((shape) => covered(shape, size) > 0.07 && covered(shape, size) < 0.4);
        assert.ok(small.length > 0 && small.every((shape) => inside(points(shape), ...near)),
          `${spot.x},${spot.y} on ${size.w}`);
      }
      assert.equal(covered(run(of, empty(of), full(of), 3).at(-1)!, size), 1);
    }
  }
});

test("in one movement from nothing to all: never back, never resting, wet at once", () => {
  for (const size of SIZES) {
    for (const seed of [1, 2, 3, 4]) {
      const of = liquid(size, corner, seed);
      const shares = run(of, empty(of), full(of), seed).map((shape) => covered(shape, size));
      assert.equal(shares[0], 0);
      assert.equal(shares.at(-1), 1);
      assert.ok(shares[5]! > 0, `wet within 80 ms: ${size.w}`);
      const all = shares.findIndex((share) => share === 1);
      shares.slice(1, all + 1).forEach((share, at) => assert.ok(share >= shares[at]!, "never back"));
      // no plateau: it gains in every tenth of a second until it is there
      for (let at = 6; at <= all; at += 6) assert.ok(shares[at]! > shares[at - 6]!, `rests at ${at}: ${size.w}`);
      assert.ok(all * STEP_MS > 250, "slow enough to be seen");
    }
  }
});

test("all shapes of a way have the same number of points, so the browser moves one into the next", () => {
  const of = liquid(SIZES[2]!, corner, 5);
  assert.equal(new Set(run(of, empty(of), gone(of), 1).map((shape) => points(shape).length)).size, 1);
});

test("a wash comes over the button and goes back to its spot, without resting at the top", () => {
  for (const size of SIZES) {
    const of = liquid(size, corner, 3);
    const way = shapes(of, washWay(of, empty(of), 1200, 3));
    const shares = way.map((shape) => covered(shape, size));
    assert.equal(shares[0], 0);
    assert.equal(shares.at(-1), 0);
    assert.ok(Math.max(...shares) > 0.9);
    assert.ok(inside(points(way.at(-8)!), 0.5, size.h - 0.5), "last at the spot");
    assert.ok(shares.filter((share) => share === 1).length < way.length / 3, "no rest at the top");
  }
});

test("tongues, not a front: the edge is uneven, and two seeds differ", () => {
  const of = liquid(SIZES[2]!, "left", 1);
  const way = flowWay(of, empty(of), full(of), 800, 1);
  const front = points(shapes(of, way)[12]!).slice(of.across.length);
  const xs = front.filter(([, y]) => y > 0 && y < 56).map(([x]) => x);
  assert.ok(Math.max(...xs) - Math.min(...xs) > 12);
  const other = liquid(SIZES[2]!, "left", 2);
  assert.notEqual(shapes(other, flowWay(other, empty(other), full(other), 800, 2))[12], shapes(of, way)[12]);
  assert.equal(shapes(of, flowWay(of, empty(of), full(of), 800, 1))[12], shapes(of, way)[12], "a seed repeats");
});

test("turning round goes on from where the paint is", () => {
  const of = liquid(SIZES[1]!, corner, 4);
  const into = flowWay(of, empty(of), full(of), 800, 1);
  const middle = into[14]!;
  const back = flowWay(of, middle, empty(of), 800, 2);
  assert.deepEqual(back[0], middle);
  assert.equal(covered(shapes(of, back).at(-1)!, of.size), 0);
});

test("a choice leaves through the side facing the new one and enters through the one facing the old", () => {
  const box = (left: number, top: number) => ({ left, top, w: 100, h: 40 });
  assert.equal(sideFacing(box(0, 0), box(120, 0)), "left");
  assert.equal(sideFacing(box(120, 0), box(0, 4)), "right");
  assert.equal(sideFacing(box(240, 0), box(0, 50)), "top");
  assert.equal(sideFacing(box(0, 50), box(240, 0)), "bottom");
  const size = { w: 100, h: 40 };
  // old on the left, new on the right: both flow to the right
  for (const [origin, first, last] of [["left", [3, 20], [97, 20]], ["right", [97, 20], [3, 20]],
    ["top", [50, 2], [50, 38]], ["bottom", [50, 38], [50, 2]]] as [Origin, Point, Point][]) {
    const of = liquid(size, origin, 6);
    const entering = points(run(of, empty(of), full(of))[6]!);
    assert.ok(inside(entering, ...first) && !inside(entering, ...last), `in from ${String(origin)}`);
    const way = run(of, full(of), gone(of));
    const leaving = points(way[Math.round(way.length / 4)]!);
    assert.ok(!inside(leaving, ...first) && inside(leaving, ...last), `out away from ${String(origin)}`);
    assert.equal(overMiddle(of, empty(of)), false);
  }
});

test("one movement is worked out quickly enough for a touch", () => {
  const of = liquid({ w: 350, h: 56 }, corner, 1);
  run(of, empty(of), full(of));
  const times = [1, 2, 3, 4, 5].map(() => {
    // the processor's time, not the clock's: other work on the machine doesn't count
    const began = process.cpuUsage();
    run(of, empty(of), full(of));
    const used = process.cpuUsage(began);
    return (used.user + used.system) / 1000;
  }).sort((a, b) => a - b);
  console.log(`one movement of a wide button: ${times[2]!.toFixed(1)} ms`);
  assert.ok(times[2]! < 25);
});
