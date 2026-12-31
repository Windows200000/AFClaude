// Suggested answers (D-440).
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { sample, SCENARIOS } from "../preview/samples.ts";
import { mount } from "../testing/mount.ts";
import { Bubbles, suggestionsOf } from "./messages.ts";
import type { Message } from "./types.ts";

const CLOCK = { now: "2027-03-17T15:40:00+01:00", timeZone: "Europe/Berlin" };
const reply = (suggestions?: readonly string[]): Message =>
  ({ from: "assistant", text: "Shall I?", at: CLOCK.now, ...(suggestions === undefined ? {} : { suggestions }) });
const mine = (text: string): Message => ({ from: "you", text, at: CLOCK.now });

/** The verbs a suggested answer of the samples may begin with. */
const VERBS = /^(Build|Delete|Keep|Send|Show|Use|Add|Remove|Start|Stop|Move|Merge|Replace|Publish|Wait)\b/;

test("every suggested answer of the samples says with a verb what it approves", () => {
  const offered = SCENARIOS.flatMap(({ id }) => sample(id).projects.flatMap((project) =>
    project.threads.flatMap((thread) => thread.messages.flatMap((message) => message.suggestions ?? []))));
  assert.ok(offered.length >= 2);
  for (const text of offered) {
    assert.match(text, VERBS, text);
    assert.ok(text.split(" ").length >= 2, text);
  }
});

test("offered are those of the reply that is still open", () => {
  assert.deepEqual(suggestionsOf([mine("a?"), reply(["Send it"]), reply(["Keep it", "Send it"])]),
    ["Send it", "Keep it"]);
  assert.deepEqual(suggestionsOf([mine("a?"), reply(["Send it"]), mine("Send it")]), []);
  assert.deepEqual(suggestionsOf([]), []);
});

test("pressing one sends exactly its words; they are gone once answered", async () => {
  const sent: string[] = [];
  const onSuggest = (text: string): void => { sent.push(text); };
  const messages = [mine("a?"), reply(["Delete the old copies", "Keep both for a week"])];
  const page = mount(h(Bubbles, { messages, clock: CLOCK, onSuggest }));
  await page.press(page.button("Delete the old copies"));
  assert.deepEqual(sent, ["Delete the old copies"]);
  await page.redraw(h(Bubbles, { messages: [...messages, mine("Delete the old copies")], clock: CLOCK, onSuggest }));
  assert.equal(page.root.querySelectorAll("button").filter((button) => button.textContent.startsWith("Keep")).length, 0);
});

test("chosen by keys, the focus goes to the conversation, never to its box (D-673)", async () => {
  const page = mount(h(Bubbles, { messages: [reply(["Send it"])], clock: CLOCK, onSuggest: () => {} }));
  const button = page.button("Send it");
  const attributes: string[] = [];
  const card = { setAttribute: (name: string) => { attributes.push(name); },
    focus: () => { page.document.activeElement = button; },
    querySelector: () => assert.fail("the box is not looked for") };
  Object.assign(button, { closest: () => card });
  button.dispatch("click", { detail: 0 });
  assert.deepEqual(attributes, ["tabindex"]);
  assert.equal(page.document.activeElement, button);
});

test("a reader who can't write is offered none, and so is a list without a way to send", () => {
  const messages = [reply(["Send it"])];
  for (const props of [{ canWrite: false, onSuggest: () => {} }, {}]) {
    const page = mount(h(Bubbles, { messages, clock: CLOCK, ...props }));
    assert.doesNotMatch(page.text(), /Send it/);
  }
});

test("a reply's address is a link that opens in a new tab", () => {
  const page = mount(h(Bubbles, { clock: CLOCK,
    messages: [{ from: "assistant", text: "See https://example.org/plan.", at: CLOCK.now }] }));
  const link = page.root.querySelectorAll("a")[0]!;
  assert.equal(link.getAttribute("href"), "https://example.org/plan");
  assert.equal(link.getAttribute("target"), "_blank");
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  assert.match(page.text(), /^See https:\/\/example\.org\/plan/);
  assert.equal(link.textContent, "https://example.org/plan");
});
