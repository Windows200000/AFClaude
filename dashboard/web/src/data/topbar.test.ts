import assert from "node:assert/strict";
import { test } from "node:test";
import { useShellState } from "./topbar.ts";

test("not connected yet: nothing to render, so the shell says the page isn't ready", () => {
  assert.deepEqual([useShellState], [null]);
});
