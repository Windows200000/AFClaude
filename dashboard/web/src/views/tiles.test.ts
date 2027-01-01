// The usage and context tiles (D-426): what each viewer gets (D-298), which colour tells which
// state, and that a value that could not be read says so instead of disappearing.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { sample, type Scenario } from "../preview/samples.ts";
import { cacheMinutes, contextLevel, paintOutline, freshLevel, ProjectTiles, rereadLevel, UsageTiles } from "./tiles.ts";
import type { HomeData, ProjectChat } from "./types.ts";

/** Without the marks around words explained further. */
const tiles = (data: HomeData): string =>
  render(h(UsageTiles, { data, clock: { now: data.now, timeZone: data.timeZone } }))
    .replace(/<span class="kw [^>]*>([^<]*)<\/span>/g, "$1");
const of = (scenario: Scenario): string => tiles(sample(scenario));
const captions = (html: string): string[] =>
  [...html.matchAll(/class="tile-caption">([^<]*)</g)].map((match) => match[1] ?? "");
/** The state tile: "Holding until" with its time, or one word alone. */
const state = (html: string): string =>
  html.split('class="tooltip tile').find((part) => part.includes("tile--wide")) ?? "";
/** The tile with this caption, up to the next tile. */
const tile = (html: string, caption: string): string =>
  html.split('class="tooltip tile').find((part) => part.includes(`>${caption}</span>`)) ?? "";

/** Whether this tile is painted in that colour. */
const is = (html: string, paint: string): boolean => html.startsWith(` tile--${paint}`);

test("a tile's paint is its own, the same every time, and stays inside the tile", () => {
  const one = paintOutline(194, 92, "Session");
  assert.equal(one, paintOutline(194, 92, "Session"));
  assert.notEqual(one, paintOutline(194, 92, "Week"));
  const numbers = [...one.matchAll(/(-?[\d.]+) (-?[\d.]+)/g)].map((match) => [Number(match[1]), Number(match[2])]);
  for (const [x, y] of numbers) assert.ok(x! > -2 && x! < 196 && y! > -2 && y! < 94, `${x} ${y}`);
});

test("the owner gets every tile, anyone else the two usage lines and the next start (D-298)", () => {
  assert.deepEqual(captions(of("typical")), ["Holding until", "Session", "Week", "Context", "Cache", "Cost after clear",
    "Server checks", "AFClaude / you", "Usage review"]);
  assert.deepEqual(captions(of("guest")), ["Holding until", "Session", "Week"]);
  assert.ok(!of("guest").includes('class="donut"'));
  for (const hidden of ["holds back", "Expected at the reset", "usual use", "Last run"]) {
    assert.ok(!of("guest").includes(hidden), `a guest must not see: ${hidden}`);
  }
});

test("a warm cache shows the minutes left, a cold one says so and marks the next message", () => {
  const warm = of("typical");
  assert.ok(is(tile(warm, "Cache"), "ok") && tile(warm, "Cache").includes(">60m<"));
  assert.ok(is(tile(warm, "Cost after clear"), "ok") && tile(warm, "Cost after clear").includes(">1.6%<"));
  assert.ok(is(tile(of("quiet"), "Cache"), "warn") && tile(of("quiet"), "Cache").includes(">8m<"));
  const cold = of("problem");
  assert.ok(is(tile(cold, "Cache"), "info") && tile(cold, "Cache").includes(">cold<"));
  assert.ok(tile(cold, "Next message").startsWith(" tile--error"));
});

test("each tile is paint in the colour of its state, purple without one; the words are plain (D-672)", () => {
  const good = of("typical");
  for (const [caption, value] of [["Context", "80k"], ["Server checks", "✓"]] as const) {
    assert.ok(is(tile(good, caption), "ok") && tile(good, caption).includes(`>${value}<`), caption);
  }
  for (const caption of ["AFClaude / you", "Usage review", "Holding until"]) assert.ok(is(tile(good, caption), "purple"), caption);
  assert.ok(is(tile(good, "Session"), "ok") && is(tile(good, "Week"), "ok"));
  assert.ok(!good.includes("status-"), "no text carries a status colour");
  assert.equal((good.match(/class="tile-paint"/g) ?? []).length, captions(good).length);
  assert.ok(is(tile(of("quiet"), "Context"), "warn") && tile(of("quiet"), "Context").includes(">172k<"));
  const bad = of("problem");
  assert.ok(tile(bad, "Context").startsWith(" tile--error"));
  assert.ok(tile(bad, "Week").startsWith(" tile--warn tile--usage"), tile(bad, "Week").slice(0, 60));
  assert.ok(tile(bad, "Week").includes("bar--warn") && !tile(bad, "Session").includes("bar--warn"));
  assert.ok(is(tile(bad, "Server checks"), "error"));
  assert.ok(tile(bad, "Server checks").includes("<span>1<small> fail</small></span><span>2<small> warn</small></span>"));
  assert.ok(bad.includes("1 failing: Safety copy."));
  assert.ok(bad.includes("2 warnings: Disk space, Updates."));
  assert.ok(bad.includes("The Server page says how to fix each."));
  assert.ok(!bad.includes("delete old logs"), "the fix stands on the Server page");
});

test("more failing checks than fit in the hint are counted, never dropped silently (D-584)", () => {
  const data = sample("problem");
  const issues = Array.from({ length: 9 }, (_, at) => ({ level: "fail" as const,
    name: `Claude Code signed in ${at}`, detail: "d", fix: "f" }));
  const html = tiles({ ...data, owner: { ...data.owner!, host: { ...data.owner!.host!, issues } } });
  assert.ok(html.includes("9 failing: Claude Code signed in 0, Claude Code signed in 1 and 7 more."));
});

test("the state tile is one word when there is no time to show", () => {
  for (const [scenario, word, level] of [["quiet", "Running", "ok"], ["problem", "Paused", "warn"]] as const) {
    const html = state(of(scenario));
    assert.ok(html.includes("tile--word"), scenario);
    assert.ok(is(html, level) && html.includes(`<span class="tile-value">${word}</span>`), scenario);
    assert.ok(!html.includes("tile-caption"), `${scenario}: no caption`);
  }
  const until = state(of("typical"));
  assert.ok(until.includes(">Holding until</span>") && until.includes('class="tile-value"'));
  assert.ok(!until.includes("tile--word"));
});

test("the split is a ring, its figures only in the tooltip and the label (D-297's exception)", () => {
  const split = tile(of("typical"), "AFClaude / you");
  assert.ok(split.includes('aria-label="AFClaude 38%, you 62%"'));
  assert.ok(split.includes('class="donut-afclaude"') && split.includes('class="donut-you"'));
  assert.ok(split.includes('stroke-dasharray="36 64"') && split.includes('stroke-dasharray="60 40"'));
  assert.ok(split.includes("AFClaude 38%, you 62% so far."));
  const inner = split.slice(split.indexOf(">") + 1).split(/<span [^>]*class="tooltip-bubble"/)[0] ?? "";
  const shown = inner.replace(/<[^>]*>/g, "");
  assert.ok(!/\d/.test(shown), `no figure on the tile itself: ${shown}`);
  // one side only: a whole ring, no gap and no empty arc
  const data = sample("typical");
  assert.ok(data.owner !== null);
  const only = tile(tiles({ ...data, owner: { ...data.owner, split: { afclaudePoints: 0, ownPoints: 9 } } }),
    "AFClaude / you");
  assert.ok(only.includes('stroke-dasharray="100 0"') && !only.includes('class="donut-afclaude"'));
  const none = tile(tiles({ ...data, owner: { ...data.owner, split: { afclaudePoints: 0, ownPoints: 0 } } }),
    "AFClaude / you");
  assert.ok(!none.includes('class="donut"') && none.includes(">–<"));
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
  for (const caption of ["Session", "Week", "Context", "Cache", "Cost after clear", "Server checks"]) {
    assert.ok(tile(html, caption).includes(">?<"), `${caption} must say it is unknown`);
  }
});

test("a usage reading older than half an hour says how old it is instead of its reset", () => {
  const old = tile(of("problem"), "Week");
  assert.ok(old.includes('<span class="note-old">read 4h ago</span>'), old);
  assert.ok(old.includes("Weekly usage reset: "), "the reset stays in the tooltip");
  assert.ok(!of("typical").includes("note-old"));
});

test("no open window, no next start, an estimated context and an overdue review say so", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null && data.owner.context !== null);
  const html = tiles({
    ...data,
    usage: { ...data.usage, session: { percent: 0, resetsAt: null } },
    holding: { kind: "unknown" },
    owner: {
      ...data.owner,
      context: { ...data.owner.context, estimated: true },
      review: { at: "2027-03-17T10:00:00+01:00", label: "Next usage review" },
    },
  });
  assert.ok(tile(html, "Session").includes('class="tile-note">not started<'));
  assert.ok(state(html).includes(">Holding until</span>") && state(html).includes(">?<"));
  assert.ok(tile(html, "Context").includes(">~80k<"));
  assert.ok(tile(html, "Usage review").includes(">due<"));
});

test("old host check results are not shown as fine", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null && data.owner.host !== null);
  const host = { ...data.owner.host, ranAt: "2027-03-17T09:00:00+01:00" };
  assert.ok(is(tile(tiles({ ...data, owner: { ...data.owner, host } }), "Server checks"), "warn"));
  assert.ok(tile(tiles({ ...data, owner: { ...data.owner, host } }), "Server checks").includes(">old<"));
});

test("minutes left and the price colour", () => {
  const cache = { expiresAt: "2027-03-17T16:00:00+01:00", rereadSession: 2, rereadWeek: 0.2,
    freshSession: 0.7, freshWeek: 0.11, freshEstimated: false };
  assert.equal(cacheMinutes(cache, "2027-03-17T15:59:10+01:00"), 1);
  assert.equal(cacheMinutes(cache, "2027-03-17T16:05:00+01:00"), 0);
  assert.deepEqual([2.1, 2.4, 2.5, 3.9, 4].map((percent) => rereadLevel(percent)),
    ["ok", "ok", "warn", "warn", "error"]);
  // the chat's own limits, where the server sends them (D-684)
  assert.deepEqual([1.9, 2, 2.4].map((percent) => rereadLevel(percent, 2, 2.4)), ["ok", "warn", "error"]);
});

test("a share or review that could not be read says so on its tile (D-235)", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null);
  const html = tiles({ ...data, owner: { ...data.owner, split: null, review: null, unread: ["split", "review"] } });
  for (const name of ["AFClaude / you", "Usage review"]) {
    assert.match(tile(html, name), /Could not be read\./);
    assert.match(tile(html, name), /tile-value">\?/);
  }
});

test("a warm chat shows the cost after a clear, coloured against the usual cost the server sends (D-700)", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null && data.owner.cache !== null);
  const cache = { ...data.owner.cache, freshAmber: 2, freshRed: 2.4 };
  const at = (freshSession: number, more = {}): string => tile(tiles({
    ...data, owner: { ...data.owner!, cache: { ...cache, freshSession, freshEstimated: false, ...more } },
  }), "Cost after clear");
  assert.ok(is(at(1.6), "ok") && at(1.6).includes(">1.6%<") && !at(1.6).includes("than usual"));
  assert.ok(is(at(2), "warn") && at(2).includes("That is more than usual here."));
  assert.ok(is(at(2.4), "error") && at(2.4).includes("That is far more than usual here."));
  const few = at(5, { freshAmber: undefined, freshRed: undefined });
  assert.ok(is(few, "neutral") && few.includes("it takes three clears"));
  const guess = at(5, { freshEstimated: true });
  assert.ok(is(guess, "neutral") && guess.includes(">~5.0%<") && guess.includes("A guess until the first clear."));
  assert.equal(freshLevel(9), undefined);
});

test("the context turns amber and red where the server says, with no fixed size (D-618)", () => {
  const level = (tokens: number, amber: number | null) => contextLevel({ tokens, threshold: 120_000, amber });
  assert.deepEqual([94_999, 95_000, 120_000].map((tokens) => level(tokens, 95_000)), ["ok", "warn", "error"]);
  assert.deepEqual([119_999, 120_000].map((tokens) => level(tokens, null)), ["ok", "error"]);
});

test("without a task-manager chat the tiles say there is none, not that the reading failed", () => {
  const data = sample("typical");
  assert.ok(data.owner !== null);
  const none = tiles({ ...data, owner: { ...data.owner, context: null, cache: null, noChat: true } });
  for (const name of ["Context", "Cache", "Cost after clear"]) {
    assert.ok(tile(none, name).includes(">none<") && tile(none, name).includes("no task-manager chat"), name);
  }
  const failed = tiles({ ...data, owner: { ...data.owner, context: null, cache: null } });
  assert.ok(tile(failed, "Context").includes("could not be read"));
});

test("a project's page shows its own chat, and says what is missing", () => {
  const chat = { state: "ok", context: 160_000, threshold: 185_000, amber: 160_000, freshSession: 2.1,
    freshAmber: 2, freshRed: 2.4, freshClears: 5 } as const;
  const show = (more: Partial<ProjectChat> = {}): string => render(h(ProjectTiles, { chat: { ...chat, ...more } }));
  const all = show();
  assert.ok(tile(all, "Context").includes(">160k<") && is(tile(all, "Context"), "warn"));
  assert.ok(tile(all, "Clears at").includes(">185k<") && is(tile(all, "Clears at"), "purple"));
  assert.ok(tile(all, "Cost after clear").includes(">2.1%<") && is(tile(all, "Cost after clear"), "warn"));
  const fresh = show({ freshSession: null, freshAmber: null, freshRed: null, freshClears: 0 });
  assert.ok(tile(fresh, "Cost after clear").includes(">none yet<"));
  const broken = show({ state: "error", context: null, threshold: null, freshSession: null });
  assert.ok(is(tile(broken, "Context"), "error") && tile(broken, "Context").includes("failed"));
  assert.ok(show({ state: "unread" }).includes("no current reading"));
});

test("a usage bar turns amber at 80% and red at the limit (D-436)", () => {
  const data = sample("typical");
  const at = (percent: number): string => tile(tiles({
    ...data, usage: { ...data.usage, session: { percent, resetsAt: null } },
  }), "Session");
  assert.ok(!at(79).includes("bar--"));
  assert.ok(at(80).includes("bar--warn"));
  assert.ok(at(97).includes("bar--warn"));
  assert.ok(at(98).includes("bar--error"));
});
