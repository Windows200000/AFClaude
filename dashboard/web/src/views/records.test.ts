import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { decisionSample, typoFix } from "../preview/recordSamples.ts";
import { answered, applyRecord, type Held, type RecordAction } from "../preview/recordsDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import {
  BARE, FOR_ALL, headline, hits, inForce, listOf, mayAdd, mayEdit, progressOf, related, search, typedWords,
  type Decision, type DecisionsActions, type DecisionsData,
} from "./decisionModel.ts";
import { Decisions, PAGE } from "./decisions.ts";
import { compose, diffWords, typoParts } from "./typoModel.ts";

const nothing = (): void => {};
const ACTIONS: DecisionsActions = { add: nothing, talk: nothing, revert: nothing, close: nothing, settle: nothing,
  confirm: nothing, fix: nothing, retry: nothing, take: nothing, word: nothing, keep: nothing, takeAll: nothing, undo: nothing,
  tidyStart: nothing, tidyDecide: nothing, tidyUndo: nothing, offerAnswer: nothing, global: nothing };
const drawn = (data: DecisionsData, start?: string, startAt?: string): string =>
  render(h(Decisions, { data, actions: ACTIONS, ...(start === undefined ? {} : { start }),
    ...(startAt === undefined ? {} : { startAt }) }) as VNode);
/** What one opened decision shows. */
const opened = (data: DecisionsData, decision: Decision): string =>
  drawn(data, decision.project ?? FOR_ALL, decision.id);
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

test("who may write in a project has its decisions changed, a viewer nothing (D-735)", () => {
  const data = decisionSample("normal");
  for (const decision of data.decisions) assert.equal(mayEdit(data, decision), true);
  const editor = { ...data, role: "editor" as const, projects: data.projects.map((p) => ({ ...p, canWrite: true })) };
  for (const decision of data.decisions) {
    assert.equal(mayEdit(editor, decision), mayAdd(editor, decision.project));
  }
  const guest = decisionSample("guest");
  assert.ok(!guest.decisions.some((decision) => mayEdit(guest, decision)));
  const waiting = guest.decisions.find((decision) => decision.id === guest.changes[0]!.decision)!;
  const html = opened(guest, waiting);
  for (const word of ["Fix typos", ">New<", "<textarea", ">Confirm<", "Keep as it is"]) {
    assert.ok(!html.includes(word), `${word} is left out`);
  }
  assert.ok(html.includes(waiting.project === null ? "Waiting for the owner" : "Waiting for an editor or manager"));
  // D-735: who writes in a project says yes to its own decisions; one for all projects is the owner's
  const writer = { ...guest, role: "editor" as const, projects: guest.projects.map((p) => ({ ...p, canWrite: true })) };
  assert.equal(opened(writer, waiting).includes(">Confirm<"), waiting.project !== null);
  assert.ok(!opened(writer, { ...waiting, project: null }).includes(">Confirm<"));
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
  assert.ok(listOf(data, "bikes", data.decisions).slice(0, 2).includes(old), "what waits comes first");
  assert.ok(drawn(data, "bikes").includes("To confirm"), "the title says it waits");
  const html = opened(data, old);
  assert.ok(html.includes("2 to confirm") && html.includes("<ins>kilometres</ins>") && html.includes("<del>miles"));
  const confirmed = after(data, { kind: "settle", change: change.id, accept: true });
  const now = confirmed.data.decisions.find((decision) => decision.id === old.id)!;
  assert.deepEqual([inForce(now), now.words, now.before, confirmed.data.changes.length],
    [change.words, old.words, inForce(old), 0]);
  assert.deepEqual(applyRecord(confirmed, { kind: "undo" }).data, data);
  const kept = after(data, { kind: "settle", change: change.id, accept: false });
  assert.equal(inForce(kept.data.decisions.find((decision) => decision.id === old.id)!), inForce(old));
  // D-735: who writes in its project may say yes; who only reads there may not
  const editor = (canWrite: boolean) => ({ ...data, role: "editor" as const,
    projects: data.projects.map((project) => ({ ...project, canWrite })) });
  const reader = editor(false);
  assert.equal(after(reader, { kind: "settle", change: change.id, accept: true }).data, reader);
  assert.equal(after(editor(true), { kind: "settle", change: change.id, accept: true }).data.changes.length, 0);
});

test("writing about a decision changes it at once, shown until closed, and can be taken back", () => {
  const data = decisionSample("normal");
  const beds = of(data, "Centimetres everywhere");
  const held = after(data, { kind: "talk", id: beds.id, text: "Leave the old beds as they are" },
    { kind: "answer", id: beds.id });
  const now = of(held.data, beds.title);
  assert.equal(now.words, beds.words, "what was said first stays word for word");
  assert.equal(now.also.at(-1)!.words, "Leave the old beds as they are");
  assert.ok(now.rule !== beds.rule && now.before === inForce(beds));
  assert.equal(held.data.talks[beds.id]!.before, inForce(beds));
  assert.deepEqual(held.data.talks[beds.id]!.messages.map((message) => message.from), ["you", "assistant"]);
  const back = applyRecord(held, { kind: "revert", id: beds.id });
  assert.equal(inForce(of(back.data, beds.title)), inForce(beds));
  assert.deepEqual(of(back.data, beds.title).also, beds.also);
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
  assert.ok(html.includes("<rt>about</rt>") && html.includes("Take all") && html.includes("Keep mine"));
  assert.equal(html.match(/data-decision=/g)!.length, 1, "the others step aside");
  const taken = after(done, { kind: "take", id: frost.id });
  assert.equal(of(taken.data, frost.title).words, done.fixes[frost.id]!.words);
  assert.equal(of(applyRecord(taken, { kind: "undo" }).data, frost.title).words, frost.words);
  assert.equal(after(done, { kind: "keep", id: frost.id }).data.fixes[frost.id], undefined);
  const failed = Object.entries(done.fixes).find(([, fix]) => fix.words === null)!;
  assert.ok(drawn(done, data.decisions.find((d) => d.id === failed[0])!.project ?? FOR_ALL)
    .includes("Try again"));
  const again = after(done, { kind: "retry", id: failed[0] });
  assert.equal(typeof again.data.fixes[failed[0]]!.words, "string");
  const all = after(done, { kind: "takeAll" });
  assert.ok(Object.values(all.data.fixes).every((fix) => fix.words === null));
  assert.equal(typoFix("Nothing wrong here.", false), undefined);
});

test("each fix is taken, rewritten or dismissed on its own; a dismissed one is not proposed again", () => {
  const done = finished(decisionSample("normal"));
  const frost = of(done, "Frost warnings by evening");
  const id = frost.id;
  const open = drawn(done, "garden");
  assert.equal(open.match(/class="typo-word"/g)!.length, 4);
  const taken = after(done, { kind: "word", id, at: 0, how: "taken" });
  assert.ok(of(taken.data, frost.title).words.startsWith("Tell me about frost the evning"));
  const written = after(taken.data, { kind: "word", id, at: 1, how: "written", word: " night " });
  assert.ok(of(written.data, frost.title).words.includes("the night before, not on teh"));
  const dismissed = after(written.data, { kind: "word", id, at: 2, how: "dismissed" });
  assert.equal(of(dismissed.data, frost.title).words, of(written.data, frost.title).words);
  const html = drawn(dismissed.data, "garden");
  for (const look of ["typo-set--taken", "typo-set--written", "typo-set--dismissed", "Take the rest"]) {
    assert.ok(html.includes(look), look);
  }
  assert.equal(html.match(/class="typo-word"/g)!.length, 1);
  assert.equal(of(dismissed.data, frost.title).before, frost.words, "how it read before the first of them");
  // each step can be taken back
  assert.equal(applyRecord(dismissed, { kind: "undo" }).data.fixes[id]!.settled![2], undefined);
  const last = after(dismissed.data, { kind: "word", id, at: 3, how: "taken" });
  assert.equal(last.data.fixes[id], undefined);
  assert.ok(of(last.data, frost.title).words.endsWith("not on teh morning when it's too late."));
  // a second run leaves "teh" alone
  const again = finished(last.data);
  assert.equal(again.fixes[id], undefined);
  assert.equal(after(done, { kind: "word", id, at: 0, how: "written", word: "  " }).data, done);
});

test("a run of mistyped words is one fix per word", () => {
  const parts = typoParts("see teh abotu it", "see the about it");
  assert.deepEqual(parts.filter((part) => part.to !== undefined).map((part) => part.to), ["the", "about"]);
  assert.equal(compose(parts, (at, part) => at === 1 ? part.to : undefined), "see teh about it");
});

/** A page one can press, with the ways to find what is on it. */
function pressable(data: DecisionsData, actions: DecisionsActions = ACTIONS) {
  const view = mount(h(Decisions, { data, actions }));
  const all = () => view.root.all() as FakeElement[];
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const press = async (node: FakeElement | undefined) => {
    assert.ok(node, "there is such a button");
    node.dispatch("click");
    await settle();
  };
  const buttons = () => all().filter((node) => node.localName === "button");
  return { view, all, press, buttons,
    row: (title: string) => buttons().find((node) => node.className === "dec-row"
      && node.textContent.startsWith(title)),
    named: (label: string) => buttons().find((node) => node.textContent.startsWith(label)) };
}

test("a project opens into titles; a title opens into everything, with the box to change it", async () => {
  const data = decisionSample("normal");
  const closed: string[] = [];
  const { view, all, press, buttons, row } = pressable(data,
    { ...ACTIONS, close: (id: string) => closed.push(id) });
  assert.equal(all().filter((node) => node.localName === "li").length, 0);
  await press(buttons().filter((node) => node.className.startsWith("block-link"))[1]);
  const garden = data.decisions.filter((d) => d.project === "garden");
  assert.equal(buttons().filter((node) => node.className === "dec-row").length, garden.length);
  for (const decision of garden) assert.ok(!view.text().includes(decision.words), "only titles");
  const dates = of(data, "Dates as day and month");
  await press(row(dates.title));
  assert.equal(row(dates.title)!.getAttribute("aria-expanded"), "true");
  assert.ok(view.text().includes(dates.words) && view.text().includes(dates.also[0]!.words));
  assert.equal(all().filter((node) => node.localName === "textarea").length, 1);
  await press(row(dates.title));
  assert.deepEqual(closed, [dates.id]);
  assert.ok(!view.text().includes(dates.words));
  await press(buttons().find((node) => node.textContent === "New"));
  assert.ok(all().some((node) => node.localName === "textarea"
    && node.getAttribute("aria-label") === "A new decision, garden planner"));
});

const PARTS = ["What holds, in full", "AFClaude's reading", "Applies to", "Keywords", "Topics", "Decisions linked to it",
  "It also replaced", "How it read before", "Changed by", "Confirmed by"];

test("everything a decision carries is shown, and nothing it does not have", () => {
  const data = decisionSample("normal");
  const beds = of(data, "Centimetres everywhere");
  const html = opened(data, beds);
  for (const word of ["Your words", "Clarified, ", "Inches are fine while typing", ...PARTS.slice(0, 9),
    "Every length is shown in centimetres", "Beds, spacing and plant heights", ">units<", ">data<",
    "Said in a message of yours", "The setting that let each person pick a unit", "Counts, but the old beds",
    "Bed sizes may be typed", "Decided by you", "D-024"]) {
    assert.ok(html.includes(word), `${word} is shown`);
  }
  assert.ok(html.indexOf("Your words") < html.indexOf("Decisions linked to it")
    && html.indexOf("Decisions linked to it") < html.indexOf("What holds, in full"), "the most telling first");
  assert.ok(opened(data, of(data, "A copy before every import")).includes("Confirmed by you"));
  const bare: Decision = { ...BARE, id: "D-900", title: "Bare", words: "Only words.", by: { name: "Sam", you: false },
    project: "garden", at: data.now };
  const plain = opened({ ...data, decisions: [bare] }, bare);
  assert.ok(plain.includes("Sam&#39;s words") || plain.includes("Sam's words"));
  for (const word of [...PARTS, "dec-affects", 'class="dec-tag"']) assert.ok(!plain.includes(word), `${word} is left out`);
  // a rule that only says the title or the words again is not repeated
  const same = { ...bare, rule: "Only words." };
  assert.ok(!opened({ ...data, decisions: [same] }, same).includes("What holds"));
});

test("what touches a decision shows from both ends, and what its text names", () => {
  const data = decisionSample("normal");
  const lines = (title: string) => related(data, of(data, title))
    .map((line) => [line.how, line.other?.title ?? line.id]);
  const loud = lines("Nothing loud before nine");
  assert.ok(loud.some(([how, title]) => how === "Replaces part of" && title === "Short answers first"));
  assert.ok(loud.some(([how, title]) => how === "Clashes with" && title === "Frost warnings by evening"));
  assert.ok(loud.some(([how]) => how === "Also names"), "D-22 in its text");
  assert.ok(lines("Short answers first").some(([how, title]) => how === "Partly replaced by"
    && title === "Nothing loud before nine"));
  assert.ok(lines("Deleted recipes stay 30 days").some(([how, title]) => how === "Needed by"
    && title === "Photos are stored twice"));
  assert.ok(lines("Centimetres everywhere").some(([how]) => how === "Made more exact by"));
  assert.ok(drawn(data, FOR_ALL, of(data, "Short answers first").id).includes("Partly replaced"), "the title says it already");
  assert.ok(opened(data, of(data, "Short answers first")).includes("No longer holds here: that a warning"));
  // one that is gone is said to be gone
  const old = of(data, "Miles for distances");
  const gone = { ...old, links: [{ to: "D-7777", kind: "replaces" as const, part: null }] };
  assert.ok(opened({ ...data, decisions: [gone] }, gone).includes("D-7777, no longer kept"));
});

test("a title it touches opens that one, with a way back; a keyword shows the others", async () => {
  const data = decisionSample("normal");
  const { view, press, buttons, row, named } = pressable(data);
  await press(buttons().filter((node) => node.className.startsWith("block-link"))[1]);
  await press(row("Dates as day and month"));
  await press(buttons().find((node) => node.className.startsWith("dec-link")
    && node.textContent.startsWith("Plants by their common names")));
  assert.equal(row("Plants by their common names")!.getAttribute("aria-expanded"), "true");
  await press(named("‹ Back to “Dates as day and month”"));
  assert.equal(row("Dates as day and month")!.getAttribute("aria-expanded"), "true");
  assert.equal(named("‹ Back"), undefined);
  const tag = () => buttons().find((node) => node.className === "dec-tag" && node.textContent === "format");
  await press(tag());
  assert.equal(tag()!.getAttribute("aria-expanded"), "true");
  assert.ok(buttons().some((node) => node.className.startsWith("dec-link")
    && node.textContent.startsWith("Centimetres everywhere")));
  await press(tag());
  assert.ok(!view.text().includes("Others with"));
});

test("search looks in every field and shows where it hit", () => {
  const data = decisionSample("normal");
  const full: Decision = { ...BARE, id: "D-901", title: "Theme", words: "alpha", by: { name: "Sam", you: false },
    project: "garden", at: data.now, also: [{ label: "Added later", words: "bravo", at: null }], rule: "charlie",
    reading: "delta", scope: "echo", keywords: ["foxtrot"], topics: ["golf"], source: "hotel", status: "india",
    supersedes: "juliett", links: [{ to: "D-001", kind: "replaces", part: "kilo" }], before: "lima",
    changed: { at: data.now, by: "mike" }, confirmed: { at: data.now, by: "november" } };
  const all = { ...data, decisions: [full] };
  for (const [word, label] of [["alpha", "Words"], ["bravo", "Added later"], ["charlie", "What holds"],
    ["delta", "AFClaude's reading"], ["echo", "Applies to"], ["foxtrot", "Keywords"], ["golf", "Topics"],
    ["hotel", "Said"], ["india", "State"], ["juliett", "Replaces"], ["kilo", "Replaces in part"], ["lima", "Before"],
    ["mike", "Changed by"], ["november", "Confirmed by"], ["d-901", "Number"], ["sam", "Decided by"],
    ["garden", "Project"]] as const) {
    assert.deepEqual(search(all, word), [full], word);
    assert.deepEqual(hits(all, full, typedWords(word)).map((hit) => hit.label), [label], word);
  }
  assert.deepEqual(hits(all, full, ["theme"]), [], "a title hit shows in the title");
  const long = { ...full, rule: `${"x ".repeat(60)}needle${" y".repeat(60)}` };
  const [hit] = hits({ ...data, decisions: [long] }, long, ["needle"]);
  assert.ok(hit!.text.length < 100 && hit!.text.startsWith("... ") && hit!.text.endsWith(" ..."));
});

test("an entry of AFClaude's own waits for a yes or no", () => {
  const data = decisionSample("waiting");
  const own = data.decisions.find((decision) => decision.proposed)!;
  const html = opened(data, own);
  assert.ok(html.includes("AFClaude proposes this") && html.includes("Do not take it on"));
  assert.ok(!html.includes("<textarea"));
  const yes = after(data, { kind: "confirm", id: own.id, accept: true });
  assert.equal(yes.data.decisions.find((decision) => decision.id === own.id)!.proposed, false);
  const no = after(data, { kind: "confirm", id: own.id, accept: false });
  assert.ok(!no.data.decisions.some((decision) => decision.id === own.id));
  assert.deepEqual(applyRecord(no, { kind: "undo" }).data, data);
});

test("a change shows the new words marked, the old ones not beside them", () => {
  const data = decisionSample("normal");
  const beds = of(data, "Centimetres everywhere");
  const held = after(data, { kind: "talk", id: beds.id, text: "Leave the old beds as they are" },
    { kind: "answer", id: beds.id });
  const html = opened(held.data, of(held.data, beds.title));
  assert.ok(html.includes("<ins>") && !html.includes("<del>"));
  assert.ok(html.includes("Changed by you just now") && !html.includes("How it read before"));
});

test("nothing decided yet: one line and the box", () => {
  const html = drawn(decisionSample("empty"));
  assert.ok(html.includes("Nothing decided yet.") && html.includes(">New<"));
  assert.ok(!html.includes("Fix typos") && !html.includes("Search all") && !html.includes("textarea"));
});

test("headlines for words without one", () => {
  assert.equal(headline("Use one unit. And more."), "Use one unit");
  assert.ok(headline("word ".repeat(40)).endsWith("..."));
});

test("a highlighted project's block is marked, the others can be, the common one never", () => {
  const html = render(h(Decisions, { data: decisionSample("normal"), actions: ACTIONS,
    marked: new Set(["bikes"]) }) as VNode);
  assert.equal(html.match(/block--marked/g)?.length, 1);
  assert.equal(html.match(/marked-host/g)?.length, decisionSample("normal").projects.length);
});
