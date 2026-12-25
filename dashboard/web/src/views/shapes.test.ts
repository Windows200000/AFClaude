import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { Block, BlockButton, Blocks, Chip, PageHead, SettingsBack, StepMarks } from "./shapes.ts";

const project = { id: "garden", color: "#007783" };
const link = { href: "/queue/garden", onClick: () => {} };

test("a block is its project's, its whole area the link, its paint on only while full", () => {
  const html = render(h(Block, { project, name: "Garden planner", tip: "The garden.", link, num: "2/7" }));
  assert.ok(html.includes("themed") && html.includes('data-project="garden"'));
  assert.ok(html.includes('class="block-link"') && html.includes('aria-label="Garden planner"'));
  assert.ok(html.includes('data-on="true"'));
  const drained = render(h(Block, { project, name: "Trip", tip: "Paused.", look: "drained" }));
  assert.ok(drained.includes("block--drained") && drained.includes('data-on="false"'));
  assert.ok(!drained.includes("block-link") && !drained.includes('aria-hidden="true">Trip'));
});

test("a tone takes the status colour, not the project's", () => {
  const html = render(h(Block, { project, name: "A stop", tip: "Waits.", tone: "wait" }));
  assert.ok(html.includes("block--wait") && !html.includes("themed"));
});

test("only what can be highlighted carries the leak, and only a highlighted one shows it", () => {
  const plain = render(h(Block, { project, name: "A", tip: "A." }));
  assert.ok(!plain.includes("marked-host"));
  for (const marked of [true, false]) {
    const html = render(h(Block, { project, name: "A", tip: "A.", marked }));
    assert.ok(html.includes("marked-host") && html.includes(`class="mk" data-on="${marked}"`));
    assert.equal(html.includes("block--marked"), marked);
  }
});

test("step marks say done, begun and open, and how many are done", () => {
  const html = render(h(StepMarks, { steps: [{ state: "done" }, { state: "doing" }, { state: "open" }, { state: "blocked" }, { state: "finishing" }] }));
  assert.ok(html.includes("2 of 5 steps done"));
  for (const state of ["done", "doing", "open", "blocked", "finishing"]) assert.ok(html.includes(`step-bar--${state}`));
});

test("a chip, a block's button and a group that chooses", () => {
  assert.ok(render(h(Chip, { tone: "error", children: "Failed" })).includes("chip--error"));
  const button = render(h(BlockButton, { label: "Run", tip: "Starts it.", onPress: () => {}, on: false }));
  assert.ok(button.includes('aria-pressed="false"') && button.includes("block-button flow"));
  assert.ok(render(h(Blocks, { kind: "column", choice: true }, "x")).includes("data-one"));
});

test("a heading has its button beside it, and the way back only under Settings", () => {
  const head = h(PageHead, { title: "Projects", tip: "All.", action: { label: "New", tip: "A new one.", link } });
  assert.ok(render(head).includes(">New<") && !render(head).includes("Settings"));
  const under = render(h(SettingsBack.Provider, { value: link, children: h(PageHead, { title: "People", tip: "Who." }) }));
  assert.ok(under.includes("‹ Settings") && under.includes("page-head--bare"));
});
