// Reaching a marked word (D-465): the way to the bubble keeps it, and only a word rested on opens.
import assert from "node:assert/strict";
import { test } from "node:test";
import { bridgeOver, onTheWay } from "./keywords.ts";

const bubble = { left: 100, right: 360, top: 100, bottom: 240 };

test("between the thing and its bubble, a finger keeps the bubble; to the side it does not", () => {
  const thing = { x: 150, y: 420 };
  assert.ok(onTheWay(bubble, thing, { x: 150, y: 330 }), "straight up");
  assert.ok(onTheWay(bubble, thing, { x: 300, y: 260 }), "toward its far end");
  assert.ok(!onTheWay(bubble, thing, { x: 290, y: 410 }), "sideways, to the next thing");
  assert.ok(!onTheWay(bubble, thing, { x: 150, y: 520 }), "away from it");
  assert.ok(onTheWay({ ...bubble, top: 500, bottom: 640 }, thing, { x: 170, y: 470 }), "one below the thing");
  assert.ok(!onTheWay(bubble, { x: 50, y: 150 }, { x: 80, y: 150 }), "level with it there is no way to speak of");
});

test("the way from a bubble to its thing covers the gap and nothing of the thing itself", () => {
  const anchor = { left: 100, right: 300, top: 200, bottom: 260 };
  const above = (bottom: number) => ({ left: 80, right: 320, top: 100, bottom });
  assert.equal(bridgeOver(above(194), anchor), 6);
  assert.equal(bridgeOver({ left: 80, right: 320, top: 284, bottom: 340 }, anchor), 24, "below it");
  assert.equal(bridgeOver(above(210), anchor), 0, "over a part of it");
  assert.equal(bridgeOver(above(120), anchor), 28, "never a wide one");
});
