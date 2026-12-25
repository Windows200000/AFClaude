// The Projects pages over the preview's made-up data: the list's order and words, each kind of project's
// page, and what a guest does not get.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { applyMessage, change } from "../preview/projectPreview.ts";
import { PROJECT_STATES, projectSample, type ProjectsState } from "../preview/projectSamples.ts";
import { PhaseStrip } from "./projectParts.ts";
import { Projects } from "./projects.ts";
import { nextFinish, progress, type ProjectsActions } from "./projectTypes.ts";

const nothing = (): void => {};
const ACTIONS: ProjectsActions = {
  send: nothing, followUp: nothing, dismissThread: nothing, retry: nothing, rename: nothing, describe: nothing,
  setPaused: nothing, runNow: nothing, create: () => "new-1",
};
const link = (to: string | null) => ({ href: `#/queue${to === null ? "" : `/${to}`}`, onClick: nothing });
const page = (state: ProjectsState, open: string | null = null): string => render(h(Projects, {
  data: projectSample(state), open, link, page: (name: string) => ({ href: `#/${name}`, onClick: nothing }),
  onCreated: nothing, actions: ACTIONS,
}));
/** What a reader sees: without the explanations. */
const seen = (html: string): string => html.replace(/<span[^>]*role="tooltip"[\s\S]*?<\/span>/g, "")
  .replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");

test("the list shows every project in today's order, with what it is doing", () => {
  const html = page("typical");
  const names = projectSample("typical").projects.map((project) => project.name);
  const text = seen(html);
  const at = names.map((name) => text.indexOf(name));
  assert.ok(at.every((where, index) => where > (at[index - 1] ?? -1)), text);
  for (const words of ["Working", "Waiting for you", "Waiting its turn", "Paused", "Nothing to do"]) {
    assert.ok(text.includes(words), words);
  }
  assert.ok(!html.includes("draggable"), "nothing sets the order");
});

test("finishing counts as done, and the next finish is the nearest estimate", () => {
  const phases = projectSample("typical").projects[0]!.phases;
  assert.deepEqual(progress(phases), { done: 3, total: 7 });
  assert.equal(nextFinish(phases)?.phase.name, "Reminders");
  assert.equal(render(h(PhaseStrip, { phases })).match(/pj-stroke /g)?.length, 7);
});

test("an empty project is said calmly and still takes work", () => {
  const html = page("empty", "blog");
  assert.ok(seen(html).includes("Nothing to do"));
  assert.ok(html.includes("Give it something to do"));
  assert.ok(!html.includes("status-error") && !html.includes("Run now"));
});

test("a background project shows its flow, schedule and last run", () => {
  const scheduled = seen(page("typical", "photos"));
  for (const words of ["Each run", "Every Monday night", "at the latest after 10 days", "Went well", "Next",
    "Run now"]) assert.ok(scheduled.includes(words), words);
  const pressed = seen(page("typical", "links"));
  assert.ok(pressed.includes("Only when you press the button") && pressed.includes("Failed"));
  assert.ok(!pressed.includes("at the latest"));
});

test("AFClaude's own project can't be renamed, another can", () => {
  assert.ok(!page("typical", "self").includes("Rename the name"));
  assert.ok(seen(page("typical", "self")).includes("Built in"));
  assert.ok(page("typical", "garden").includes("Rename the name"));
});

test("a guest may only look", () => {
  const list = page("guest");
  assert.ok(!list.includes("#/queue/new"));
  for (const id of ["garden", "photos", "blog"]) {
    const html = page("guest", id);
    for (const word of ["<textarea", "Run now", "Change colour", "Rename", "sw-track"]) {
      assert.ok(!html.includes(word), `${id}: ${word}`);
    }
  }
  assert.ok(!seen(page("guest", "new")).includes("Create project"));
});

test("the first project is invited, and every state renders", () => {
  assert.ok(page("first").includes("Create your first project"));
  for (const { id } of PROJECT_STATES) assert.ok(page(id).includes("pj-list"), id);
});

test("the preview's messages and changes reach its projects", () => {
  const data = projectSample("typical");
  const sent = applyMessage(data, { kind: "send", project: "blog", text: "Add a map" });
  assert.equal(sent.projects.find((project) => project.id === "blog")?.threads.length, 1);
  const paused = change(data, "garden", (project) => ({ ...project, paused: true }));
  assert.equal(paused.projects[0]?.paused, true);
});
