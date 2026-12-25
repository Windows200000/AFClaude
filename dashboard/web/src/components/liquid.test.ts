// The liquid a tooltip comes out as: its outline early, on the way and at the end, how long it takes, going on
// from where the paint is, and the slack that keeps a held finger's unrest out of the bubble.
import assert from "node:assert/strict";
import { test } from "node:test";
import { BURST, follow, Wobble } from "./drop.ts";
import { CLOSE_MS, closeTime, closing, flowOutline, OPEN_MS, oozeOutline, opening, openTime, sheets,
  type Ends, type Outline } from "./liquid.ts";

const ends: Ends = { from: { left: 100, top: 500, width: 90, height: 40 },
  bubble: { left: 60, top: 200, width: 240, height: 80 } };
const below: Ends = { from: { left: 100, top: 100, width: 90, height: 40 },
  bubble: { left: 60, top: 320, width: 240, height: 80 } };

const ys = (outline: Outline): number[] => outline.map((at) => at.y);
const xs = (outline: Outline): number[] => outline.map((at) => at.x);
const width = (outline: Outline): number => Math.max(...xs(outline)) - Math.min(...xs(outline));
const furthest = (one: Outline, other: Outline): number =>
  Math.max(...one.map((at, index) => Math.hypot(at.x - other[index]!.x, at.y - other[index]!.y)));

test("a drop at the element first, then it creeps over and oozes out into the bubble, above or below", () => {
  for (const [given, way] of [[ends, -1], [below, 1]] as const) {
    const first = oozeOutline(0, given);
    assert.ok(width(first) < 40 && Math.max(...ys(first)) - Math.min(...ys(first)) < 40, "a drop");
    const edge = way < 0 ? given.from.top : given.from.top + given.from.height;
    assert.ok(ys(first).every((y) => Math.abs(y - edge) < 20), "at the element's edge");
    const last = oozeOutline(1, given);
    assert.equal(Math.round(Math.min(...xs(last))), 60);
    assert.equal(Math.round(Math.max(...xs(last))), 300);
    assert.equal(Math.round(Math.min(...ys(last))), given.bubble.top);
    assert.equal(Math.round(Math.max(...ys(last))), given.bubble.top + 80);
  }
});

test("it moves in one unbroken way: no step of a sixtieth of its time throws any place far", () => {
  for (let step = 1; step <= 40; step += 1) {
    const moved = furthest(oozeOutline((step - 1) / 40, ends), oozeOutline(step / 40, ends));
    assert.ok(moved < 55, `${step}: ${moved}`);
  }
  // uneven: the two sides do not spread alike
  const half = oozeOutline(0.4, ends);
  const middle = ends.bubble.left + ends.bubble.width / 2;
  // a row's left place and its right one, from the two ends of the list
  const lopsided = half.slice(0, half.length / 2).map((at, index) =>
    Math.abs((middle - at.x) - (half[half.length - 1 - index]!.x - middle)));
  assert.ok(Math.max(...lopsided) > 8, `${Math.max(...lopsided)}`);
});

test("slow and flowing, by size, and back somewhat quicker; the words are there by half the way", () => {
  for (const [w, h] of [[80, 30], [260, 70], [320, 260]] as const) {
    const box = { left: 0, top: 0, width: w, height: h };
    assert.ok(openTime(box) >= 450 && openTime(box) <= 700);
    assert.ok(closeTime(box) >= 300 && closeTime(box) <= 400 && closeTime(box) < openTime(box));
  }
  assert.ok(openTime({ left: 0, top: 0, width: 320, height: 200 }) > openTime({ left: 0, top: 0, width: 90, height: 30 }));
  assert.ok(OPEN_MS.least >= 450 && CLOSE_MS.most <= 400);
  assert.deepEqual(sheets(0), { veil: 1, paint: 1 });
  assert.equal(sheets(0.5).veil, 0);
  assert.deepEqual(sheets(1), { veil: 0, paint: 0 });
  assert.ok(width(oozeOutline(0.5, ends)) > 0.85 * ends.bubble.width, "and the bubble all but there");
});

test("broken off, it turns round where it is; another one goes on from that paint: no jump", () => {
  const out = opening(ends, null);
  const at = { outline: out.outline(0.3), out: out.out(0.3) };
  const back = closing(ends, at);
  assert.ok(furthest(back.outline(0), at.outline) < 1);
  assert.equal(back.out(0), at.out);
  assert.ok(furthest(back.outline(1), oozeOutline(0, ends)) < 1, "into the element");
  const next: Ends = { from: below.from, bubble: below.bubble };
  const on = opening(next, at);
  assert.ok(furthest(on.outline(0), at.outline) < 1);
  assert.ok(furthest(on.outline(1), oozeOutline(1, next)) < 1);
  // flows over: the places nearest the goal are ahead
  const from = oozeOutline(1, ends);
  const to = oozeOutline(1, below);
  const half = flowOutline(from, to, 0.4);
  assert.ok(Math.max(...ys(half)) < 400 && Math.min(...ys(half)) > 200 && width(half) < 180, "gathered on the way");
});

test("a held finger's unrest does not move the bubble, a real shake still counts", () => {
  let rest = follow({ x: 100, y: 100 }, { x: 100, y: 100 }, 7);
  const start = rest;
  const shake = new Wobble();
  for (let step = 0; step < 40; step += 1) {
    const at = { x: 100 + (step % 2 === 0 ? 3 : -3), y: 100 + (step % 3) };
    assert.equal(shake.add(at.x, at.y, step * 16), false);
    rest = follow(rest, at, 7);
  }
  assert.equal(rest, start);
  assert.ok(shake.energy(640) < BURST / 5);
  // a slide is followed, on a short string
  assert.equal(follow(start, { x: 200, y: 100 }, 7).x, 193);
  const hard = new Wobble();
  const burst = Array.from({ length: 40 }, (_, step) => hard.add(step % 4 < 2 ? 60 : 140, 100, step * 40));
  assert.ok(burst.includes(true));
});
