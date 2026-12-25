import assert from "node:assert/strict";
import { test } from "node:test";
import { screen } from "./history.ts";

test("not connected yet: nothing to render, so the shell says the page isn't ready", () => {
  assert.deepEqual([screen], [null]);
});
