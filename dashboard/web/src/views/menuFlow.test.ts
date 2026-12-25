import assert from "node:assert/strict";
import { test } from "node:test";
import { cornerAt, DRAIN_MS } from "../components/menuFlow.ts";

test("the menu drains into the corner beside the paperclip", () => {
  const menu = { left: 100, top: 200, width: 208, height: 260 };
  assert.deepEqual(cornerAt(menu, { left: 260, top: 470, width: 44, height: 44 }), { right: 1, bottom: 1 });
  assert.deepEqual(cornerAt(menu, { left: 260, top: 140, width: 44, height: 44 }), { right: 1, bottom: 0 });
  assert.ok(DRAIN_MS < 250);
});
