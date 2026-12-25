// The Priority page over the preview's made-up data: what is on it in each state, and who may change it; and
// that the marked look is the thing's own, always the same.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { paintedClass, paintedLine, Splatter } from "../components/marked.ts";
import { PriorityDemo, prioritySample, type PriorityState } from "../preview/priorityDemo.ts";
import { runsOf } from "./priorityModel.ts";

const link = (to: string | null) => ({ href: `#/queue${to === null ? "" : `/${to}`}`, onClick: () => {} });
const page = (state: PriorityState): string =>
  render(h(PriorityDemo, { state, colors: (projects) => projects, link }));
/** What a reader sees: without the explanations. */
/** What is on screen: without the bubbles, whose marked words are spans inside them. */
function seen(html: string): string {
  let depth = 0;
  let out = "";
  for (const [part] of html.matchAll(/<[^>]*>|[^<]+/g)) {
    if (depth > 0) depth += part.startsWith("<span") ? 1 : part === "</span>" ? -1 : 0;
    else if (part.startsWith("<span") && part.includes('role="tooltip"')) depth = 1;
    else out += part.startsWith("<") ? " " : part;
  }
  return out.replace(/\s+/g, " ");
}
const count = (html: string, part: string): number => html.split(part).length - 1;

test("a normal day: one project split, the repeating ones beside the list, nothing on top", () => {
  const data = prioritySample("normal");
  assert.deepEqual(runsOf(data.order).map((run) => run.project), ["garden", "recipes", "garden", "bikes", "trips"]);
  const text = seen(page("normal"));
  for (const words of ["Priority", "Part 1 of 2", "Part 2 of 2", "Repeating ones run before the list",
    "Photo backup check", "Dead link sweep", "New project"]) assert.ok(text.includes(words), words);
  assert.ok(!text.includes("First, for now"));
});

test("marked ones are on top, repeating first, and calm in their place below", () => {
  const html = page("marked");
  const text = seen(html);
  assert.ok(text.includes("First, for now"));
  const top = text.slice(text.indexOf("First, for now"), text.indexOf("Repeating ones"));
  const order = [...top.matchAll(/Photo backup check|Garden planner|Recipe box/g)].map((found) => found[0]);
  assert.deepEqual(order, ["Photo backup check", "Garden planner", "Recipe box", "Garden planner"]);
  // the paint is on top only; the list's own entries keep their place
  assert.equal(count(html, 'class="mk"'), 4);
  assert.equal(count(html, 'data-marked="true"'), 3);
});

test("a viewer reads only; an empty list says so", () => {
  const viewer = page("viewer");
  for (const part of ["pr-grip", "pr-mark ", "New project"]) assert.ok(!viewer.includes(part), part);
  assert.ok(viewer.includes("pr-open") && seen(viewer).includes("First, for now"));
  assert.ok(seen(page("empty")).includes("Nothing in the list yet."));
});

test("the marked look is the thing's own and always the same; a chip has less of it", () => {
  const look = (seed: string, small = false): string =>
    render(h(Splatter, { on: true, seed, small })).replace(/ id="[^"]*"/g, "");
  assert.equal(look("Garden planner"), look("Garden planner"));
  assert.notEqual(look("Garden planner"), look("Recipe box"));
  assert.equal(count(look("Recipe box", true), "mk-run"), 1);
  assert.ok(!look("Recipe box", true).includes("mk-splat"));
  for (const seed of ["a", "b", "c", "d", "e"]) assert.ok([2, 3].includes(count(look(seed), '"mk-run"')), seed);
  assert.ok(render(h(Splatter, { on: false, seed: "a" })).includes('data-on="false"'));
});

test("an order changed inside a project says so on top; a normal day does not (D-535)", () => {
  assert.ok(!page("normal").includes("pr-wait"));
  assert.ok(!page("marked").includes("pr-wait"));
  const html = page("reordered");
  assert.equal(count(html, 'class="pr-wait-one'), 1);
  const text = seen(html);
  assert.ok(text.includes("Recipe box: order changed"));
  assert.ok(text.includes("rearranges the plan at its next window"));
});

test("the line beside a highlighted project's thing is paint, the same every time; others stay plain (D-550)", () => {
  const project = { name: "Garden planner", highlighted: true };
  assert.equal(render(paintedLine(project)!), render(paintedLine(project)!));
  assert.equal(paintedClass(project), " painted");
  assert.equal(paintedLine({ name: "Recipe box" }), null);
  assert.equal(paintedClass(null), "");
});
