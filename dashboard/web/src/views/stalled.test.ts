import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { applyStalled, FAILED, stalledSample, STALLED_STATES } from "../preview/stalledDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { PAGE, StalledPage, type StalledActions, type StalledData } from "./stalled.ts";
import { effective, sorted } from "./stalledModel.ts";

const NOW = "2026-12-21T13:00:00Z";
const nothing = (): void => {};
const ACTIONS: StalledActions = { decide: nothing, addRule: nothing, removeRule: nothing, restoreRule: nothing,
  dismiss: nothing };
const sample = (state: Parameters<typeof stalledSample>[0], paused = false): StalledData =>
  stalledSample(state, NOW, "Europe/Berlin", paused);
const page = (data: StalledData): string => render(h(StalledPage, { data, actions: ACTIONS }) as VNode);

test("the chat's own answer goes before a rule, and the deepest folder's rule wins", () => {
  const chat = sample("normal").chats.find((item) => item.folder === "~/code/invoices")!;
  const rules = [{ id: 1, scope: "project" as const, match: "~/code", decision: "ignore" as const },
    { id: 2, scope: "project" as const, match: "~/code/invoices", decision: "continue" as const },
    { id: 3, scope: "project" as const, match: "~/cod", decision: "ignore" as const }];
  assert.equal(effective(chat, rules).rule?.id, 2);
  assert.deepEqual(effective({ ...chat, decision: "ignore" }, rules), { verdict: "ignore", rule: null });
  assert.equal(effective(chat, rules.slice(2)).verdict, null);
});

test("newest first, AFClaude's own left out until asked for", () => {
  const data = sample("normal");
  const { open, settled } = sorted(data.chats, data.rules, false);
  assert.deepEqual(open.map((chat) => chat.id), ["a", "b", "c"]);
  assert.ok(![...open, ...settled].some((chat) => chat.own));
  assert.ok(sorted(data.chats, data.rules, true).settled.some((chat) => chat.own));
});

test("every state says where each chat stands", () => {
  for (const { id } of STALLED_STATES) assert.ok(page(sample(id)).includes("hit a limit"), id);
  const normal = page(sample("normal"));
  for (const words of ["· reset today", "· continues today", "Your rule for ~/scratch.",
    "continue it from the Claude app"]) assert.ok(normal.includes(words), words);
  assert.ok(!normal.includes("Waits for your answer"), "the heading says that");
  assert.ok(page(sample("empty")).includes("Nothing has stopped"));
  assert.ok(page(sample("normal", true)).includes("Paused: nothing is continued"));
  const many = page(sample("many"));
  assert.ok(many.includes("Show more"));
  assert.ok((many.match(/data-chat=/g)?.length ?? 0) <= 2 * PAGE);
});

test("answers and rules change it, a failed save does not", () => {
  const data = sample("normal");
  const gone = applyStalled(data, { kind: "decide", id: "a", verdict: "continue" });
  assert.equal(gone.chats.find((chat) => chat.id === "a")!.decision, "continue");
  const ruled = applyStalled(data, { kind: "addRule", folder: "~/notes", verdict: "continue" });
  assert.equal(effective(ruled.chats.find((chat) => chat.id === "c")!, ruled.rules).verdict, "continue");
  const removed = applyStalled(ruled, { kind: "removeRule", id: ruled.rules.at(-1)!.id });
  assert.deepEqual(applyStalled(removed, { kind: "restoreRule" }).rules, ruled.rules);
  const failed = applyStalled(data, { kind: "decide", id: "a", verdict: "continue" }, true);
  assert.deepEqual(failed.chats, data.chats);
  assert.equal(failed.problem, FAILED);
});

test("Continue answers, pressed again it is taken back; a rule asks which first", async () => {
  const said: unknown[] = [];
  let data = sample("normal");
  const actions: StalledActions = { ...ACTIONS, decide: (id, verdict) => said.push([id, verdict]),
    addRule: (folder, verdict) => said.push([folder, verdict]) };
  data = applyStalled(data, { kind: "decide", id: "a", verdict: "continue" });
  const view = mount(h(StalledPage, { data, actions }));
  const buttons = (words: string) => view.root.all().filter((node: FakeElement) => node.localName === "button"
    && node.textContent === words);
  buttons("Continue").find((node) => node.getAttribute("aria-label") === "Continue: Sort the holiday photos by place")!
    .dispatch("click");
  assert.deepEqual(said.pop(), ["a", null]);
  buttons("Always…")[0]!.dispatch("click");
  await new Promise((done) => setTimeout(done, 30));
  assert.equal(said.length, 0);
  buttons("Always continue")[0]!.dispatch("click");
  assert.equal(said.length, 1);
});
