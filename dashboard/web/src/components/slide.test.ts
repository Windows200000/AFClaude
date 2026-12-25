import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { PAINT_PACE as P } from "../ooze.ts";
import { setMotion } from "../motion.ts";
import { mount } from "../testing/mount.ts";
import { knobPose, liquidShapes, momentAt, STEP_MS, travel, turned } from "./slide.ts";
import { SlideTrack } from "./slideSwitch.ts";

const rest = { p: 0, pv: 0, m: 0, mv: 0 };
const points = (shape: string): [number, number][] => shape.slice(8, -1).split(", ")
  .map((pair) => pair.split(" ").map((value) => parseFloat(value)) as [number, number]);

test("the knob runs ahead, the colour follows within about a third of a second (D-566)", () => {
  const frames = travel(rest, 1, "vivid");
  const at = (ms: number) => momentAt(frames, ms);
  assert.ok(at(120 * P).p > at(120 * P).m);
  assert.ok(at(200 * P).m > 0.4 && at(200 * P).m < 0.8, "still pouring");
  assert.ok(at(450 * P).m > 0.93);
  assert.ok((frames.length - 1) * STEP_MS < 900 * P);
  assert.ok(frames.some((moment) => moment.p > 1.02), "runs past and wobbles");
  assert.ok(knobPose(at(100 * P), 1).sx > 1.2, "drawn out while fast");
  assert.deepEqual(knobPose(frames.at(-1)!, 1), { x: 1, sx: 1, sy: 1 });
});

test("turning round in the middle: the knob and both outlines start where they are", () => {
  const frames = travel(rest, 1, "vivid");
  const middle = momentAt(frames, 150 * P);
  const back = travel(turned(middle), 0, "vivid");
  assert.equal(back[0]!.p, middle.p);
  assert.ok(back[1]!.p > middle.p, "it first runs on, then comes back");
  assert.ok(back.every((moment, at) => at === 0 || Math.abs(moment.p - back[at - 1]!.p) < 0.1 / P), "no jump");
  // the colour that was coming is now the one going, and has the same outline: what one covered, the other does
  const before = liquidShapes(100, 32, middle, 1, 7);
  const after = liquidShapes(100, 32, back[0]!, -1, 7);
  const xs = (shape: string) => points(shape).map(([x]) => x);
  const edge = (shape: string, pick: (...values: number[]) => number) => pick(...xs(shape).filter((x) => x > 0 && x < 100));
  assert.ok(Math.abs(edge(before.inside, Math.max) - edge(after.outside, Math.max)) < 1.5);
  assert.ok(Math.abs(edge(before.outside, Math.min) - edge(after.inside, Math.min)) < 1.5);
});

test("the old colour is all there at the start, the new one at the end, with empty glass between them", () => {
  const start = liquidShapes(100, 32, rest, 1, 1);
  assert.ok(points(start.inside).every(([x]) => x <= 0));
  assert.ok(Math.min(...points(start.outside).map(([x]) => x)) <= 0);
  const half = liquidShapes(100, 32, { p: 0.5, pv: 0, m: 0.5, mv: 2 }, 1, 1);
  assert.ok(Math.min(...points(half.outside).map(([x]) => x)) - Math.max(...points(half.inside).map(([x]) => x)) > 20);
  const end = liquidShapes(100, 32, { ...rest, m: 1 }, 1, 1);
  assert.ok(Math.max(...points(end.inside).map(([x]) => x)) >= 100);
  assert.ok(points(end.outside).every(([x]) => x >= 100));
});

test("a redraw of the page neither restarts nor cuts a movement; a change does move it", async () => {
  setMotion("vivid");
  const view = mount(h(SlideTrack, { level: "dark", knob: "right" }));
  const made: { cancelled: boolean }[] = [];
  const animate = () => {
    const animation = { cancelled: false, playState: "running", currentTime: 100, cancel() { this.cancelled = true; } };
    made.push(animation);
    return animation;
  };
  const part = () => ({ animate, offsetWidth: 26, offsetLeft: 3 });
  const track = view.root.all().find((element) => element.className === "sw-track")!;
  Object.assign(track, { animate, clientWidth: 100, clientHeight: 32, querySelector: part });
  await view.redraw(h(SlideTrack, { level: "light", knob: "left" }));
  assert.equal(made.length, 4);
  await view.redraw(h(SlideTrack, { level: "light", knob: "left" }));
  assert.equal(made.length, 4);
  assert.ok(made.every((animation) => !animation.cancelled));
  await view.redraw(h(SlideTrack, { level: "dark", knob: "right" }));
  assert.equal(made.length, 8);
  assert.ok(made.slice(0, 4).every((animation) => animation.cancelled));
  setMotion(null);
});
