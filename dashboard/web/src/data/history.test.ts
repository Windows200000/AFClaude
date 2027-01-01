import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { HistoryItem, HistoryResponse } from "../api/types.gen.ts";
import { HistoryPage, type HistoryData } from "../views/history.ts";
import { change, HistoryList, NOT_YET, PAGE, screen, type Later } from "./history.ts";

const item = (id: number, extra: Partial<HistoryItem> = {}): HistoryItem => ({ id, at: "2027-01-01T11:00:00.000Z",
  actor: { kind: "person", name: "Sam" }, project: null, say: "Something changed", before: null, after: null,
  secret: false, ...extra });
const answer = (items: HistoryItem[], next: number | null = null, stopped = false): HistoryResponse =>
  ({ items, next_before: next, stopped });

function setUp(answers: (HistoryResponse | { code: string })[]) {
  const asked: unknown[] = [];
  const signedOut: true[] = [];
  let waiting: (() => void) | null = null;
  const later: Later = (_ms, run) => {
    waiting = run;
    return () => { waiting = null; };
  };
  const api = { history: async (_body: null, params: unknown) => {
    asked.push(params);
    const next = answers[asked.length - 1]!;
    return "items" in next ? { ok: true, value: next } : { ok: false, ...next };
  } };
  const list = new HistoryList({ api: api as never, onSignedOut: () => signedOut.push(true), later });
  const rest = async (): Promise<void> => {
    (waiting as (() => void) | null)?.();
    await new Promise((done) => setImmediate(done));
  };
  return { list, asked, signedOut, rest };
}

const ok = (data: HistoryData): Extract<HistoryData, { load: "ok" }> => {
  assert.equal(data.load, "ok");
  return data as Extract<HistoryData, { load: "ok" }>;
};
const page = (data: HistoryData): string => render(h(HistoryPage, { data, actions: {} as never,
  clock: { now: "2027-01-01T12:00:00Z", timeZone: "UTC" } }));

test("the page is connected", () => assert.ok(screen !== null));

test("a change: values, a secret, neither; nothing can be undone yet", () => {
  assert.deepEqual(change(item(1, { before: "Low", after: "High" })).detail,
    { kind: "values", before: "Low", after: "High" });
  assert.deepEqual(change(item(1, { secret: true })).detail, { kind: "secret" });
  assert.deepEqual(change(item(1)).detail, { kind: "none" });
  assert.deepEqual(change(item(1)).undo, { can: false, why: NOT_YET });
});

test("a change without values shows neither values nor the word about a secret", () => {
  const shown = (extra: Partial<HistoryItem>) => page({ load: "ok", changes: [change(item(1, extra))], older: false,
    fetching: false, undoing: {} });
  assert.ok(!shown({}).includes("never shown") && !shown({}).includes("hi-value"));
  assert.ok(shown({ secret: true }).includes("never shown"));
});

test("older ones are added below, asked for from the last one", async () => {
  const { list, asked } = setUp([answer([item(5)], 5), answer([item(2)])]);
  await list.reload();
  await list.older();
  assert.deepEqual(ok(list.data).changes.map((one) => one.id), ["5", "2"]);
  assert.equal(ok(list.data).older, false);
  assert.deepEqual(asked, [{ limit: PAGE, before: null, q: null }, { limit: PAGE, before: 5, q: null }]);
});

test("the server is searched once the typing rests, and older ones keep the words", async () => {
  const { list, asked, rest } = setUp([answer([item(5)]), answer([], 3, true), answer([item(1)])]);
  await list.reload();
  list.search("ga");
  list.search("garden ");
  await rest();
  assert.deepEqual([ok(list.data).changes.length, ok(list.data).older, ok(list.data).query], [0, true, "garden"]);
  // nothing found so far is not "nothing ever changed": the search box stays
  assert.ok(page(list.data).includes("Search the history") && !page(list.data).includes("Nothing changed yet"));
  await list.older();
  assert.deepEqual(asked.slice(1), [{ limit: PAGE, before: null, q: "garden" }, { limit: PAGE, before: 3, q: "garden" }]);
});

test("a search that stopped early says so", () => {
  const data: HistoryData = { load: "ok", changes: [change(item(1))], older: true, fetching: false, undoing: {},
    query: "some", stopped: true };
  assert.ok(page(data).includes("Older changes have not been searched yet."));
  assert.ok(!page({ ...data, stopped: false }).includes("have not been searched"));
});

test("a failed read shows the page as failed, signed out is told", async () => {
  const { list, signedOut } = setUp([answer([item(5)], 5), { code: "unauthenticated" }]);
  await list.reload();
  await list.older();
  assert.deepEqual([list.data, signedOut.length], [{ load: "failed" }, 1]);
});
