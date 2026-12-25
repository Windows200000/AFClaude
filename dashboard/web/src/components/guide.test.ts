// The guide behind "?": its steps, going back on letting go, and what does not count.
import assert from "node:assert/strict";
import { test } from "node:test";
import { caption, Guide, guideAllows, guideKeeps, WORDS } from "./guide.ts";

test("hold, slide, shake: each step's words, then done", () => {
  const guide = new Guide();
  assert.equal(caption(guide.step, true), "Hold your finger here");
  assert.equal(caption(guide.step, false), "Hold your mouse still here");
  assert.equal(guide.opened("first", "touch"), WORDS.first);
  assert.equal(caption(guide.step, true), "Now slowly slide to here");
  guide.closed("moved", "touch");
  assert.equal(guide.opened("second", "touch"), WORDS.second);
  assert.equal(caption(guide.step, true), "Shake to pop it");
  guide.closed("burst", "touch");
  assert.equal(guide.step, "done");
  assert.deepEqual([WORDS.first, WORDS.second], ["Wow, so helpful!", "Interesting..."]);
});

test("letting go early goes back without a word; a mouse moving on is not letting go", () => {
  const touch = new Guide();
  touch.opened("first", "touch");
  touch.closed("pop", "touch");
  assert.equal(touch.step, "first");
  touch.opened("first", "touch");
  touch.opened("second", "touch");
  touch.closed("pop", "touch");
  assert.equal(touch.step, "first");
  const mouse = new Guide();
  mouse.opened("first", "mouse");
  mouse.closed("pop", "mouse");
  assert.equal(mouse.step, "second");
  mouse.opened("second", "mouse");
  mouse.closed("plain", "mouse");
  assert.equal(mouse.step, "second");
});

test("a tap and the keyboard are not the gesture; without a guide nothing is held back", () => {
  const guide = new Guide();
  assert.equal(guide.opened("first", "tap"), null);
  assert.equal(guide.opened("first", "keys"), null);
  assert.equal(guide.opened("second", "touch"), null, "not before the first");
  assert.equal(guide.step, "first");
  assert.equal(guideAllows({} as Element), true);
  assert.equal(guideKeeps({} as Element), false);
});
