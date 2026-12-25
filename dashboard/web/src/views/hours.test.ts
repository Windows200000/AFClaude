import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { applyHours, FAILED, hoursSample, HOURS_STATES, type HeldHours } from "../preview/hoursDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { dragged, Hours, keyed, typedStart, type HoursActions } from "./hours.ts";
import {
  bars, busyOverlap, change, clash, DAYS, daysFor, DEFAULT_WEEK, everyDay, lastStart, nextStart, SCALE_FROM,
  SCALE_TO, sentence, sessionStarts, shadowsOn, short, span, stopped, suggestion, usualOn, type Week,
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
  // Sunday's row runs into Monday's: the week wraps around
  assert.deepEqual(change({ ...DEFAULT_WEEK, mon: { start: 9 * 60, n: 1 } }, ["sun"], { start: 33 * 60, n: 1 }),
    { clash: ["mon", "sun"] });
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
  assert.deepEqual(nextStart(DEFAULT_WEEK, NOW, ZONE),
    { row: "mon", in: 0, day: "mon", minute: 23 * 60, until: 28 * 60 });
  assert.deepEqual(nextStart(DEFAULT_WEEK, "2026-12-21T01:00:00Z", ZONE),
    { row: "sun", in: 0, day: "mon", minute: 4 * 60, until: 9 * 60 });
  assert.equal(nextStart(everyDay(null), NOW, ZONE), null);
  const many = sample("many");
  assert.ok(busyOverlap(many.week, many.usual!, "thu") >= 60);
  assert.equal(busyOverlap(sample("normal").week, many.usual!, "sat"), 0);
});

test("a row runs from 08:00 to 16:00 the next day, midnight in its middle (D-583)", () => {
  assert.equal(SCALE_TO - SCALE_FROM, 32 * 60);
  assert.equal(24 * 60 - SCALE_FROM, SCALE_TO - 24 * 60);
  assert.equal(lastStart(2), 30 * 60);
  for (const { id } of HOURS_STATES) {
    for (const hours of DAYS.flatMap((day) => sample(id).week[day] ?? [])) {
      assert.ok(hours.start >= SCALE_FROM && hours.start <= lastStart(hours.n), id);
    }
  }
  assert.equal(span({ start: 26 * 60, n: 1 }), "02:00 (next day) to 07:00");
  assert.deepEqual(bars({ ...everyDay(null), mon: { start: 8 * 60, n: 1 } })[0], [{ from: 0, to: 300 / 1920 - 0.01 }]);
  const usual = usualOn(sample("normal").usual!, "mon");
  assert.deepEqual(usual.slice(0, 2), [[8 * 60, 12 * 60], [17 * 60, 22.5 * 60]]);
  assert.deepEqual(usual.at(-1), [32 * 60, 36 * 60]);
});

test("the other rows' sessions show as shadows, around midnight and from Sunday to Monday (D-582)", () => {
  const week: Week = { ...everyDay(null), sun: { start: 26 * 60, n: 2 }, mon: { start: 13 * 60, n: 1 } };
  // Sunday's row from 02:00 on Monday to 12:00: on Monday's row from its beginning
  assert.deepEqual(shadowsOn(week, "mon"), [{ day: "sun", pieces: [[8 * 60, 12 * 60]] }]);
  // and Monday 13:00 to 18:00 is 37:00 on Sunday's row, cut at its end
  assert.deepEqual(shadowsOn(week, "sun"), [{ day: "mon", pieces: [[37 * 60, 40 * 60]] }]);
  assert.deepEqual(shadowsOn(week, "wed"), []);
  // a night's end reaches into the next morning
  assert.deepEqual(shadowsOn({ ...everyDay(null), tue: { start: 23 * 60, n: 2 } }, "wed"),
    [{ day: "tue", pieces: [[8 * 60, 9 * 60]] }]);
});

test("a drag stops where another day's hours begin", () => {
  const week: Week = { ...everyDay(null), mon: { start: 23 * 60, n: 2 }, tue: { start: 10 * 60, n: 1 } };
  const from = week.mon!;
  assert.deepEqual(stopped(week, ["mon"], from, { start: 30 * 60, n: 2 }),
    { hours: { start: 24 * 60, n: 2 }, by: ["mon", "tue"] });
  assert.deepEqual(stopped(week, ["mon"], from, { start: 12 * 60, n: 2 }),
    { hours: { start: 12 * 60, n: 2 }, by: null });
  assert.deepEqual(stopped(week, ["mon"], from, { start: 23 * 60, n: 4 }),
    { hours: { start: 23 * 60, n: 2 }, by: ["mon", "tue"] });
});

test("a drag snaps to half hours and whole sessions within the row; keys and typing do the same", () => {
  const from = { start: 23 * 60, n: 2 };
  const width = 32 * 60; // a pixel is a minute
  assert.deepEqual(dragged({ kind: "move", width, from }, -44), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "move", width, from }, 180), { start: 26 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "move", width, from }, 9999), { start: 30 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "move", width, from }, -9999), { start: 8 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "end", width, from }, 290), { start: 23 * 60, n: 3 });
  assert.deepEqual(dragged({ kind: "end", width, from: { start: 30 * 60, n: 1 } }, 9999), { start: 30 * 60, n: 2 });
  assert.deepEqual(dragged({ kind: "end", width, from }, -9999), { start: 23 * 60, n: 1 });
  assert.deepEqual(keyed(from, "ArrowLeft"), { start: 22.5 * 60, n: 2 });
  assert.deepEqual(keyed(from, "ArrowUp"), { start: 23 * 60, n: 3 });
  assert.deepEqual(keyed({ start: 30 * 60, n: 2 }, "ArrowUp"), { start: 25 * 60, n: 3 });
  assert.equal(keyed(from, "Delete"), null);
  assert.equal(keyed(from, "a"), undefined);
  assert.equal(typedStart("23:10", false), 23 * 60);
  assert.equal(typedStart("02:00", false), 26 * 60);
  assert.equal(typedStart("09:00", false), 9 * 60);
  assert.equal(typedStart("09:00", true), 33 * 60);
  assert.equal(typedStart("23:50", false), 24 * 60);
  assert.equal(typedStart("", false), null);
});

// the clock is put forward on 28.03.2027 (a night of 23 hours) and back on 25.10.2026 (25 hours): the rows stay
// in clock times, and the next start is found on either side of the change
test("in the weeks of the clock change the next start and its row are found", () => {
  const at = (when: string) => nextStart(DEFAULT_WEEK, when, ZONE);
  const saturdayNight = { row: "sat", day: "sun", minute: 4 * 60, until: 9 * 60 };
  for (const when of ["2027-03-28T00:30:00Z", "2027-03-28T01:30:00Z", // 01:30 and, after the jump, 03:30
    "2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z"]) { // 02:30, the first time and again
    assert.deepEqual(at(when), { ...saturdayNight, in: 0 }, when);
  }
  for (const when of ["2027-03-27T22:30:00Z", "2026-10-24T21:30:00Z"]) { // the Saturday evening before
    assert.deepEqual(at(when), { ...saturdayNight, in: 1 }, when);
  }
  for (const when of ["2027-03-29T12:00:00Z", "2026-10-26T12:00:00Z"]) {
    assert.deepEqual(at(when), { row: "mon", in: 0, day: "mon", minute: 23 * 60, until: 28 * 60 }, when);
  }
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

test("a shadow says whose it is and where to go; a start after midnight stays with its row", () => {
  const normal = page("normal");
  assert.ok(normal.includes("hours, shown on Tuesday. Press to go to Monday."));
  assert.ok(sentence(sample("normal").week, sample("normal").usual, ["fri"], "fri", "mon").text
    .startsWith("Friday from 04 on Saturday"));
  assert.ok(normal.includes("Starts at"));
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
