import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { applyChats, chatsRole, chatsSample, CHATS_STATES, FAILED, viewerProjects, type ChatsState }
  from "../preview/chatsDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { ChatsPage, type ChatsActions, type ChatsData } from "./chats.ts";
import { effective, ordered, split, visible, waits, type Rule } from "./chatsModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = [{ id: "a", name: "Alpha", color: "#112233" }, { id: "b", name: "Beta", color: "#445566" }];
const nothing = (): void => {};
const ACTIONS: ChatsActions = { decide: nothing, runNow: nothing, addRule: nothing, removeRule: nothing,
  restoreRule: nothing, dismiss: nothing, reload: nothing };
const sample = (state: ChatsState = "normal", paused = false) => {
  const data = chatsSample(state, NOW, projects, paused);
  assert.equal(data.load, "ok");
  return data as Extract<ChatsData, { load: "ok" }>;
};
const element = (data: ChatsData, state: ChatsState = "normal", actions = ACTIONS): VNode =>
  h(ChatsPage, { data, actions, clock: { now: NOW, timeZone: "UTC" }, role: chatsRole(state),
    projects: viewerProjects(projects) }) as VNode;
const drawn = (state: ChatsState, paused = false): string =>
  render(element(chatsSample(state, NOW, projects, paused), state));

test("the chat's own answer goes before a rule, and the deepest folder's rule wins", () => {
  const chat = sample().stopped.find((item) => item.folder === "~/code/invoices")!;
  const rules: Rule[] = [{ id: 1, scope: "project", match: "~/code", decision: "ignore" },
    { id: 2, scope: "project", match: "~/code/invoices", decision: "continue" },
    { id: 3, scope: "project", match: "~/cod", decision: "ignore" }];
  assert.equal(effective(chat, rules).rule?.id, 2);
  assert.deepEqual(effective({ ...chat, decision: "ignore" }, rules), { verdict: "ignore", rule: null });
  assert.equal(effective(chat, rules.slice(2)).verdict, null);
});

test("open stops on top, newest first; the rest below", () => {
  const data = sample();
  const open = new Set(data.stopped.filter((chat) => waits(chat, data.rules)).map((chat) => chat.id));
  assert.deepEqual(ordered(data.stopped, open).map((chat) => chat.id), ["a", "b", "c", "d", "e", "f"]);
  assert.deepEqual(ordered(data.stopped, new Set(["c"])).map((chat) => chat.id)[0], "c");
});

test("working first, finished apart; only an owner sees chats outside their projects (D-299)", () => {
  const { open, done } = split(sample().sessions);
  assert.deepEqual(open.map((session) => session.state), ["working", "saving", "waiting"]);
  assert.deepEqual(done.map((session) => session.id), ["manager-old", "review-1"]);
  assert.ok(visible(sample().sessions, "viewer", ["a"]).every((session) => session.project?.id === "a"));
  const viewer = drawn("viewer");
  for (const words of ["holiday", "Standing answers", "Continue", "Fixing the photo", "Beta"]) {
    assert.ok(!viewer.includes(words), words);
  }
  assert.ok(viewer.includes("Alpha"));
});

test("every state draws and says what it is", () => {
  for (const { id } of CHATS_STATES) assert.ok(drawn(id).includes("Chats"), id);
  const normal = drawn("normal");
  for (const words of ["Continue all", "Running", "Finished 2", "Standing answers 1", "Open ↗", "target=\"_blank\""]) {
    assert.ok(normal.includes(words), words);
  }
  assert.ok(!drawn("one").includes("Continue all"));
  assert.ok(drawn("empty").includes("Nothing stopped, nothing running."));
  assert.ok(drawn("nolink").includes("No link"));
  assert.ok(drawn("failed").includes("Try again"));
  assert.ok(drawn("normal", true).includes("continues once On"));
});

test("answers and rules change it, a failed save does not", () => {
  const data = sample();
  const gone = applyChats(data, { kind: "decide", ids: ["a", "b"], verdict: "continue" }) as typeof data;
  assert.deepEqual(gone.stopped.slice(0, 2).map((chat) => chat.decision), ["continue", "continue"]);
  const ruled = applyChats(data, { kind: "addRule", scope: "project", match: "~/notes", verdict: "continue" }) as typeof data;
  assert.equal(effective(ruled.stopped.find((chat) => chat.id === "c")!, ruled.rules).verdict, "continue");
  const removed = applyChats(ruled, { kind: "removeRule", id: ruled.rules.at(-1)!.id });
  assert.deepEqual((applyChats(removed, { kind: "restoreRule" }) as typeof data).rules, ruled.rules);
  const failed = applyChats(data, { kind: "decide", ids: ["a"], verdict: "continue" }, true) as typeof data;
  assert.deepEqual(failed.stopped, data.stopped);
  assert.equal(failed.problem, FAILED);
});

test("Continue answers, again takes it back; opening shows folder, Run now and Always", async () => {
  const said: unknown[] = [];
  const data = sample();
  const view = mount(element(data, "normal", { ...ACTIONS, decide: (ids, verdict) => said.push([ids, verdict]),
    addRule: (scope, match, verdict) => said.push([scope, match, verdict]) }));
  const find = (at: string): FakeElement => view.root.all().find((node: FakeElement) =>
    node.getAttribute("data-chat") === at)!;
  const button = (at: string, words: string): FakeElement => find(at).all().find((node: FakeElement) =>
    node.localName === "button" && node.textContent === words)!;
  button("a", "Continue").dispatch("click");
  assert.deepEqual(said.pop(), [["a"], "continue"]);
  find("b").all().find((node: FakeElement) => node.getAttribute("aria-label")?.startsWith("Why") === true)!
    .dispatch("click");
  await new Promise((done) => setTimeout(done, 30));
  assert.ok(find("b").textContent.includes("~/code/invoices"));
  button("b", "Run now");
  button("b", "Always leave").dispatch("click");
  assert.deepEqual(said.pop(), ["session", "b", "ignore"]);
});

test("a chat's state is its outline and a word, never another fill (D-547)", () => {
  const normal = drawn("normal");
  for (const status of ["wait", "go", "away", "working", "saving", "waiting", "done"]) {
    assert.ok(normal.includes(`data-status="${status}"`), status);
  }
  for (const word of ["waits for you", "working", "saving notes", "finished"]) assert.ok(normal.includes(word), word);
  assert.ok(!normal.includes("block--wait") && !normal.includes("block--drained"));
});
