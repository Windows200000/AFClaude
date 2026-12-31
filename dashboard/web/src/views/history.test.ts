import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { HISTORY_STATES, historySample, undone, type HistoryDemoState }
  from "../preview/historyDemo.ts";
import { HistoryPage } from "./history.ts";
import { bursts, byDay, dayName, matching, type Change } from "./historyModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = [{ id: "a", name: "Alpha", color: "#112233" }, { id: "b", name: "Beta", color: "#445566" }];
const all = (state: HistoryDemoState = "normal"): readonly Change[] => {
  const data = historySample(state, NOW, projects);
  return data.load === "ok" ? data.changes : [];
};
const drawn = (state: HistoryDemoState, search = ""): string => render(h(HistoryPage, {
  data: historySample(state, NOW, projects), actions: { reload() {}, older() {}, undo() {} },
  clock: { now: NOW, timeZone: "UTC" }, search }));
const any = { text: "", actor: null, project: null };

test("the made-up server leaves out what a viewer can't read, and the page shows what it gets", () => {
  const owner = all();
  const viewer = all("viewer");
  assert.ok(owner.some((change) => change.project === null));
  assert.ok(viewer.length > 0 && viewer.every((change) => change.project?.id === "a" && !change.undo.can));
  const since = Date.parse(NOW) - 48 * 3_600_000;
  assert.ok(viewer.every((change) => Date.parse(change.at) >= since));
  assert.ok(owner.some((change) => change.project?.id === "a" && Date.parse(change.at) < since));
  const html = drawn("viewer");
  for (const change of owner.filter((change) => !viewer.some((seen) => seen.id === change.id))) {
    assert.ok(!html.includes(change.say), change.say);
  }
});

test("newest first, by day in the reader's zone, narrowed by words, who and project", () => {
  const found = matching([...all()].reverse(), any);
  assert.equal(found[0]?.id, "stop-at");
  assert.deepEqual(byDay(found, NOW, "UTC").slice(0, 2).map((group) => group.day), ["Today", "Yesterday"]);
  assert.equal(dayName("2026-03-09T23:30:00.000Z", NOW, "Asia/Tokyo"), "Today");
  assert.ok(dayName("2025-12-31T12:00:00.000Z", NOW, "UTC").includes("2025"));
  assert.deepEqual(matching(all(), { ...any, text: "STOP 98" }).map((change) => change.id), ["stop-at"]);
  assert.ok(matching(all(), { ...any, actor: "Sam" }).every((change) => change.actor.name === "Sam"));
  assert.ok(matching(all(), { ...any, project: "b" }).every((change) => change.project?.id === "b"));
});

test("one actor's changes within an hour are one row, anyone else's in between cuts it", () => {
  const at = (id: string, minutes: number, name: string): Change => ({ ...all()[0]!, id,
    actor: { kind: "person", name }, at: new Date(Date.parse(NOW) - minutes * 60_000).toISOString() });
  assert.deepEqual(bursts([at("a", 0, "Sam"), at("b", 59, "Sam"), at("c", 61, "Sam"), at("d", 70, "Kim"),
    at("e", 71, "Sam")]).map((run) => run.map((change) => change.id)), [["a", "b"], ["c"], ["d"], ["e"]]);
});

test("the page says what can be taken back and why not, and never a secret's value", () => {
  for (const { id } of HISTORY_STATES) assert.ok(drawn(id).length > 50, id);
  const usual = drawn("normal");
  for (const words of [">Undo</span>", "can&#39;t come back", "The value is never shown", "Undone by You", "Show older",
    "Claude chat: ", "3 changes by Sam"]) {
    assert.ok(usual.includes(words) || usual.includes(words.replace("&#39;", "'")), words);
  }
  assert.ok(drawn("since").includes("Changed again since: now 90%, by Sam"));
  assert.ok(drawn("undofail").includes("Undo failed. The server did not answer."));
  assert.ok(drawn("normal", "lighthouse").includes("Nothing found"));
  assert.ok(drawn("empty").includes("Nothing changed yet."));
  assert.ok(drawn("failed").includes("Try again"));
  const viewer = drawn("viewer");
  assert.ok(!viewer.includes(">Undo</span>") && !viewer.includes("Stop at"));
});

test("an undo is a change of its own, and marks the one it took back", () => {
  const after = undone(all("since"), "stop-at", NOW);
  assert.equal(after.length, all().length + 1);
  assert.deepEqual(after[0]?.detail, { kind: "values", before: "90%", after: "95%" });
  assert.deepEqual(after.find((change) => change.id === "stop-at")?.undone, { by: "You", at: NOW });
  assert.deepEqual(undone(all(), "token", NOW), all());
});
