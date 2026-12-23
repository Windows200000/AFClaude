// The usage and context tiles (D-426): what each viewer gets (D-298), which colour tells which
// state, and that a value that could not be read says so instead of disappearing.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { sample, type Scenario } from "../preview/samples.ts";
import { cacheMinutes, rereadLevel, UsageTiles } from "./tiles.ts";
import type { HomeData } from "./types.ts";

const tiles = (data: HomeData): string =>
  render(h(UsageTiles, { data, clock: { now: data.now, timeZone: data.timeZone } }));
const of = (scenario: Scenario): string => tiles(sample(scenario));
const captions = (html: string): string[] =>
  [...html.matchAll(/class="tile-caption">([^<]*)</g)].map((match) => match[1] ?? "");
/** The tile with this caption, up to the next tile. */
const tile = (html: string, caption: string): string =>
  html.split('class="tooltip tile').find((part) => part.includes(`>${caption}</span>`)) ?? "";

test("the owner gets every tile, anyone else the two usage lines and the next start (D-298)", () => {
  assert.deepEqual(captions(of("typical")), ["Session", "Week", "Holding until", "Context", "Cache", "After expiry",
    "Host checks", "AFClaude / you", "Usage review"]);
  assert.deepEqual(captions(of("guest")), ["Session", "Week", "Holding until"]);
  for (const hidden of ["holds back", "Expected at the reset", "usual use", "Last run"]) {
    assert.ok(!of("guest").includes(hidden), `a guest must not see: ${hidden}`);
  }
});

test("a warm cache shows the minutes left, a cold one says so and marks the next message", () => {
  const warm = of("typical");
  assert.ok(tile(warm, "Cache").includes('status-ok">60m<'));
  assert.ok(tile(warm, "After expiry").includes('status-warn">2.1%<'));
  assert.ok(!tile(warm, "After expiry").startsWith(" tile--"), "not edged while it costs nothing yet");
  assert.ok(tile(of("quiet"), "Cache").includes('status-warn">8m<'));
  const cold = of("problem");
  assert.ok(tile(cold, "Cache").includes('status-info">cold<'));
  assert.ok(tile(cold, "Next message").startsWith(" tile--error"));
});

test("the state of each figure shows as a colour", () => {
  const good = of("typical");
  assert.ok(tile(good, "Context").includes('status-ok">80k<'));
  assert.ok(tile(good, "Host checks").includes('status-ok">✓<'));
  assert.ok(tile(of("quiet"), "Context").includes('status-warn">118k<'));
  assert.ok(tile(of("quiet"), "Now").includes('status-ok">Running<'));
  const bad = of("problem");
  assert.ok(tile(bad, "Context").startsWith(" tile--error"));
  assert.ok(tile(bad, "Week").startsWith(" tile--usage") || tile(bad, "Week").startsWith(" tile--warn"));
  assert.ok(bad.includes("bar--warn"));
  assert.ok(tile(bad, "Now").includes('status-warn">Paused<'));
  assert.ok(tile(bad, "Host checks").includes('<span class="status-error">1</span><span class="status-warn">2</span>'));
  assert.ok(bad.includes("To fix: delete old logs."));
});

test("a figure that could not be read shows as unknown, its tile stays", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null);
  const html = tiles({
    ...data,
    usage: { session: null, week: null, readAt: null },
    owner: { ...data.owner, context: null, cache: null, host: null, split: null, review: null },
  });
  assert.equal(captions(html).length, 9);
  for (const caption of ["Session", "Week", "Context", "Cache", "After expiry", "Host checks"]) {
    assert.ok(tile(html, caption).includes(">?<"), `${caption} must say it is unknown`);
  }
});

test("old host check results are not shown as fine", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null && data.owner.host !== null);
  const host = { ...data.owner.host, ranAt: "2027-03-17T09:00:00+01:00" };
  assert.ok(tile(tiles({ ...data, owner: { ...data.owner, host } }), "Host checks").includes('status-warn">old<'));
});

test("minutes left and the price colour", () => {
  const cache = { expiresAt: "2027-03-17T16:00:00+01:00", rereadSession: 2, rereadWeek: 0.2 };
  assert.equal(cacheMinutes(cache, "2027-03-17T15:59:10+01:00"), 1);
  assert.equal(cacheMinutes(cache, "2027-03-17T16:05:00+01:00"), 0);
  assert.deepEqual([0.5, 1.5, 4].map(rereadLevel), ["ok", "warn", "error"]);
});
