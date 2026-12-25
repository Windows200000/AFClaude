import assert from "node:assert/strict";
import { test } from "node:test";
import { DRAIN_MS, fromClip } from "../components/menuFlow.ts";

test("the menu opens from the paperclip's side of it, and reaches its far corner", () => {
  const menu = { left: 100, top: 200, width: 208, height: 260 };
  const below = fromClip(menu, { left: 260, top: 470, width: 44, height: 44 });
  assert.deepEqual([below.x, below.y], [182, 260]);
  assert.ok(below.reach >= Math.hypot(182, 260));
  assert.equal(fromClip(menu, { left: 260, top: 140, width: 44, height: 44 }).y, 0);
  assert.ok(DRAIN_MS < 250);
});
