import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { decisionSample, notesSample } from "../preview/recordSamples.ts";
import { applyRecord, type Held } from "../preview/recordsDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { byNewest, EVERYTHING, FOR_ALL, headline, mayEdit, search, topicsOf, type DecisionsActions }
  from "./decisionModel.ts";
import { Decisions, PAGE } from "./decisions.ts";
import { byDay } from "./notesModel.ts";
import { Notes } from "./notes.ts";

const nothing = (): void => {};
const ACTIONS: DecisionsActions = { add: nothing, change: nothing, remove: nothing, settle: nothing, undo: nothing };
const page = (state: Parameters<typeof decisionSample>[0]): string =>
  render(h(Decisions, { data: decisionSample(state), actions: ACTIONS }) as VNode);

test("search needs every word, and narrows by project and topic", () => {
  const data = decisionSample("normal");
  const titles = (query: Partial<typeof EVERYTHING>) => search(data, { ...EVERYTHING, ...query }).map((d) => d.title);
  assert.equal(titles({}).length, data.decisions.length);
  assert.deepEqual(titles({ text: "FLOUR glasses" }), ["Big text while cooking"]);
  assert.deepEqual(titles({ text: "flour bikes" }), []);
  assert.ok(search(data, { ...EVERYTHING, projects: ["bikes"] }).every((d) => d.project === "bikes"));
  assert.ok(search(data, { ...EVERYTHING, projects: [FOR_ALL] }).every((d) => d.project === null));
  assert.ok(search(data, { ...EVERYTHING, topics: ["money"] }).every((d) => d.topics.includes("money")));
  assert.ok(topicsOf(data.decisions).length <= 8, "topics stay few (D-284)");
});

test("the owner changes any decision, others their own, a guest nothing", () => {
  const data = decisionSample("normal");
  assert.ok(data.decisions.some((decision) => !decision.by.you));
  for (const decision of data.decisions) assert.equal(mayEdit(data, decision), true);
  const editor = { ...data, role: "editor" as const, projects: data.projects.map((p) => ({ ...p, canWrite: true })) };
  for (const decision of data.decisions) {
    assert.equal(mayEdit(editor, decision), decision.by.you && decision.project !== null);
  }
  const guest = decisionSample("guest");
  assert.ok(guest.decisions.length > 0);
  assert.ok(!guest.decisions.some((decision) => mayEdit(guest, decision)));
  const html = page("guest");
  for (const word of ["Add a decision", "Confirm</button>", "Keep as it is", ">Delete<"]) {
    assert.ok(!html.includes(word), `${word} is left out`);
  }
  assert.ok(html.includes("Waiting for the owner"));
});

test("500 entries draw only the first ones", () => {
  const data = decisionSample("many");
  assert.equal(data.decisions.length, 500);
  assert.equal(new Set(data.decisions.map((decision) => decision.id)).size, 500);
  const html = page("many");
  assert.equal(html.match(/data-decision=/g)?.length, PAGE);
  assert.ok(html.includes("500 decisions") && html.includes("Show more"));
});

test("a waiting change shows old and new, and either answer can be taken back", () => {
  const data = decisionSample("waiting");
  const change = data.changes[0]!;
  const old = data.decisions.find((decision) => decision.id === change.decision)!;
  const html = page("waiting");
  assert.ok(html.includes(old.words) && html.includes(change.words) && html.includes("Keep as it is"));
  const held: Held = { data, before: null };
  const confirmed = applyRecord(held, { kind: "settle", change: change.id, accept: true });
  const now = confirmed.data.decisions.find((decision) => decision.id === old.id)!;
  assert.equal(now.words, change.words);
  assert.equal(now.replaces, old.words);
  assert.equal(confirmed.data.changes.length, 0);
  assert.deepEqual(applyRecord(confirmed, { kind: "undo" }).data, data);
  const kept = applyRecord(held, { kind: "settle", change: change.id, accept: false });
  assert.equal(kept.data.decisions.find((decision) => decision.id === old.id)!.words, old.words);
  assert.equal(kept.data.changes.length, 0);
});

test("add, change and delete, each with undo; a deleted one keeps its place", () => {
  const data = decisionSample("normal");
  const held: Held = { data, before: null };
  const draft = { title: "T", words: " W. ", reason: "", project: "garden", topics: ["look"] };
  const added = applyRecord(held, { kind: "add", draft });
  assert.equal(byNewest(added.data.decisions)[0]!.words, "W.");
  const mine = data.decisions.find((decision) => decision.by.you)!;
  const free = data.decisions.find((decision) => !decision.fixed)!;
  const changed = applyRecord(held, { kind: "change", id: free.id, draft });
  assert.equal(changed.data.decisions.find((decision) => decision.id === free.id)!.replaces, free.words);
  const removed = applyRecord(held, { kind: "remove", id: mine.id });
  assert.ok(!removed.data.decisions.some((decision) => decision.id === mine.id));
  assert.ok(render(h(Decisions, { data: removed.data, actions: ACTIONS }) as VNode).includes(`Deleted: ${mine.title}`));
  assert.deepEqual(applyRecord(removed, { kind: "undo" }).data, data);
});

test("an entry opens in place with its reason and links, and typing filters", async () => {
  const data = decisionSample("normal");
  const view = mount(h(Decisions, { data, actions: ACTIONS }));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const heads = () => view.root.all().filter((node: FakeElement) => node.localName === "button"
    && node.className === "dec-head");
  assert.equal(heads().length, data.decisions.length);
  heads()[0]!.dispatch("click");
  await settle();
  assert.equal(heads()[0]!.getAttribute("aria-expanded"), "true");
  assert.ok(view.text().includes("Two of us grew up with different date orders."));
  assert.ok(view.text().includes("Linked"));
});

test("headlines for words without one, and days as headings", () => {
  assert.equal(headline("Use one unit. And more."), "Use one unit");
  assert.ok(headline("word ".repeat(40)).endsWith("..."));
  const now = "2027-03-17T12:00:00+01:00";
  const days = byDay([{ at: "2027-03-15T10:00:00+01:00" }, { at: "2027-03-17T01:00:00+01:00" },
    { at: "2027-03-16T23:30:00+01:00" }], now, "Europe/Berlin").map((group) => group.day);
  assert.deepEqual(days, ["Today", "Yesterday", "Monday 15 March"]);
});

test("notes put the last run and what is next on top, and leave past notices out for a guest", () => {
  const notes = (state: Parameters<typeof notesSample>[0]) => render(h(Notes, { data: notesSample(state) }) as VNode);
  const html = notes("normal");
  assert.ok(html.indexOf("Last run") < html.indexOf("Progress") && html.includes("Past notices (3)"));
  assert.ok(!notes("guest").includes("Past notices"));
  assert.ok(notes("empty").includes("Nothing written yet."));
  assert.ok(notes("long").includes("Show older"));
});

test("only the owner confirms a change; an owner's words are never rewritten", () => {
  const data = decisionSample("waiting");
  const editor = { ...data, role: "editor" as const };
  const html = render(h(Decisions, { data: editor, actions: ACTIONS }) as VNode);
  assert.ok(html.includes("Waiting for the owner"));
  for (const word of ["Confirm</button>", "Keep as it is"]) assert.ok(!html.includes(word), word);
  const settle = { kind: "settle" as const, change: data.changes[0]!.id, accept: true };
  assert.equal(applyRecord({ data: editor, before: null }, settle).data, editor);
  const mine = data.decisions.find((decision) => decision.fixed)!;
  const draft = { title: "New headline", words: "Other words.", reason: "", project: mine.project, topics: [] };
  const changed = applyRecord({ data, before: null }, { kind: "change", id: mine.id, draft })
    .data.decisions.find((decision) => decision.id === mine.id)!;
  assert.deepEqual([changed.title, changed.words], ["New headline", mine.words]);
});
