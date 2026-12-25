import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { setMotion } from "../motion.ts";
import { covered } from "../themeTurn.ts";
import { mount } from "../testing/mount.ts";
import { bulbFrames, ThemeBulb } from "./themeBulb.ts";

test("the glass fills to dark and drains to light, as a moving surface", () => {
  for (const to of ["dark", "light"] as const) {
    const frames = bulbFrames(to, "vivid", 3).map((frame) => covered(String(frame.clipPath), 22, 22));
    assert.deepEqual([frames[0], frames.at(-1)], to === "dark" ? [0, 169] : [169, 0]);
    assert.ok(frames.some((count) => count > 20 && count < 150), "partly full on the way");
  }
});

test("minimal crossfades", () => {
  assert.deepEqual(bulbFrames("light", "minimal", 1).map((frame) => frame.opacity), [1, 0]);
});

test("a press moves it, another in the middle turns it round; off changes at once", async () => {
  setMotion("vivid");
  const view = mount(h(ThemeBulb, { theme: "light" }));
  const made: { playState: string; reversed: number; cancelled: boolean }[] = [];
  const paint = view.root.all().find((element) => element.className === "bulb-paint")!;
  Object.assign(paint, { animate: () => {
    const movement = { playState: "running", reversed: 0, cancelled: false,
      reverse() { this.reversed += 1; }, cancel() { this.cancelled = true; } };
    made.push(movement);
    return movement;
  } });
  await view.redraw(h(ThemeBulb, { theme: "dark" }));
  await view.redraw(h(ThemeBulb, { theme: "light" }));
  assert.deepEqual([made.length, made[0]!.reversed], [1, 1]);
  made[0]!.playState = "finished";
  await view.redraw(h(ThemeBulb, { theme: "dark" }));
  assert.equal(made.length, 2);
  setMotion("off");
  await view.redraw(h(ThemeBulb, { theme: "light" }));
  assert.deepEqual([made.length, made[1]!.cancelled], [2, true]);
  setMotion(null);
});
