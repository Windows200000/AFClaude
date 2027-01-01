import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { decisionSample, withTidy, type DecisionState } from "../preview/recordSamples.ts";
import { applyRecord, type Held, type RecordAction } from "../preview/recordsDemo.ts";
import { mount } from "../testing/mount.ts";
import { FOR_ALL, waitingGlobal, type DecisionsActions, type DecisionsData } from "./decisionModel.ts";
import { Decisions } from "./decisions.ts";
import { byTopic } from "./globalDecisions.ts";
import { approvedOnes, openOnes, savedBy, sizeWords, tidyState, NO_TIDY } from "./tidyModel.ts";

const nothing = (): void => {};
const ACTIONS = new Proxy({}, { get: () => nothing }) as DecisionsActions;
const drawn = (data: DecisionsData, start?: string): string =>
  render(h(Decisions, { data, actions: ACTIONS, ...(start === undefined ? {} : { start }) }) as VNode);
const held = (state: DecisionState): Held => {
  const made = withTidy(decisionSample("normal"), state);
  return { data: made.data, before: null, effects: made.effects };
};
const after = (start: Held, ...actions: RecordAction[]): Held => actions.reduce(applyRecord, start);
const garden = (data: DecisionsData) => data.tidy?.["garden"] ?? NO_TIDY;

test("the states of a tidy-up say what they are", () => {
  assert.equal(tidyState(garden(held("normal").data)), "idle");
  assert.equal(tidyState(garden(held("tidy-reading").data)), "reading");
  assert.equal(tidyState(garden(held("tidy-waiting").data)), "waiting");
  assert.equal(tidyState(garden(held("tidy-done").data)), "done");
  assert.ok(drawn(held("normal").data, "garden").includes(">Tidy up<"));
  assert.ok(drawn(held("tidy-reading").data, "garden").includes("You can leave this page."));
  assert.ok(drawn(held("tidy-waiting").data, "garden").includes("5 suggestions wait for you."));
  assert.ok(drawn(held("tidy-done").data, "garden").includes("characters saved."));
});

test("who may not write sees the state only", () => {
  const data = decisionSample("guest");
  const html = drawn(data, "garden");
  assert.ok(html.includes("wait for someone who may write here."));
  for (const word of [">Tidy up<", "Check suggestions", "with Undo", "Approve for all"]) {
    assert.ok(!html.includes(word), word);
  }
  assert.equal(after({ data, before: null }, { kind: "tidyStart", project: "garden" }).data, data);
  assert.equal(after({ data, before: null }, { kind: "global", id: waitingGlobal(data)[0]!.id, accept: true }).data, data);
});

test("each approval counts at once, can be undone, and a stale one can only be rejected", () => {
  const start = held("tidy-waiting");
  const open = openOnes(garden(start.data));
  assert.deepEqual(open.map((one) => one.kind), ["merge", "shorten", "remove", "categories", "shorten"]);
  const merged = after(start, { kind: "tidyDecide", project: "garden", suggestion: open[0]!.id, accept: true });
  assert.equal(merged.data.decisions.length, start.data.decisions.length - 1);
  assert.equal(openOnes(garden(merged.data))[0]!.kind, "shorten", "the next open one comes first");
  assert.ok(savedBy(garden(merged.data)) > savedBy(garden(start.data)));
  const back = after(merged, { kind: "tidyUndo", project: "garden", suggestion: open[0]!.id });
  assert.equal(back.data.decisions.length, start.data.decisions.length);
  assert.equal(openOnes(garden(back.data)).length, open.length);
  const stale = open.find((one) => one.status === "stale")!;
  const no = after(start, { kind: "tidyDecide", project: "garden", suggestion: stale.id, accept: true });
  assert.deepEqual(garden(no.data), garden(start.data));
  assert.equal(openOnes(garden(after(start, { kind: "tidyDecide", project: "garden", suggestion: stale.id,
    accept: false }).data)).length, open.length - 1);
});

test("approved ones are offered with Undo for a week only", () => {
  const data = held("tidy-done").data;
  assert.ok(approvedOnes(garden(data), data.now).length > 0);
  assert.equal(approvedOnes(garden(data), new Date(Date.parse(data.now) + 8 * 86_400_000).toISOString()).length, 0);
});

test("checking goes one at a time at the next open one, or all by kind", async () => {
  const data = held("tidy-waiting").data;
  const view = mount(h(Decisions, { data, actions: ACTIONS, start: "garden" }));
  await view.press(view.button("Check suggestions"));
  assert.ok(view.text().includes("1 of 5") && view.text().includes("become one entry"));
  assert.ok(!view.text().includes("other topics or search words"), "one at a time");
  await view.press(view.button("All by kind"));
  assert.ok(view.text().includes("other topics or search words"));
  assert.ok(view.text().includes("Merge (1)") && view.text().includes("Shorten (2)"));
});

test("the popup says why it is there, and Start or Not now end it", () => {
  for (const [state, why] of [["offer-limit", "no longer gets all your exact words"],
    ["offer-reminder", "grown by 18% since"]] as const) {
    const start = held(state);
    const html = drawn(start.data);
    assert.ok(html.includes("Tidy up your decisions?") && html.includes(why), state);
    assert.ok(html.includes("Nothing changes without your approval."));
    const no = after(start, { kind: "offer", start: false });
    assert.equal(no.data.offer, null);
    assert.equal(tidyState(garden(no.data)), "idle");
    assert.equal(tidyState(garden(after(start, { kind: "offer", start: true }).data)), "reading");
  }
});

test("a global decision waits as a card, holds for its project until approved, by owners only", () => {
  const start = held("global");
  const [waits] = waitingGlobal(start.data);
  assert.equal(waits!.project, "garden");
  const common = drawn(start.data, FOR_ALL);
  assert.ok(common.includes("it will use context in every project") && common.includes("Approve for all"));
  assert.ok(common.includes(sizeWords(waits!.words)));
  assert.ok(drawn(start.data, "garden").includes("Waits to be global"));
  const editor = drawn({ ...start.data, role: "editor" }, FOR_ALL);
  assert.ok(editor.includes("Waiting for an owner.") && !editor.includes("Approve for all"));
  const yes = after(start, { kind: "global", id: waits!.id, accept: true });
  assert.equal(yes.data.decisions.find((one) => one.id === waits!.id)!.project, null);
  const no = after(start, { kind: "global", id: waits!.id, accept: false });
  assert.equal(no.data.decisions.find((one) => one.id === waits!.id)!.project, "garden");
  assert.equal(waitingGlobal(no.data).length, 0);
});

test("what holds for all is folded by topic, with how many there are", () => {
  const data = decisionSample("normal");
  const common = data.decisions.filter((decision) => decision.project === null);
  const topics = byTopic(common);
  assert.equal(topics.reduce((sum, [, ones]) => sum + ones.length, 0), common.length);
  assert.deepEqual(topics.map(([topic]) => topic), [...topics.map(([topic]) => topic)].sort());
  const html = drawn(data, FOR_ALL);
  assert.ok(!html.includes("data-decision"), "folded at the start");
  assert.ok(html.includes(`Safety (${topics.find(([topic]) => topic === "safety")![1].length})`));
});
