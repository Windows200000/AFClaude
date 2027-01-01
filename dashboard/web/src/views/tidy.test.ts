import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { decisionSample, withTidy, type DecisionState } from "../preview/recordSamples.ts";
import { applyRecord, type Held, type RecordAction } from "../preview/recordsDemo.ts";
import type { FakeElement } from "../testing/dom.ts";
import { browser, mount } from "../testing/mount.ts";
import { CALM_MS } from "../components/calm.ts";
import { PreviewApp } from "../preview/previewApp.ts";
import { TidyOfferPopup } from "./tidy.ts";
import { FOR_ALL, waitingGlobal, type DecisionsActions, type DecisionsData } from "./decisionModel.ts";
import { Decisions } from "./decisions.ts";
import { byTopic } from "./globalDecisions.ts";
import { approvedOnes, openOnes, savedBy, sizeWords, tidyState, NO_TIDY, type Suggestion } from "./tidyModel.ts";
import { COMMON_CARDS, GARDEN_CARDS } from "../preview/tidyCards.ts";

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
  for (const word of [">Tidy up<", "tidy-acts", "with Undo", "Approve for all"]) {
    assert.ok(!html.includes(word), word);
  }
  assert.equal(after({ data, before: null }, { kind: "tidyStart", project: "garden" }).data, data);
  assert.equal(after({ data, before: null }, { kind: "global", id: waitingGlobal(data)[0]!.id, accept: true }).data, data);
});

test("each approval counts at once, can be undone, and a stale one can only be rejected", () => {
  const start = held("tidy-waiting");
  const open = openOnes(garden(start.data));
  assert.deepEqual(open.map((one) => one.kind), ["merge", "shorten", "remove", "shorten", "shorten"]);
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
  assert.ok(view.text().includes("1 of 5") && view.text().includes("become one entry."));
  assert.ok(!view.text().includes("Your bed plan wish"), "one at a time");
  await view.press(view.button("All by kind"));
  assert.ok(view.text().includes("Your bed plan wish"));
  assert.ok(view.text().includes("Merge (1)") && view.text().includes("Shorten (3)"));
});

/** The preview at `path`, with its popup state chosen in the list of states and a calm moment gone by. */
async function offered(path: string, state: string, before: (all: () => FakeElement[]) => void = () => {}) {
  const at = browser(path);
  const view = mount(h(PreviewApp, { env: at.env }));
  const all = () => view.root.all();
  await new Promise((later) => setTimeout(later, 20));
  before(all);
  const list = all().find((node) => node.localName === "select" && node.getAttribute("aria-label") === null)!;
  list.value = state;
  list.dispatch("change");
  await new Promise((later) => setTimeout(later, CALM_MS + 150));
  return { view, all, path: at.path, dialogs: () => all().filter((node) => node.localName === "dialog") };
}

test("the popup shows on Home, one alone though two are due, and \"Not now\" moves nothing", async () => {
  const { view, path, dialogs } = await offered("/", "offer-limit");
  assert.equal(dialogs().length, 1);
  assert.ok(view.text().includes("The decisions of Garden planner have grown so much")
    && view.text().includes("no longer gets all your exact words"));
  assert.ok(view.text().includes("Nothing changes without your approval."));
  await view.press(view.button("Not now"));
  await new Promise((later) => setTimeout(later, CALM_MS + 150));
  assert.equal(dialogs().length, 0, "the second one waits for the next load");
  assert.equal(path(), "/");
});

test("\"Start\" leads to the project on the Decisions page, where Claude is reading", async () => {
  const { view, path, dialogs } = await offered("/", "offer-reminder");
  assert.ok(view.text().includes("grown by 18% since"));
  await view.press(view.button("Start"));
  await new Promise((later) => setTimeout(later, 20));
  assert.equal(dialogs().length, 0);
  assert.equal(path(), "/decisions/garden");
  assert.ok(view.text().includes("Claude is reading:"));
});

test("it comes on whatever page is open", async () => {
  const { path, dialogs, all, view } = await offered("/", "offer-limit", () => {});
  await view.press(view.button("Not now"));
  assert.equal(dialogs().length, 0);
  // chosen again, and another page opened before the calm moment is there
  const list = all().find((node) => node.localName === "select" && node.getAttribute("aria-label") === null)!;
  list.value = "offer-reminder";
  list.dispatch("change");
  await view.press(all().find((node) => node.localName === "a" && node.textContent === "Projects"
    && node.className !== "preview-link")!);
  await new Promise((later) => setTimeout(later, CALM_MS + 150));
  assert.equal(path(), "/queue");
  assert.equal(dialogs().length, 1);
});

test("it waits while someone types, and comes when that is over", async () => {
  let field: FakeElement | undefined;
  const { view, dialogs } = await offered("/", "offer-limit", (all) => {
    field = all().find((node) => node.localName === "textarea")!;
    field.focus();
  });
  assert.equal(dialogs().length, 0);
  view.document.activeElement = null;
  await new Promise((later) => setTimeout(later, CALM_MS + 150));
  assert.equal(dialogs().length, 1);
});

test("it never comes at sign-in or set-up, nor for someone who may not write", () => {
  const data = held("offer-limit").data;
  const shown = (ready: boolean, role: DecisionsData["role"]) => {
    const view = mount(h(TidyOfferPopup, { data: { ...data, role }, ready, onAnswer: nothing }));
    return view;
  };
  const views = [shown(false, "owner"), shown(true, "viewer")];
  return new Promise<void>((done) => setTimeout(() => {
    for (const view of views) assert.ok(!view.root.all().some((node) => node.localName === "dialog"));
    done();
  }, CALM_MS + 150));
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

const every = (): Suggestion[] => [...GARDEN_CARDS, ...COMMON_CARDS].map((spec, at) =>
  ({ ...spec.card, id: at + 1, status: "open", staleWhy: null, decidedAt: null }));

/** One suggestion, drawn as the only one that waits. */
async function review(one: Suggestion) {
  const data = { ...held("tidy-waiting").data, tidy: { garden: { run: null, suggestions: [one] } } };
  const view = mount(h(Decisions, { data, actions: ACTIONS, start: "garden" }));
  const all = () => view.root.all();
  const tags = (name: string) => all().filter((node) => node.localName === name).map((node) => node.textContent);
  return { view, all, tags };
}
const titled = (title: string): Suggestion =>
  every()[[...GARDEN_CARDS, ...COMMON_CARDS].findIndex((spec) => spec.titles[0] === title)]!;

/** The same, with the closed line pressed. */
async function opened(one: Suggestion) {
  const made = await review(one);
  await made.view.press(made.view.button("Whole text before and after"));
  return made;
}

test("every case says first what happens to the owner's words", () => {
  for (const one of every()) assert.match(one.lines[0]!, /words|sentence/i, one.lines[0]);
  const types = new Set(every().flatMap((one) => one.rows.map((row) => row.type)));
  assert.deepEqual([...types].sort(), ["diff", "entry", "from", "gone", "list", "lost", "note"]);
});

test("open are the sentence, what is dropped, what replaces it and the buttons; the rest is closed (D-722)", async () => {
  const one = titled("Water in the morning");
  const { view, all, tags } = await review(one);
  const text = view.text();
  assert.ok(text.indexOf(one.sentence) < text.indexOf("Your words, dropped"));
  assert.ok(text.indexOf("Your words, dropped") < text.indexOf("Replaced by"));
  assert.ok(text.indexOf("Replaced by") < text.indexOf("Approve"));
  assert.ok(text.indexOf("Reject") < text.indexOf("Whole text before and after"));
  assert.deepEqual(tags("del"), ["Please", "Go and look up how others do it."], "Claude's words never (D-725)");
  assert.ok(text.includes("Please water in the morning"), "a piece stands whole");
  assert.ok(text.includes(one.replacedBy[0]!.pieces[0]!));
  assert.ok(!text.includes("Claude") && !text.includes(one.lines[0]!) && !text.includes("[D-025]")
    && !text.includes("after approval"));
  assert.equal(all().filter((node) => node.localName === "pre").length, 0);
  assert.equal(all().filter((node) => node.localName === "article").length, 1);
});

test("what holds the words already stands under its title, each holder, nothing crossed out in it (D-726)", async () => {
  const one = titled("Printed bed plan");
  const { view, tags } = await review(one);
  const text = view.text();
  assert.equal(text.split("Already in").length, 3);
  for (const by of one.replacedBy) assert.ok(text.includes(by.title) && text.includes(by.pieces[0]!), by.title);
  assert.deepEqual(tags("del"), ["Write dates as 3 April on it.", "Use centimetres everywhere on it."]);
  const none = await review(titled("Bed plan for Saturday"));
  assert.ok(!none.view.text().includes("Already in") && !none.view.text().includes("Replaced by"));
});

test("none of the owner's words dropped is said so", async () => {
  for (const title of ["A copy before every import", "Plants by their common names", "Nothing loud before nine"]) {
    const { view, tags } = await review(titled(title));
    assert.ok(view.text().includes("None of your words are dropped.") && tags("del").length === 0, title);
  }
});

test("those approve themselves and stand with the approved ones, with Undo (D-728)", () => {
  const data = held("tidy-waiting").data;
  const all = [...garden(data).suggestions, ...(data.tidy?.[""]?.suggestions ?? [])];
  assert.ok(all.some((one) => one.dropped.length === 0));
  for (const one of all) if (one.dropped.length === 0) assert.equal(one.status, "approved", one.sentence);
  const itself = garden(data).suggestions.find((one) => one.kind === "categories")!;
  assert.ok(approvedOnes(garden(data), data.now).includes(itself));
});

test("that it holds for every project is said only with more than one (D-727)", async () => {
  const one = titled("Nothing loud before nine");
  assert.ok((await review(one)).view.text().includes("It applies to every project."));
  const start = held("tidy-waiting").data;
  const data = { ...start, projects: start.projects.slice(0, 1), tidy: { garden: { run: null, suggestions: [one] } } };
  assert.ok(!drawn(data, "garden").includes("It applies to every project."));
});

test("a stale one says in one line that it can only be rejected", async () => {
  const one: Suggestion = { ...titled("Dates as day and month"), status: "stale", staleWhy: "it has changed" };
  const { view } = await review(one);
  assert.ok(view.text().includes("Out of date, it can only be rejected.") && !view.text().includes("it has changed"));
  assert.throws(() => view.button("Approve"));
  await view.press(view.button("Whole text before and after"));
  assert.ok(view.text().includes("Out of date: it has changed."));
});

test("the closed line holds what stood there: lines, rows, why and the whole texts", async () => {
  const one = titled("Water in the morning");
  const { view } = await opened(one);
  for (const word of [one.lines[0]!, one.what, "[D-025]", "[D-026]", one.reason, "D-025 after approval"]) {
    assert.ok(view.text().includes(word), word);
  }
});

test("a summary that goes stands behind the closed line", async () => {
  const { view, tags } = await opened(titled("Nothing loud before nine"));
  assert.deepEqual(tags("li").slice(0, 2), ["Your words stay exactly as they are",
    "Claude's summary goes, it repeats your words"]);
  assert.ok(view.text().includes("Claude's summary goes (48 characters)"));
  assert.ok(tags("del").some((text) => text.includes("night events wait")));
});

test("a long unchanged stretch is folded and opens; what goes is crossed out", async () => {
  const { view, tags } = await opened(titled("Nothing that costs money"));
  assert.ok(tags("del").some((text) => text.includes("I think I mentioned this before somewhere.")));
  const fold = view.root.all().find((node) => node.localName === "button" && /words unchanged/.test(node.textContent))!;
  // the whole texts below hold it anyway: look at the change alone
  const change = () => view.root.all().filter((node) => node.className === "tidy-text").map((node) => node.textContent);
  assert.ok(!change().join("").includes("I had one of those"));
  await view.press(fold);
  assert.ok(change().join("").includes("I had one of those"));
});

test("a merge marks each piece with its number and shows what is lost", async () => {
  const { view, tags } = await opened(titled("Water in the morning"));
  assert.ok(view.text().includes("[D-025]") && view.text().includes("[D-026]"));
  assert.ok(tags("del").some((text) => text.includes("Go and look up how others do it.")));
  const kept = await opened(titled("A copy before every import"));
  assert.ok(kept.view.text().includes("Nothing of your words is lost."));
});

test("markup in a text is shown as text", async () => {
  const one: Suggestion = { ...titled("Nothing loud before nine"), sentence: "<i>say</i>",
    dropped: [{ who: "yours", pieces: [[["<u>x</u>", true]]] }],
    replacedBy: [{ kind: "already", title: "<em>by</em>", pieces: ["<s>words</s>"] }],
    rows: [{ type: "diff", label: "Your words", parts: [["same", "<b>bold</b>"], ["ins", "<img src=x>"]] }] };
  const { view, all } = await opened(one);
  assert.ok(view.text().includes("<i>say</i>") && view.text().includes("<u>x</u>"));
  assert.ok(view.text().includes("<em>by</em><s>words</s>"));
  assert.ok(view.text().includes("<b>bold</b><img src=x>"));
  assert.ok(!all().some((node) => node.localName === "img"));
});

test("no suggestion is a box that scrolls by itself, and both buttons stay at its foot (D-716)", async () => {
  const { all } = await review(titled("Nothing that costs money"));
  const item = all().find((node) => node.localName === "article")!;
  assert.doesNotMatch(item.className, /alone/);
  const acts = all().find((node) => node.className.includes("tidy-acts"))!;
  assert.equal(acts.parentNode === item, true);
  const css = readFileSync(new URL("../styles.css", import.meta.url), "utf8");
  const own = css.split("}").filter((rule) => /\.tidy-/.test(rule.split("{")[0]!));
  assert.ok(own.length > 10);
  for (const rule of own) {
    if (/tidy-bar/.test(rule)) continue;   // the progress bar's rounded fill
    assert.doesNotMatch(rule, /overflow(-[xy])?: *(auto|scroll|hidden)|max-height|[^-]height: *calc|touch-action/);
  }
});

test("suggestions that wait stand open without a press, also after a decision; the decisions stay listed", () => {
  const start = held("tidy-waiting");
  const first = openOnes(garden(start.data))[0]!;
  for (const data of [start.data, after(start, { kind: "tidyDecide", project: "garden", suggestion: first.id,
    accept: false }).data]) {
    const page = drawn(data, "garden");
    assert.ok(page.includes("tidy-item") && page.includes("tidy-acts"));
    assert.ok(!page.includes("Check suggestions"));
    assert.ok(page.includes("dec-how") || page.includes("Water in the morning"));
  }
});
