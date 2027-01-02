import { NOT_DECIDED, projectNumber, readTidy, tidyOf } from "./tidy.ts";
import { savedBy, tidyState } from "../views/tidyModel.ts";
import type { TidyItem, TidyResponse } from "../api/types.gen.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { ApiResult, Client } from "../api/client.ts";
import type { DecisionItem, DecisionResponse, DecisionsResponse } from "../api/types.gen.ts";
import { App } from "../app.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { related } from "../views/decisionModel.ts";
import { decisionsData, found, full, listed, NOT_SENT, readAll, SENT, UNBUILT } from "./decisions.ts";
import { SCREENS } from "./index.ts";

const item = (id: string, title: string, more: Partial<DecisionItem> = {}): DecisionItem => ({ id, title,
  project: 1, at: "2027-03-01T10:00:00Z", by: "alex", you: true, topics: ["look"], keywords: ["dates"],
  proposed: false, replaced: null, hits: [], ...more });
const LIST: DecisionsResponse = {
  projects: [{ id: 1, name: "Garden planner", color: "#19838f", highlighted: false, can_write: true }],
  items: [item("D-002", "Dates as words"), item("D-001", "Whole beds", { replaced: "part" })],
  total: 2, next_before: null,
};
const ENTRY: DecisionResponse = {
  id: "D-002", title: "Dates as words", words: "Write the month\nas a word.",
  also: [{ label: "Added later (13.10.)", words: "also on printouts" }], rule: null, reading: null, scope: null,
  by: "you", you: true, project: 1, keywords: ["dates"], topics: ["look"], source: "A chat, 01.03. 11:00",
  status: null, supersedes: null, proposed: false, confirmed: null, before: null, changed: null,
  at: "2027-03-01T10:00:00Z", version: 3, talk: [], undo: null,
  lines: [{ kind: "replaces", out: true, part: "numbers", id: "D-001", title: "Whole beds", text: "Beds are whole.",
    project: 1 }, { kind: "names", out: true, part: null, id: "D-900", title: null, text: null, project: null }],
};
const ok = <T>(value: T): ApiResult<T> => ({ ok: true, value });
const REFUSED = { ok: false, code: "unavailable", message: "no", details: null } as const;

const NO_SUGGESTIONS: TidyResponse = { sections: [], items: [], next_after: null };
const ITEM: TidyItem = { id: 4, project: 1, kind: "shorten", status: "open", heading: "Shorten", what: "D-001",
  lines: ["One line"], reason: "Fewer words.", sentence: "Says <b>it</b> shorter.", dropped: [], replaced_by: [],
  global_note: null, rows: [], full: [], saved: 12, stale_why: null, decided_at: null, by_code: false };
const TIDY: TidyResponse = { next_after: null, items: [ITEM,
  { ...ITEM, id: 5, status: "approved", sentence: "Two became one.", decided_at: "2027-03-01T10:00:00+00:00",
    by_code: true }],
  sections: [{ project: 1, done: 3, total: 4, saved: 90, last: "2027-03-01T10:00:00+00:00" }] };

test("the list has titles only; an opened entry brings its text and what touches it", () => {
  const state = { list: { load: "ok", value: LIST } as const, entries: {} };
  const data = decisionsData(state, "owner", "UTC", "2027-03-02T00:00:00Z");
  assert.deepEqual(data.decisions.map((d) => [d.id, d.project, d.words, d.replaced]),
    [["D-002", "1", "", undefined], ["D-001", "1", "", "part"]]);
  assert.deepEqual([data.projects[0]!.id, data.projects[0]!.canWrite, data.load], ["1", true, undefined]);
  const opened = decisionsData({ ...state, entries: { "D-002": full(ENTRY, listed(LIST.items[0]!)) } }, "owner",
    "UTC", data.now);
  assert.equal(opened.decisions[0]!.words, "Write the month\nas a word.");
  assert.equal(opened.decisions[0]!.by.name, "You");
  assert.deepEqual(related(opened, opened.decisions[0]!).map((line) => [line.how, line.id, line.other?.title ?? null]),
    [["Replaces part of", "D-001", "Whole beds"], ["Also names", "D-900", null]]);
  for (const waiting of ["loading", "failed"] as const) {
    assert.equal(decisionsData({ ...state, entries: { "D-002": waiting } }, "owner", "UTC", data.now)
      .decisions[0]!.load, waiting);
  }
  assert.equal(decisionsData({ list: { load: "failed", code: "unavailable" }, entries: {} }, "viewer", "UTC", data.now)
    .load, "failed");
});

test("every page of the list is read, and a refusal on the way is the answer", async () => {
  const asked: (string | undefined)[] = [];
  const pages = [ok({ ...LIST, items: [LIST.items[0]!], next_before: "D-002" }),
    ok({ ...LIST, items: [LIST.items[1]!] })];
  const all = await readAll((params) => {
    asked.push(params.before);
    return Promise.resolve(pages[asked.length - 1]!);
  });
  assert.ok(all.ok);
  assert.deepEqual([asked, all.value.items.map((d) => d.id)], [[undefined, "D-002"], ["D-002", "D-001"]]);
  let turn = 0;
  const failed = await readAll(() => Promise.resolve(turn++ === 0 ? pages[0]! : REFUSED));
  assert.equal(failed.ok, false);
  assert.equal(found("x", REFUSED).state, "failed");
});

async function signedIn(decisions: () => Promise<ApiResult<DecisionsResponse>>,
  decision: () => Promise<ApiResult<DecisionResponse>>, path = "/decisions", more: Partial<Client["api"]> = {}) {
  const at = browser(path);
  const client = new FakeServer().client();
  const page = mount(h(App, { env: at.env, screens: SCREENS,
    client: { ...client, api: { ...client.api, decisions, decision,
      tidy: () => Promise.resolve(ok(NO_SUGGESTIONS)), ...more } } }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  const button = (label: string) => page.root.querySelectorAll("button")
    .find((b) => b.textContent.startsWith(label))!;
  return { page, button, path: at.path };
}

test("in the app: a project opens at its address, an entry loads when opened, writing says it isn't built", async () => {
  let reads = 0;
  const { page, button, path } = await signedIn(() => Promise.resolve(ok(LIST)), () =>
    Promise.resolve(++reads === 1 ? REFUSED : ok(ENTRY)));
  await page.until(() => page.text().includes("Garden planner"));
  await page.press(page.root.querySelectorAll("button").filter((b) => b.className.startsWith("block-link"))[1]!);
  await page.until(() => path() === "/decisions/1" && page.text().includes("Dates as words"));
  assert.ok(!page.text().includes("Write the month"));
  await page.press(button("Dates as words"));
  await page.until(() => page.text().includes("This decision could not be loaded."));
  await page.press(button("Try again"));
  await page.until(() => page.text().includes("Write the month"));
  await page.press(button("Fix typos"));
  await page.until(() => page.text().includes(UNBUILT));
});

test("in the app: a list that could not be read says so, and can be read again", async () => {
  let reads = 0;
  const { page, button } = await signedIn(() => Promise.resolve(++reads === 1 ? REFUSED : ok(LIST)),
    () => Promise.resolve(ok(ENTRY)), "/decisions/1");
  await page.until(() => page.text().includes("The decisions could not be loaded."));
  assert.ok(!page.text().includes("Nothing decided yet."));
  await page.press(button("Try again"));
  await page.until(() => page.text().includes("Whole beds"));
});

test("the suggestions reach the page as the view takes them, with the server's counts", async () => {
  const section = tidyOf(TIDY)["1"]!;
  assert.deepEqual([section.done, section.total, section.saved, savedBy(section), tidyState(section)],
    [3, 4, 90, 90, "waiting"]);
  assert.deepEqual(section.suggestions.map((s) => [s.id, s.byCode, s.decidedAt !== null, s.replacedBy]),
    [[4, false, false, []], [5, true, true, []]]);
  assert.equal(tidyState({ run: null, suggestions: [], total: 2 }), "done");
  assert.deepEqual([projectNumber(""), projectNumber("7")], [0, 7]);
  let turn = 0;
  const all = await readTidy((params) => {
    assert.equal(params.after, turn === 0 ? undefined : 1);
    return Promise.resolve(ok(turn++ === 0 ? { ...TIDY, items: [ITEM], next_after: 1 } : { ...TIDY, items: [ITEM] }));
  });
  assert.ok(all.ok && all.value.items.length === 2);
  assert.equal((await readTidy(() => Promise.resolve(REFUSED))).ok, false);
});

test("in the app: yes and undo are sent and the page reads again; a refusal is said", async () => {
  const sent: unknown[] = [];
  let reads = 0;
  const { page, button } = await signedIn(() => Promise.resolve(ok(LIST)), () => Promise.resolve(ok(ENTRY)),
    "/decisions/1", {
      tidy: () => {
        reads++;
        return Promise.resolve(ok(TIDY));
      },
      tidy_decide: (body: unknown, params: unknown) => {
        sent.push([body, params]);
        return Promise.resolve(sent.length === 1 ? ok({ id: 4 }) : { ok: false, status: 409, code: "conflict",
          message: "D-001 has changed since this was proposed", serverMessage: true });
      },
    });
  await page.until(() => page.text().includes("3 of 4 decided"));
  assert.ok(page.text().includes("Says <b>it</b> shorter."));
  await page.press(button("Approve"));
  await page.until(() => reads === 2);
  await page.press(button("Approved lately"));
  assert.ok(page.text().includes("Done by AFClaude, without asking"));
  await page.press(button("Undo"));
  await page.until(() => reads === 3);
  assert.deepEqual(sent, [[{ press: "approve" }, { project: 1, n: 4 }], [{ press: "undo" }, { project: 1, n: 5 }]]);
  await page.until(() => page.text().includes(NOT_DECIDED) || page.text().includes("has changed since"));
});

test("in the app: suggestions that could not be read fail the page", async () => {
  const { page } = await signedIn(() => Promise.resolve(ok(LIST)), () => Promise.resolve(ok(ENTRY)), "/decisions/1",
    { tidy: () => Promise.resolve(REFUSED) });
  await page.until(() => page.text().includes("The decisions could not be loaded."));
});

const BUBBLE = { mine: true, text: "Say the year too.", at: "2027-03-01T11:00:00Z", failed: false, noted: false,
  sorting: false, suggestions: [], held_until: null, by: null, pictures: [] };

/** Writes into the page's one box and sends it. */
async function say(page: ReturnType<typeof mount>, text: string): Promise<void> {
  const box = page.root.all().find((node) => node.localName === "textarea")!;
  box.value = text;
  box.dispatch("input");
  await new Promise((later) => setTimeout(later, 20));
  page.root.all().find((node) => node.localName === "form" && node.all().includes(box))!.dispatch("submit");
  await new Promise((later) => setTimeout(later, 20));
}

test("in the app: a change is said under the entry, shows there, and can be taken back", async () => {
  const sent: unknown[] = [];
  let entry: DecisionResponse = ENTRY;
  const { page, button } = await signedIn(() => Promise.resolve(ok(LIST)), () => Promise.resolve(ok(entry)),
    "/decisions/1", {
      decision_talk: (body, params) => {
        sent.push([params.id, body]);
        entry = { ...ENTRY, version: 4, words: "Write month and year.", talk: [BUBBLE], undo: "Write the month" };
        return Promise.resolve(ok({ id: 7 }));
      },
      decision_undo: (body, params) => {
        sent.push([params.id, body]);
        return Promise.resolve({ ok: false, code: "conflict", message: "It was changed again since.",
          details: null });
      },
    });
  await page.until(() => page.text().includes("Dates as words"));
  await page.press(button("Dates as words"));
  await page.until(() => page.text().includes("Write the month"));
  await say(page, "Say the year too.");
  await page.until(() => page.text().includes("Say the year too.") && page.text().includes("Undo"));
  await page.press(button("Undo"));
  await page.until(() => page.text().includes("It was changed again since."));
  assert.deepEqual(sent, [["D-002", { text: "Say the year too." }], ["D-002", { version: 4 }]]);
});

test("in the app: what couldn't be sent is not lost, and a new decision says it was sent", async () => {
  let turn = 0;
  const { page, button } = await signedIn(() => Promise.resolve(ok(LIST)), () => Promise.resolve(ok(ENTRY)),
    "/decisions/1", { decision_new: () => Promise.resolve(turn++ === 0 ? REFUSED : ok({ id: 8 })) });
  await page.until(() => page.text().includes("Dates as words"));
  await page.press(button("New"));
  await say(page, "Beds face south.");
  await page.until(() => page.text().includes(`${NOT_SENT} What you wrote: “Beds face south.”`));
  await page.press(button("New"));
  await say(page, "Beds face south.");
  await page.until(() => page.text().includes(SENT));
});
