import assert from "node:assert/strict";
import { test } from "node:test";
import { formatAge, formatDuration, formatEta, formatWhen } from "./format.ts";

const NOW = "2027-03-17T15:40:00+01:00";
const ZONE = "Europe/Berlin";

test("a time is named by its day in the reader's zone, minutes only when there are some", () => {
  assert.deepEqual(formatWhen("2027-03-17T23:00:00+01:00", NOW, ZONE), { day: "today", hour: "23", minutes: null });
  assert.deepEqual(formatWhen("2027-03-18T04:30:00+01:00", NOW, ZONE), { day: "tomorrow", hour: "04", minutes: "30" });
  assert.equal(formatWhen("2027-03-16T23:40:00+01:00", NOW, ZONE).day, "yesterday");
  assert.equal(formatWhen("2027-03-21T03:00:00+01:00", NOW, ZONE).day, "Sun");
  assert.equal(formatWhen("2027-04-30T03:00:00+02:00", NOW, ZONE).day, "30 Apr");
});

test("durations, ages and estimates stay short", () => {
  const hour = 3_600_000;
  assert.equal(formatDuration(0.5 * hour), "<1h");
  assert.equal(formatDuration(5 * hour), "5h");
  assert.equal(formatDuration(24 * hour), "1d");
  assert.equal(formatDuration(21 * 24 * hour), "3w");
  assert.equal(formatEta(null), "?");
  assert.equal(formatEta(3 * 24 * hour), "~3d");
  assert.equal(formatAge(NOW, NOW), "now");
  assert.equal(formatAge("2027-03-17T13:40:00+01:00", NOW), "2h");
});
