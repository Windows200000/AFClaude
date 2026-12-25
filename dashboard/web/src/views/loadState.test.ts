import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { mount } from "../testing/mount.ts";
import { LoadState } from "./loadState.ts";

test("loading says so, as a status, with nothing to press", () => {
  const page = mount(h(LoadState, { load: "loading", what: "The people", onRetry: () => {} }));
  assert.ok(page.text().includes("Loading…"));
  assert.equal(page.root.querySelectorAll("button").length, 0);
});

test("failed names what is missing and reads again on a press", async () => {
  let asked = 0;
  const page = mount(h(LoadState, { load: "failed", what: "The people", onRetry: () => { asked += 1; } }));
  assert.ok(page.text().includes("The people could not be loaded."));
  await page.press(page.root.querySelectorAll("button")[0]!);
  assert.equal(asked, 1);
});
