import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { applyHours, FAILED, hoursSample, HOURS_STATES, type HeldHours } from "../preview/hoursDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { AXIS, dragged, Hours, keyed, type HoursActions } from "./hours.ts";
import {
  busyOverlap, change, clash, DAYS, daysFor, DEFAULT_WEEK, everyDay, nextStart, sessionStarts,
} from "./hoursModel.ts";

const NOW = "2026-12-21T13:00:00Z"; // a Monday, 14:00 in Berlin
const ZONE = "Europe/Berlin";
const nothing = (): void => {};
const ACTIONS: HoursActions = { set: nothing, zone: nothing, undo: nothing, dismiss: nothing };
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
  const width = AXIS; // a pixel is a minute
  assert.deepEqual(dragged({ kind: "move", width, from }, -44), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "move", width, from }, 999), { start: 23.5 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "end", width, from }, 290), { start: 23 * 60, n: 3 });
  assert.deepEqual(dragged({ kind: "end", width, from }, -9999), { start: 23 * 60, n: 1 });
  assert.deepEqual(keyed(from, "ArrowLeft"), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(keyed(from, "ArrowUp"), { start: 23 * 60, n: 3 });
  assert.equal(keyed(from, "Delete"), null);
  assert.equal(keyed(from, "a"), undefined);
});

test("every state says what AFClaude will really do", () => {
  for (const { id } of HOURS_STATES) assert.ok(page(id).includes("Times in"), id);
  assert.ok(page("normal").includes("Holding until today 23:00"));
  assert.ok(page("normal").includes("starts later in that session"));
  assert.ok(page("empty").includes("No hours set"));
  assert.ok(page("many").includes("may work"));
  assert.ok(render(h(Hours, { data: hoursSample("normal", NOW, ZONE, true), actions: ACTIONS }) as VNode)
    .includes("Nothing new starts"));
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

test("pressing a length changes the chosen day and its alikes; the reset warns first", async () => {
  const saved: string[] = [];
  const view = mount(h(Hours, { data: sample("normal"), actions: { ...ACTIONS, set: (_, what) => saved.push(what) } }));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const button = (words: string) => view.root.all().find((node: FakeElement) => node.localName === "button"
    && node.textContent === words)!;
  button("3 × 5 h").dispatch("click");
  assert.deepEqual(saved, ["Mon, Tue: 23:00 to 14:00."]);
  button("Back to the default").dispatch("click");
  await settle();
  assert.equal(saved.length, 1);
  assert.ok(view.text().includes("This changes"));
  button("Reset").dispatch("click");
  assert.equal(saved.length, 2);
});

test("the chips that are always there come first: the alike one comes and goes and moves nothing", () => {
  const html = page("normal");
  assert.ok(html.includes(" alike<"));
  assert.ok(html.indexOf(">Every day<") < html.indexOf(" alike<"));
});
