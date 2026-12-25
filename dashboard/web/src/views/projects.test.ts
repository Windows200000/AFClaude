// The Projects pages over the preview's made-up data: the list's order and sections, each kind of project's
// page, and what a guest does not get.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { applyMessage, change } from "../preview/projectPreview.ts";
import { PROJECT_STATES, projectSample, type ProjectsState } from "../preview/projectSamples.ts";
import { steps, workingLine } from "./projectParts.ts";
import { Projects } from "./projects.ts";
import { progress, type ProjectsActions } from "./projectTypes.ts";

const nothing = (): void => {};
const ACTIONS: ProjectsActions = {
  send: nothing, followUp: nothing, dismissThread: nothing, retry: nothing, rename: nothing, describe: nothing,
  setPaused: nothing, runNow: nothing, setSchedule: nothing, setSteps: nothing, setPlace: nothing, decideSuggestion: nothing, create: () => "new-1",
};
const link = (to: string | null) => ({ href: `#/queue${to === null ? "" : `/${to}`}`, onClick: nothing });
const page = (state: ProjectsState, open: string | null = null): string => render(h(Projects, {
  data: projectSample(state), open, link, page: (name: string) => ({ href: `#/${name}`, onClick: nothing }),
  onCreated: nothing, actions: ACTIONS,
}));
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

test("highlighted projects come first, repeating ones in their own section below", () => {
  const text = seen(page("typical"));
  const order = ["Garden planner", "Recipe box", "Bike log", "Trip planner", "Old blog", "Repeating",
    "Photo backup check", "Dead link sweep", "Self-improvement"];
  const at = order.map((name) => text.indexOf(name));
  assert.ok(at.every((where, index) => where > (at[index - 1] ?? -1)), text);
  for (const words of ["New", "1 for you", "Paused", "Nothing to do", "Failed", "Working on "]) {
    assert.ok(text.includes(words), words);
  }
});

test("each step keeps its own state, finishing counts as done", () => {
  const garden = projectSample("typical").projects[0]!;
  assert.deepEqual(progress(garden.phases), { done: 3, total: 7 });
  assert.deepEqual(steps(garden.phases, false).map((step) => step.state),
    garden.phases.map((phase) => phase.state === "pending" ? "open" : phase.state));
  assert.match(seen(page("typical")), /3\/7 Reminders tomorrow/);
  assert.match(workingLine(garden), /^Working on /);
});

test("an empty project is calm and takes work, its decisions kept", () => {
  const html = page("empty", "blog");
  assert.ok(html.includes("Say what it should do first"));
  assert.ok(seen(html).includes("Decisions"));
  assert.ok(!html.includes("pp-trouble") && !seen(html).includes("Run"));
});

test("a repeating project shows its steps, the next time and the last result", () => {
  const scheduled = seen(page("typical", "photos"));
  for (const words of ["List the new photos", "Every Monday night", "212 new photos", "Run", "Decisions"]) {
    assert.ok(scheduled.includes(words), words);
  }
  const failed = seen(page("typical", "links"));
  assert.ok(failed.includes("On press") && failed.includes("The last run failed"));
});

test("a project's tiles say what is in them", () => {
  const text = seen(page("typical", "recipes"));
  for (const words of ["Lately", "Goals", "Reports", "Suggested by Claude", "Decisions", "Name, purpose, colour, people"]) {
    assert.ok(text.includes(words), words);
  }
});

test("a guest may only look", () => {
  const list = page("guest");
  assert.ok(!list.includes("#/queue/new") && !seen(list).includes("Run"));
  for (const id of ["garden", "photos", "blog"]) {
    const html = page("guest", id);
    for (const word of [/<textarea/, /block-button(?!s)/, /Rename/, /Change colour/]) assert.doesNotMatch(html, word, id);
  }
  assert.ok(!seen(page("guest", "new")).includes("Create project"));
});

test("the first project is invited, and every state renders", () => {
  assert.ok(seen(page("first")).includes("Your first project"));
  for (const { id } of PROJECT_STATES) assert.ok(page(id).includes('class="pl"'), id);
});

test("the preview's messages and changes reach its projects", () => {
  const data = projectSample("typical");
  const sent = applyMessage(data, { kind: "send", project: "blog", text: "Add a map" });
  assert.equal(sent.projects.find((project) => project.id === "blog")?.threads.length, 1);
  const paused = change(data, "garden", (project) => ({ ...project, paused: true }));
  assert.equal(paused.projects[0]?.paused, true);
});
