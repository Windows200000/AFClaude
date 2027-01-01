import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { HoursResponse } from "../api/types.gen.ts";
import { Hours, type HoursActions } from "../views/hours.ts";
import { figureWords, hoursData, lines, offPage, otherLength, pastWords, screen, UNREAD } from "./hours.ts";

const NIGHT = { start: 1380, n: 2 };
const READ: HoursResponse = { zone: "Europe/Berlin", session_hours: 5, usage_model: "pacing", paused: false,
  week: { mon: NIGHT, tue: NIGHT, wed: NIGHT, thu: NIGHT, fri: { start: 1680, n: 1 }, sat: null, sun: NIGHT },
  off_page: [], kept: "auto", last_hours: 12, week_resets_at: "2027-01-07T15:00:00Z", nights: [],
  figures: { kept: 13, last_hours: 10, full_session_pct: 12.6, error: { status: "ok", rmse: 5.7, n: 40 } },
  usual: { mon: [{ begin: 480, end: 720 }], tue: [], wed: [], thu: [], fri: [], sat: [], sun: [] },
  past: [{ day: "mon", started: true, why: null, steps: 2, projects: ["Garden"] }], unread: [] };
const NOTHING = (): void => {};
const ACTIONS: HoursActions = { set: NOTHING, keep: NOTHING, zone: NOTHING, undo: NOTHING, dismiss: NOTHING };
const page = (read: HoursResponse): string =>
  render(h(Hours, { data: hoursData(read, "2027-01-04T13:00:00Z", null), actions: ACTIONS }));

test("the page is connected", () => assert.ok(screen !== null));

test("the response is read into the view, in the run hours' zone", () => {
  const data = hoursData(READ, "2027-01-04T13:00:00Z", null);
  assert.deepEqual([data.timeZone, data.week.fri, data.week.sat, data.lastHours, data.figures.kept],
    ["Europe/Berlin", { start: 1680, n: 1 }, null, 12, 13]);
  const html = page(READ);
  assert.match(html, /Last Monday: worked, two steps of Garden done\./);
  assert.match(html, /A full session has cost about 13% of your week lately\./);
  assert.match(html, /off by 6% of a week/);
  assert.deepEqual(lines(READ), []);
});

test("what isn't known is said, never made up", () => {
  const read: HoursResponse = { ...READ, unread: ["usage", "threshold", "usual"], usual: null, last_hours: "auto",
    figures: { kept: null, last_hours: null, full_session_pct: null, error: null } };
  const html = page(read);
  assert.match(html, /not known/);
  assert.doesNotMatch(html, /null|NaN/);
  assert.deepEqual(lines(read), [UNREAD.usage, UNREAD.threshold, UNREAD.usual]);
  for (const status of ["failed", "stale", "insufficient_data", "unavailable"]) {
    assert.doesNotMatch(figureWords({ ...READ.figures, error: { status, rmse: 4, n: 1 } }).miss, /off by 4/);
  }
});

test("a window the rows can't show is named", () => {
  const item = { day: "sat" as const, start: "02:00", n: 1 };
  assert.deepEqual(lines({ ...READ, off_page: [item] }), [offPage(item)]);
  assert.deepEqual(lines({ ...READ, session_hours: 4, off_page: [item] }), [otherLength(4), offPage(item)]);
  assert.equal(offPage(item), "Also set, but this page can't draw it: Saturday from 02:00, 1 session.");
});

test("a night without a start says why where the page has words for it", () => {
  const night = { day: "sun" as const, started: false, why: "week_room" as const, steps: null, projects: [] };
  assert.equal(pastWords(night), "Last Sunday: did not start, your week had no room for a full session.");
  assert.equal(pastWords({ ...night, why: null }), "Last Sunday: did not start.");
  assert.equal(pastWords({ ...night, started: true, why: null, steps: 0 }), "Last Sunday: worked, no step finished.");
  assert.equal(pastWords({ ...night, started: true, why: null }), "Last Sunday: worked.");
});
