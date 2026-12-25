import assert from "node:assert/strict";
import { test } from "node:test";
import { screen, board } from "./settings.ts";

test("not connected yet: nothing to render, so the shell says the page isn't ready", () => {
  assert.deepEqual([screen, board], [null, null]);
});
