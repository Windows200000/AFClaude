// The guide behind "?": its steps, going back on letting go, and what does not count.
import assert from "node:assert/strict";
import { test } from "node:test";
import { caption, Guide, guideAllows, guideKeeps, readMs, SETUP_WORDS, WORDS, type Words } from "./guide.ts";

/** A guide on a clock of its own; `read` lets the words up now be read. */
function guided(words: Words = WORDS, strict = false) {
  let now = 0;
  const guide = new Guide(words, strict, () => now);
  return { guide, read: () => { now += guide.left; }, wait: (ms: number) => { now += ms; } };
}

test("hold, slide, shake: each step's words, then done", () => {
  const { guide, read } = guided();
  assert.equal(caption(guide.step, true), "Tap, then hold");
  assert.equal(caption(guide.step, false), "Hold your mouse still here");
  assert.equal(guide.opened("first", "touch"), WORDS.first);
  assert.equal(caption(guide.step, true), "Now slowly slide to here");
  guide.closed("moved", "touch");
  read();
  assert.equal(guide.opened("second", "touch"), WORDS.second);
  assert.equal(caption(guide.step, true), "Shake to pop it");
  read();
  guide.closed("burst", "touch");
  assert.equal(guide.step, "done");
  assert.deepEqual([WORDS.first, WORDS.second], ["Wow, so helpful!", "Interesting..."]);
});

test("while the words are read the caption stays and says to stay", () => {
  assert.equal(caption("second", true, true), "Keep holding");
  assert.equal(caption("shake", false, true), "Stay a moment");
});

test("letting go early goes back without a word; a mouse moving on is not letting go", () => {
  const { guide: touch, read } = guided();
  touch.opened("first", "touch");
  touch.closed("pop", "touch");
  assert.equal(touch.step, "first");
  touch.opened("first", "touch");
  read();
  touch.opened("second", "touch");
  touch.closed("pop", "touch");
  assert.equal(touch.step, "first");
  const { guide: mouse, read: mouseRead } = guided();
  mouse.opened("first", "mouse");
  mouse.closed("pop", "mouse");
  assert.equal(mouse.step, "second");
  mouseRead();
  mouse.opened("second", "mouse");
  mouse.closed("plain", "mouse");
  assert.equal(mouse.step, "second");
});

test("a tap and the keyboard are not the gesture; without a guide nothing is held back", () => {
  const guide = new Guide();
  assert.equal(guide.opened("first", "keys"), null);
  assert.equal(guide.opened("first", "keys"), null);
  assert.equal(guide.opened("second", "touch"), null, "not before the first");
  assert.equal(guide.step, "first");
  assert.equal(guideAllows({} as Element), true);
  assert.equal(guideKeeps({} as Element), false);
});

test("each step waits until its words can have been read", () => {
  assert.deepEqual([readMs("short"), readMs(SETUP_WORDS.first)], [700, 60 * SETUP_WORDS.first.length]);
  const { guide, wait } = guided(SETUP_WORDS, true);
  guide.opened("first", "touch");
  wait(readMs(SETUP_WORDS.first) - 1);
  assert.equal(guide.reading, true);
  assert.equal(guide.opened("second", "touch"), null, "too early");
  assert.equal(guide.step, "second");
  wait(1);
  assert.equal(guide.opened("second", "touch"), "Let's get back to the app");
  guide.closed("burst", "touch");
  assert.equal(guide.step, "first", "popped before it was read: from the start");
});

test("the set-up one starts over when let go before the end, with a finger and with a mouse", () => {
  for (const by of ["touch", "mouse"] as const) {
    const { guide, read } = guided(SETUP_WORDS, true);
    guide.opened("first", by);
    read();
    guide.opened("second", by);
    read();
    guide.closed("pop", by);
    assert.equal(guide.step, "first", by);
  }
});
