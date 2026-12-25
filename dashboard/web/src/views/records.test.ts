import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { decisionSample, notesSample, typoFix } from "../preview/recordSamples.ts";
import { answered, applyRecord, type Held, type RecordAction } from "../preview/recordsDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import {
  FOR_ALL, headline, listOf, mayEdit, progressOf, search, type DecisionsActions, type DecisionsData,
} from "./decisionModel.ts";
import { Decisions, PAGE } from "./decisions.ts";
import { byDay } from "./notesModel.ts";
import { Notes } from "./notes.ts";
import { diffWords } from "./typoModel.ts";

const nothing = (): void => {};
const ACTIONS: DecisionsActions = { add: nothing, talk: nothing, revert: nothing, close: nothing, settle: nothing,
  fix: nothing, retry: nothing, take: nothing, keep: nothing, takeAll: nothing, undo: nothing };
const drawn = (data: DecisionsData, start?: string): string =>
  render(h(Decisions, { data, actions: ACTIONS, ...(start === undefined ? {} : { start }) }) as VNode);
const after = (data: DecisionsData, ...actions: RecordAction[]): Held =>
  actions.reduce(applyRecord, { data, before: null } as Held);
const changes = (before: string, next: string) => diffWords(before, next)
  .flatMap((part) => part.to === undefined ? [] : [[part.from, part.to]]);
const of = (data: DecisionsData, title: string) => data.decisions.find((decision) => decision.title === title)!;
const finished = (data: DecisionsData, project?: string): DecisionsData => {
  let held = after(data, project === undefined ? { kind: "fix" } : { kind: "fix", project });
  while (held.data.run!.at < held.data.run!.ids.length) held = applyRecord(held, { kind: "fixStep" });
  return held.data;
};

test("two wordings differ word by word", () => {
  assert.deepEqual(changes("The same words.", "The same words."), []);
  assert.deepEqual(changes("Tell me abotu teh frost.", "Tell me about the frost."), [["abotu teh", "about the"]]);
  assert.deepEqual(changes("abotu frost the evning", "about frost the evening"),
    [["abotu", "about"], ["evning", "evening"]]);
  // punctuation is a change of its own, and an apostrophe belongs to its word
  assert.deepEqual(changes("Yes please, its late", "Yes, please, it's late"), [["", ","], ["its", "it's"]]);
  assert.deepEqual(changes("Do it eachday.", "Do it each day."), [["eachday", "each day"]]);
  assert.deepEqual(changes("Über die Bäume redn", "Über die Bäume reden"), [["redn", "reden"]]);
  assert.deepEqual(changes("a b c", "a c"), [["b", ""]]);
  assert.deepEqual(changes("", ""), []);
  // what stays and what goes, with their blanks, make the old words again
  const parts = diffWords("One  two\nthree, four", "One two three four five");
  assert.equal(parts.map((part) => part.from === "" ? "" : part.space + part.from).join(""), "One  two\nthree, four");
});

test("search needs every word, and finds the project's name", () => {
  const data = decisionSample("normal");
  assert.deepEqual(search(data, "FLOUR glasses").map((d) => d.title), ["Big text while cooking"]);
  assert.deepEqual(search(data, "flour bikes"), []);
  const html = drawn(data);
  assert.ok(html.includes("For all projects"), "the list is the projects");
  assert.ok(!html.includes("data-decision"), "none is open at the start");
});

test("the owner has any decision changed, others their own, a viewer nothing", () => {
  const data = decisionSample("normal");
  for (const decision of data.decisions) assert.equal(mayEdit(data, decision), true);
  const editor = { ...data, role: "editor" as const, projects: data.projects.map((p) => ({ ...p, canWrite: true })) };
  for (const decision of data.decisions) {
    assert.equal(mayEdit(editor, decision), decision.by.you && decision.project !== null);
  }
  const guest = decisionSample("guest");
  assert.ok(!guest.decisions.some((decision) => mayEdit(guest, decision)));
  const html = drawn(guest, "garden");
  for (const word of ["Fix typos", ">New<", ">Change<", ">Confirm<", "Keep as it is"]) {
    assert.ok(!html.includes(word), `${word} is left out`);
  }
  assert.ok(html.includes("Waiting for the owner"));
});

test("500 decisions draw only the first ones of an open project", () => {
  const data = decisionSample("many");
  assert.equal(data.decisions.length, 500);
  assert.equal(new Set(data.decisions.map((decision) => decision.id)).size, 500);
  const html = drawn(data, "garden");
  assert.equal(html.match(/data-decision=/g)?.length, PAGE);
  assert.ok(html.includes("Show more"));
});

test("a change to confirm comes first, and either answer can be taken back", () => {
  const data = decisionSample("waiting");
  const change = data.changes[0]!;
  const old = data.decisions.find((decision) => decision.id === change.decision)!;
  assert.equal(listOf(data, "bikes", data.decisions)[0], old);
  const html = drawn(data, "bikes");
  assert.ok(html.includes("1 to confirm") && html.includes("<ins>kilometres</ins>") && html.includes("<del>miles"));
  const confirmed = after(data, { kind: "settle", change: change.id, accept: true });
  const now = confirmed.data.decisions.find((decision) => decision.id === old.id)!;
  assert.deepEqual([now.words, now.replaces, confirmed.data.changes.length], [change.words, old.words, 0]);
  assert.deepEqual(applyRecord(confirmed, { kind: "undo" }).data, data);
  const kept = after(data, { kind: "settle", change: change.id, accept: false });
  assert.equal(kept.data.decisions.find((decision) => decision.id === old.id)!.words, old.words);
  const editor = { ...data, role: "editor" as const };
  assert.equal(after(editor, { kind: "settle", change: change.id, accept: true }).data, editor);
});

test("writing about a decision changes it at once, shown until closed, and can be taken back", () => {
  const data = decisionSample("normal");
  const beds = of(data, "Centimetres everywhere");
  const held = after(data, { kind: "talk", id: beds.id, text: "Leave the old beds as they are" },
    { kind: "answer", id: beds.id });
  const now = of(held.data, beds.title);
  assert.ok(now.words.includes("except for") && now.replaces === beds.words);
  assert.equal(held.data.talks[beds.id]!.before, beds.words);
  assert.deepEqual(held.data.talks[beds.id]!.messages.map((message) => message.from), ["you", "assistant"]);
  const back = applyRecord(held, { kind: "revert", id: beds.id });
  assert.equal(of(back.data, beds.title).words, beds.words);
  assert.equal(back.data.talks[beds.id]!.before, null);
  assert.equal(applyRecord(held, { kind: "close", id: beds.id }).data.talks[beds.id]!.before, null);
  assert.equal(answered("Words.", "why is that?").words, "Words.");
  // a new one is said in the box
  const added = after(data, { kind: "add", project: "garden", words: "Water in the evening. Not at noon." });
  const first = listOf(added.data, "garden", added.data.decisions)[0]!;
  assert.deepEqual([first.title, first.words], ["Water in the evening", "Water in the evening. Not at noon."]);
  assert.deepEqual(applyRecord(added, { kind: "undo" }).data, data);
});

test("a typo run counts up per project; corrections are taken, kept, tried again", () => {
  const data = decisionSample("normal");
  const started = after(data, { kind: "fix" });
  assert.deepEqual(progressOf(started.data, "garden"), {
    done: 0, of: data.decisions.filter((decision) => decision.project === "garden").length });
  const done = finished(data);
  const frost = of(done, "Frost warnings by evening");
  assert.ok(done.fixes[frost.id]!.words!.includes("about frost the evening"));
  assert.equal(frost.words, of(data, frost.title).words, "nothing changes by itself");
  const html = drawn(done, "garden");
  assert.ok(html.includes("<rt>about</rt>") && html.includes("Take it") && html.includes("Keep mine"));
  assert.equal(html.match(/data-decision=/g)!.length, 1, "the others step aside");
  const taken = after(done, { kind: "take", id: frost.id });
  assert.equal(of(taken.data, frost.title).words, done.fixes[frost.id]!.words);
  assert.equal(of(applyRecord(taken, { kind: "undo" }).data, frost.title).words, frost.words);
  assert.equal(after(done, { kind: "keep", id: frost.id }).data.fixes[frost.id], undefined);
  const failed = Object.entries(done.fixes).find(([, fix]) => fix.words === null)!;
  assert.ok(drawn(done, data.decisions.find((d) => d.id === Number(failed[0]))!.project ?? FOR_ALL)
    .includes("Try again"));
  const again = after(done, { kind: "retry", id: Number(failed[0]) });
  assert.equal(typeof again.data.fixes[Number(failed[0])]!.words, "string");
  const all = after(done, { kind: "takeAll" });
  assert.ok(Object.values(all.data.fixes).every((fix) => fix.words === null));
  assert.equal(typoFix("Nothing wrong here.", false), undefined);
});

test("a project opens into its decisions in full, a chat only under the one to change", async () => {
  const data = decisionSample("normal");
  const closed: number[] = [];
  const view = mount(h(Decisions, { data, actions: { ...ACTIONS, close: (id: number) => closed.push(id) } }));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const all = () => view.root.all() as FakeElement[];
  const entries = () => all().filter((node) => node.localName === "li");
  const button = (label: string) => all().filter((node) => node.localName === "button" && node.textContent === label);
  assert.equal(entries().length, 0);
  all().filter((node) => node.localName === "button" && node.className === "block-link")[1]!.dispatch("click");
  await settle();
  const garden = data.decisions.filter((d) => d.project === "garden");
  assert.equal(entries().length, garden.length);
  for (const decision of garden) assert.ok(view.text().includes(decision.words), decision.title);
  assert.ok(view.text().includes("Two of us grew up with different date orders."));
  assert.ok(!all().some((node) => node.localName === "textarea"), "no box until asked for");
  button("Change")[0]!.dispatch("click");
  await settle();
  assert.equal(button("Change")[0]!.getAttribute("aria-expanded"), "true");
  assert.equal(all().filter((node) => node.localName === "textarea").length, 1);
  button("Change")[0]!.dispatch("click");
  await settle();
  assert.equal(closed.length, 1);
  button("New")[0]!.dispatch("click");
  await settle();
  assert.ok(all().some((node) => node.localName === "textarea"
    && node.getAttribute("aria-label") === "A new decision, garden planner"));
});

test("a change shows the new words marked, the old ones only on asking", () => {
  const data = decisionSample("normal");
  const beds = of(data, "Centimetres everywhere");
  const held = after(data, { kind: "talk", id: beds.id, text: "Leave the old beds as they are" },
    { kind: "answer", id: beds.id });
  const html = drawn(held.data, "garden");
  assert.ok(html.includes("<ins>except</ins>") && !html.includes("<del>"));
  assert.ok(html.includes("changed just now") && !html.includes("Before:"));
});

test("nothing decided yet: one line and the box", () => {
  const html = drawn(decisionSample("empty"));
  assert.ok(html.includes("Nothing decided yet.") && html.includes(">New<"));
  assert.ok(!html.includes("Fix typos") && !html.includes("Search all") && !html.includes("textarea"));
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

test("a highlighted project's block is marked, the others can be, the common one never", () => {
  const html = render(h(Decisions, { data: decisionSample("normal"), actions: ACTIONS,
    marked: new Set(["bikes"]) }) as VNode);
  assert.equal(html.match(/block--marked/g)?.length, 1);
  assert.equal(html.match(/marked-host/g)?.length, decisionSample("normal").projects.length);
});
