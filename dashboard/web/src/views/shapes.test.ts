import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { Block, BlockButton, Blocks, Chip, PageHead, SettingsBack, StepMarks } from "./shapes.ts";
import { steps } from "./projectParts.ts";

const project = { id: "garden", color: "#007783" };
const link = { href: "/queue/garden", onClick: () => {} };

test("a block is its project's, its whole area the link, its paint on only while full", () => {
  const html = render(h(Block, { project, name: "Garden planner", tip: "The garden.", link, num: "2/7" }));
  assert.ok(html.includes("themed") && html.includes('data-project="garden"'));
  assert.ok(html.includes('class="block-link block-link--bare"') && html.includes('aria-label="Garden planner"'));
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

test("a step being worked on is painted as far as its subtasks are done, and says so (D-638)", () => {
  const bar = (parts?: { done: number; total: number }) =>
    render(h(StepMarks, { steps: [parts === undefined ? { state: "doing" } : { state: "doing", parts }] }));
  for (const [done, width] of [[1, "20%"], [4, "80%"], [5, "100%"]] as const) {
    const html = bar({ done, total: 5 });
    assert.ok(html.includes(`class="step-paint" style="--share:${width}"`), html);
    assert.ok(html.includes(`being worked on (${done} of 5 done)`));
  }
  const none = bar({ done: 0, total: 5 });
  assert.ok(none.includes("step-paint--blot") && none.includes("(0 of 5 done)"));
  for (const html of [bar(), bar({ done: 0, total: 0 })]) {
    assert.ok(html.includes("step-paint--blot") && !html.includes(" of 0 ") && !html.includes("(0"), html);
  }
  // only the step in hand carries paint
  assert.ok(!render(h(StepMarks, { steps: [{ state: "done", parts: { done: 1, total: 2 } }, { state: "open" }] }))
    .includes("step-paint"));
});

test("a plan's marks carry each step's x of y, finishing counted", () => {
  const part = (state: "done" | "finishing" | "doing") => ({ id: state, title: state, state });
  const [mark] = steps([{ id: "a", name: "A", state: "doing", etaMs: null,
    subtasks: [part("done"), part("finishing"), part("doing")] }], false);
  assert.deepEqual(mark!.parts, { done: 2, total: 3 });
});

test("a project's cover has no paint of its own, so that one colour moves (D-674); a settings block's keeps it", () => {
  const onOpen = () => {};
  const cover = (props: object): string => /class="block-link[^"]*"/.exec(render(h(Block,
    { name: "A", tip: "A.", onOpen, project, ...props })))![0];
  const bare = 'class="block-link block-link--bare"';
  for (const look of ["full", "unchosen", "drained"]) assert.equal(cover({ look, marked: true, open: false }), bare);
  assert.equal(cover({ project: null, bare: true, open: true }), bare);
  assert.equal(cover({ project: null, open: true }), 'class="block-link"');
  assert.ok(readFileSync(new URL("../styles.css", import.meta.url), "utf8")
    .includes(".block-link--bare[aria-expanded]::before {\n  content: none;\n}"));
});

test("no tooltip wrapper takes a block's class: it would take the block's white words with it", () => {
  const source = readFileSync(new URL("./messages.ts", import.meta.url), "utf8");
  assert.ok(!/className: "block"/.test(source) && source.includes('className: "wide-wrap"'));
});
