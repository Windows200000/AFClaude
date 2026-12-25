import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { applyHours, FAILED, hoursSample, HOURS_STATES, type HeldHours } from "../preview/hoursDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { dragged, Hours, keyed, type HoursActions } from "./hours.ts";
import {
  axisFor, busyOverlap, change, clash, DAYS, daysFor, DEFAULT_WEEK, everyDay, nextStart, sentence, sessionStarts,
  short, suggestion,
} from "./hoursModel.ts";

const NOW = "2026-12-21T13:00:00Z"; // a Monday, 14:00 in Berlin
const ZONE = "Europe/Berlin";
const nothing = (): void => {};
const ACTIONS: HoursActions = { set: nothing, zone: nothing, keep: nothing, undo: nothing, dismiss: nothing };
const sample = (state: Parameters<typeof hoursSample>[0]) => hoursSample(state, NOW, ZONE, false);
const page = (state: Parameters<typeof hoursSample>[0]): string =>
  render(h(Hours, { data: sample(state), actions: ACTIONS }) as VNode);

test("windows are whole sessions that may not run into each other, across the week too", () => {
  assert.deepEqual(sessionStarts({ start: 23 * 60, n: 2 }), [23 * 60, 28 * 60]);
  assert.deepEqual(change(DEFAULT_WEEK, ["mon"], { start: 23 * 60, n: 4 }).hasOwnProperty("week"), true);
  assert.deepEqual(change(DEFAULT_WEEK, ["tue"], { start: 6 * 60, n: 1 }), { clash: ["mon", "tue"] });
  assert.deepEqual(change(DEFAULT_WEEK, ["mon"], { start: 0, n: 1 }), { clash: ["sun", "mon"] });
});

test("no preview week runs into itself", () => {
  for (const { id } of HOURS_STATES) assert.equal(clash(sample(id).week), null, id);
});

test("alike days move together, one day alone, or all of them", () => {
  const data = sample("normal");
  assert.deepEqual(daysFor(data.week, "mon", "same"), ["mon", "tue"]);
  assert.deepEqual(daysFor(data.week, "mon", "day"), ["mon"]);
  assert.equal(daysFor(data.week, "mon", "week").length, DAYS.length);
});

test("the next start is the next session window's, and hours the owner is active in are found", () => {
  assert.deepEqual(nextStart(DEFAULT_WEEK, NOW, ZONE), { in: 0, day: "mon", minute: 23 * 60, until: 28 * 60 });
  assert.deepEqual(nextStart(DEFAULT_WEEK, "2026-12-21T01:00:00Z", ZONE),
    { in: 0, day: "mon", minute: 4 * 60, until: 9 * 60 });
  assert.equal(nextStart(everyDay(null), NOW, ZONE), null);
  const many = sample("many");
  assert.ok(busyOverlap(many.week, many.usual!, "thu") >= 60);
  assert.equal(busyOverlap(sample("normal").week, many.usual!, "sat"), 0);
});

test("a drag snaps to half hours and whole sessions; keys do the same", () => {
  const from = { start: 23 * 60, n: 2 };
  const width = 44 * 60; // a pixel is a minute
  const span = width;
  assert.deepEqual(dragged({ kind: "move", width, span, from }, -44), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "move", width, span, from }, 999), { start: 23.5 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "end", width, span, from }, 290), { start: 23 * 60, n: 3 });
  assert.deepEqual(dragged({ kind: "end", width, span, from }, -9999), { start: 23 * 60, n: 1 });
  assert.deepEqual(keyed(from, "ArrowLeft"), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(keyed(from, "ArrowUp"), { start: 23 * 60, n: 3 });
  assert.equal(keyed(from, "Delete"), null);
  assert.equal(keyed(from, "a"), undefined);
});

test("the field holds every window, at least a day, and never shrinks", () => {
  for (const { id } of HOURS_STATES) {
    const [from, to] = axisFor(sample(id).week);
    assert.ok(to - from >= 24 * 60, id);
    for (const hours of DAYS.flatMap((day) => sample(id).week[day] ?? [])) {
      assert.ok(hours.start >= from && hours.start + hours.n * 300 <= to, id);
    }
  }
  assert.deepEqual(axisFor(everyDay(null), [0, 44 * 60]), [0, 44 * 60]);
});

test("one sentence says what the chosen hours mean, and why they are not advised (D-479)", () => {
  const { week, usual } = sample("normal");
  assert.equal(short(22 * 60 + 30), "22³⁰");
  assert.equal(sentence(week, usual, ["wed"], "wed", "wed").text,
    "Tonight from 22³⁰, two sessions, done before you usually start.");
  const early = sentence(week, usual, ["fri"], "fri", "mon");
  assert.ok(early.warn && early.text.includes("Not advised: you usually use Claude then"), early.text);
  assert.ok(sentence(week, usual, ["sun"], "sun", "mon").text.startsWith("Sunday: off."));
  assert.equal(sentence(everyDay(null), usual, ["mon"], "mon", "mon").text,
    "AFClaude only works when you press Run.");
});

test("a small move out of the usual hours is recommended, and it helps", () => {
  const { week, usual } = sample("normal");
  const better = suggestion(week, usual!);
  assert.deepEqual(better, { days: ["mon", "tue"], hours: { start: 22.5 * 60, n: 2 }, by: -30 });
  assert.equal(suggestion(everyDay(null), usual!), null);
});

test("a row per day with a piece per session and its times, a count at its end; settings on demand (D-538)", () => {
  const normal = page("normal");
  assert.equal(normal.split('class="hr-segment"').length - 1, 10);
  assert.ok(normal.includes("Sunday: off. Press to change."));
  assert.ok(normal.includes("Start Mon, Tue at 22³⁰ instead"));
  assert.ok(!normal.includes("hr-stepper"), "a number is chosen only with My number");
  assert.ok(render(h(Hours, { data: { ...sample("normal"), lastHours: 0 }, actions: ACTIONS }) as VNode)
    .includes("Not advised: With this off"));
  assert.ok(page("empty").includes("only works when you press Run"));
  assert.ok(render(h(Hours, { data: hoursSample("normal", NOW, ZONE, true), actions: ACTIONS }) as VNode)
    .includes("nothing new starts"));
});

test("a change is saved and undone; a failed one leaves the hours and says so", () => {
  const held: HeldHours = { data: sample("normal"), before: null };
  const set = applyHours(held, { kind: "set", week: DEFAULT_WEEK, what: "x" });
  assert.deepEqual(set.data.week, DEFAULT_WEEK);
  assert.deepEqual(applyHours(set, { kind: "undo" }).data, held.data);
  const failed = applyHours(held, { kind: "set", week: DEFAULT_WEEK, what: "x" }, true);
  assert.deepEqual(failed.data.week, held.data.week);
  assert.equal(failed.data.problem, FAILED);
  assert.equal(applyHours(failed, { kind: "dismiss" }).data.problem, null);
});

test("the count at a day's end changes it and its alikes; a number of one's own; the reset warns first", async () => {
  const saved: string[] = [];
  const kept: unknown[] = [];
  const view = mount(h(Hours, { data: sample("normal"), actions: { ...ACTIONS, set: (_, what) => saved.push(what),
    keep: (key, value) => kept.push([key, value]) } }));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const button = (words: string) => view.root.all().find((node: FakeElement) => node.localName === "button"
    && (node.textContent === words || node.getAttribute("aria-label") === words))!;
  button("Monday: 2 sessions. Press to change.").dispatch("click");
  assert.deepEqual(saved, ["Mon, Tue: 23:00 to 14:00."]);
  button("+ session").dispatch("click");
  assert.equal(saved.length, 2);
  button("My number").dispatch("click");
  assert.deepEqual(kept, [["kept", 13]]);
  button("Back to every night 23 to 09").dispatch("click");
  await settle();
  assert.equal(saved.length, 2);
  assert.ok(view.text().includes("This changes"));
  button("Reset").dispatch("click");
  assert.equal(saved.length, 3);
});

test("with the simple rule nothing is kept for you, so it is not asked (D-538)", () => {
  const draw = (usageModel: string): string =>
    render(h(Hours, { data: { ...sample("normal"), usageModel }, actions: ACTIONS }) as VNode);
  assert.ok(draw("pacing").includes("Kept for you"));
  assert.ok(!draw("linear").includes("Kept for you"));
  assert.ok(draw("linear").includes("Last hours before the weekly usage reset"));
});
