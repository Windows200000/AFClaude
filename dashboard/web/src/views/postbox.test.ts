// The postbox (D-634) and the notices that come back (D-635, D-636, D-637).
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { applyAction } from "../preview/previewActions.ts";
import { sample } from "../preview/samples.ts";
import { mount } from "../testing/mount.ts";
import { settle, type FakeElement } from "../testing/dom.ts";
import { LONG_PRESS_MS } from "../components/tipControl.ts";
import { entryPath, gesture, goes, Postbox, type PostboxProps } from "./postbox.ts";
import { Notices } from "./inbox.ts";
import { firstUnanswered } from "./messages.ts";
import { noticeShows, type HomeData, type Notice, type PostEntry } from "./types.ts";

const DATA = sample("typical");

function props(entries: readonly PostEntry[], dismissed: string[] = []): PostboxProps {
  return { entries, projects: DATA.projects, clock: { now: DATA.now, timeZone: DATA.timeZone },
    link: (path) => ({ href: path, onClick: () => {} }), onDismiss: (id) => { dismissed.push(id); } };
}

test("sideways is a swipe; up and down, a hold and a short move are not", () => {
  assert.equal(gesture(4, 3, 20, "touch"), "wait");
  assert.equal(gesture(30, 5, 60, "touch"), "swipe");
  assert.equal(gesture(-30, 5, 60, "mouse"), "swipe");
  assert.equal(gesture(5, 30, 60, "touch"), "other", "the list scrolls");
  assert.equal(gesture(20, 18, 60, "touch"), "other", "slanted is not meant sideways");
  assert.equal(gesture(30, 0, LONG_PRESS_MS, "touch"), "other", "held first: selecting or a hint");
  assert.equal(gesture(30, 0, LONG_PRESS_MS, "mouse"), "swipe");
});

test("an entry goes when swiped far or fast, and springs back otherwise", () => {
  assert.equal(goes(160, 390, 600), true);
  assert.equal(goes(-60, 390, 80), true);
  assert.equal(goes(60, 390, 600), false);
  assert.equal(goes(20, 390, 10), false);
});

const badge = (page: ReturnType<typeof mount>): string | undefined =>
  page.root.querySelectorAll("span").find((span) => span.className === "badge")?.textContent;

test("the badge counts the entries, and the list opens where it stands and closes", async () => {
  const page = mount(h(Postbox, { postbox: props(DATA.post!) }));
  assert.equal(badge(page), String(DATA.post!.length));
  assert.ok(!page.text().includes("answered a question"));
  const button = page.block(`Postbox: ${DATA.post!.length} new from others`);
  await page.press(button);
  assert.equal(button.getAttribute("aria-expanded"), "true");
  for (const entry of DATA.post!) assert.ok(page.text().includes(entry.title), entry.title);
  await page.press(button);
  assert.equal(button.getAttribute("aria-expanded"), "false");
});

test("nothing new is said in words, without a badge", async () => {
  const page = mount(h(Postbox, { postbox: props([]) }));
  assert.equal(badge(page), undefined);
  await page.press(page.block("Postbox: 0 new from others"));
  assert.ok(page.text().includes("Nothing new from others."));
});

test("Delete on an entry puts that one away, and the next takes the focus", async () => {
  const dismissed: string[] = [];
  const entries = DATA.post!.slice(0, 3);
  const page = mount(h(Postbox, { postbox: props(entries, dismissed) }));
  await page.press(page.block("Postbox: 3 new from others"));
  const items = (): FakeElement[] => page.root.querySelectorAll("li");
  items()[1]!.dispatch("keydown", { key: "Delete" });
  assert.deepEqual(dismissed, [entries[1]!.id]);
  await page.redraw(h(Postbox, { postbox: props(entries.filter((entry) => entry !== entries[1]), dismissed) }));
  await settle();
  const focused = page.document.activeElement;
  assert.equal(focused?.localName === "a" && focused.textContent.includes(entries[2]!.title), true);
});

test("the Dismiss button, for those who can't swipe, names its entry", async () => {
  const dismissed: string[] = [];
  const page = mount(h(Postbox, { postbox: props(DATA.post!, dismissed) }));
  await page.press(page.block(`Postbox: ${DATA.post!.length} new from others`));
  await page.press(page.block(`Dismiss: ${DATA.post![0]!.title}`));
  assert.deepEqual(dismissed, [DATA.post![0]!.id]);
});

test("an entry leads to the decision's project or to Home for an answer", () => {
  const [answered, changed] = [DATA.post!.find((entry) => entry.what === "answered")!,
    DATA.post!.find((entry) => entry.what === "changed")!];
  assert.equal(entryPath(answered), "/");
  assert.equal(entryPath(changed), "/decisions/recipes");
});

test("only what the reader has access to is in the samples, and nothing at a first sign-in", () => {
  for (const scenario of ["editor", "one", "guest"] as const) {
    const data = sample(scenario);
    const known = new Set(data.projects.map((project) => project.id));
    for (const entry of data.post!) assert.ok(entry.project !== null && known.has(entry.project), entry.id);
  }
  assert.equal(sample("one").projects.length, 1);
  assert.deepEqual([sample("first").post, sample("first").notices], [[], []]);
});

const notice = (data: HomeData, id: string): Notice => data.notices.find((item) => item.id === id)!;

test("a dismissed notice is gone for this reader until somebody else replies anew", () => {
  assert.equal(noticeShows(notice(DATA, "n-frost")), true, "came back: put away before the reply");
  const away = applyAction(DATA, { kind: "dismissNotice", id: "n-frost" });
  assert.equal(noticeShows(notice(away, "n-frost")), false);
  assert.equal(away.past.filter((item) => item.id === "n-frost").length, 1);
  const later = new Date(Date.parse(DATA.now) + 60_000).toISOString();
  for (const from of ["assistant", "other", "you"] as const) {
    const replied: Notice = { ...notice(away, "n-frost"),
      replies: [...notice(away, "n-frost").replies, { from, by: "Sam", text: "One more thing.", at: later }] };
    assert.equal(noticeShows(replied), from !== "you", from);
  }
});

test("the page leaves out what was put away and names who replied", () => {
  const actions = new Proxy({}, { get: () => () => {} }) as never;
  const html = render(h(Notices, { data: DATA, actions }));
  assert.ok(html.includes("Frost warnings are ready to try") && html.includes('class="bubble-by">Kim<'));
  const away = applyAction(DATA, { kind: "dismissNotice", id: "n-frost" });
  assert.ok(!render(h(Notices, { data: away, actions })).includes("Frost warnings are ready to try"));
});

test("only AFClaude's reply answers the reader's message", () => {
  const at = DATA.now;
  assert.equal(firstUnanswered([{ from: "you", text: "a", at }, { from: "other", by: "Sam", text: "b", at }]), 0);
});
