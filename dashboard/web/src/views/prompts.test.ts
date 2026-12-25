import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { PROMPT_STATES, PROMPTS, promptProjects, promptsSample, type PromptState }
  from "../preview/promptsDemo.ts";
import { VARIABLES } from "./promptVariables.ts";
import { PromptsPage, type PromptsActions } from "./prompts.ts";
import { check, filled, grouped, lineDiff, parts, sent, type Prompt } from "./promptsModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = promptProjects([{ id: "a", name: "Alpha", color: "#112233" },
  { id: "b", name: "Beta", color: "#445566" }]);
const actions: PromptsActions = { save: async () => true, reset: async () => true, undo() {}, dismiss() {}, reload() {} };
const prompt = (key: string): Prompt => PROMPTS.find((item) => item.key === key)!;
const drawn = (state: PromptState, open?: string): string => render(h(PromptsPage, {
  data: promptsSample(state, NOW, projects), actions, ...(open === undefined ? {} : { open }) }));

test("texts are grouped by when they are used, and searched over names and texts", () => {
  assert.deepEqual(grouped(PROMPTS, "").map((group) => group.id),
    ["start", "go_on", "end", "messages", "reviews", "rules"]);
  assert.deepEqual(grouped(PROMPTS, "WEEKLY").flatMap((group) => group.prompts.map((item) => item.key)),
    ["usage_review"]);
  assert.deepEqual(grouped(PROMPTS, "delete anything").flatMap((group) => group.prompts.map((item) => item.key)),
    ["manager"]);
  assert.deepEqual(grouped(PROMPTS, "nothing-has-this"), []);
});

test("placeholders are read as str.format does", () => {
  assert.deepEqual(parts("a {x} {{y}}"), [{ text: "a " }, { name: "x" }, { text: " {y}" }]);
  assert.equal(parts("a { b"), null);
  assert.equal(parts("a } b"), null);
});

test("an edit must have exactly its prompt's placeholders", () => {
  const one = prompt("continue");
  assert.ok(check(one, "{progress} and {reason} and {reason}").fits);
  assert.deepEqual(check(one, "{reason} {nope}"),
    { unbalanced: false, missing: ["progress"], unknown: ["nope"], fits: false });
  assert.ok(check(one, "{reason").unbalanced);
});

test("every invented text fits its own placeholders, and each is explained", () => {
  for (const item of PROMPTS) {
    assert.ok(check(item, item.text).fits, item.key);
    for (const name of [...item.system, ...item.project]) assert.ok(name in VARIABLES, name);
  }
});

test("the differences are line by line", () => {
  assert.deepEqual(lineDiff("a\nb\nc", "a\nc\nd").map((line) => `${line.kind} ${line.text}`),
    ["same a", "removed b", "same c", "added d"]);
  assert.deepEqual(lineDiff("a", "a\n").map((line) => line.kind), ["same"]);
});

test("as Claude gets it: the project's values, else the usual ones; an empty line is left out", () => {
  const whole = (at: number): string => filled(prompt("manager"), VARIABLES, projects[at]!)
    .map((part) => "name" in part ? part.value : part.text).join("");
  assert.ok(whole(0).includes("The goals are in GOALS.md.") && whole(0).includes("Keep the pages fast"));
  assert.ok(whole(1).includes("Keep the wiki page “Log” up to date.\nAsk before"));
});

test("the list marks only what differs; an opened text shows what was changed and the newer default", () => {
  assert.ok(!drawn("normal").includes("pr-count"));
  assert.equal([...drawn("changed").matchAll(/class="pr-count"/g)].length, 2);
  const carry = drawn("changed", "continue");
  assert.ok(carry.includes("pr-line--added") && carry.includes("Back to default") && !carry.includes("pr-newer"));
  const save = drawn("changed", "session_end_save");
  assert.ok(save.includes("pr-newer") && save.includes("Keep my text") && save.includes("Take the new default"));
  const plain = drawn("normal", "continue");
  assert.ok(!plain.includes("pr-diff") && !plain.includes("Back to default"));
  assert.ok(sent(prompt("continue")) === prompt("continue").text);
  for (const { id } of PROMPT_STATES) assert.ok(drawn(id).length > 50, id);
  assert.ok(drawn("failed").includes("Try again"));
});

test("a fold's arrow is not drawn on the summary's ::before, which is its press paint and clipped away", () => {
  const css = readFileSync(new URL("../styles.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /\.[\w-]+[^{},]*summary::before/);
});

test("the filled text wears the project's colour: themed() gives --p, there is no --project", () => {
  const css = readFileSync(new URL("../styles.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /var\(--project\)/);
});
