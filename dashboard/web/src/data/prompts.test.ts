import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { PromptOut, PromptsResponse } from "../api/types.gen.ts";
import { PromptsPage } from "../views/prompts.ts";
import { promptsData, readPrompts, screen, type Read } from "./prompts.ts";

const text = (over: Partial<PromptOut> = {}): PromptOut => ({ key: "manager", moment: "rules", name: "Rules of a task-manager",
  what: "How to work.", system: [], project: ["progress_location"], used_by: ["A task-manager going on"],
  text: "Write in {progress_location}.", override: null, replaced: false, ...over });
const first = (over: Partial<PromptsResponse> = {}): PromptsResponse => ({ read_only: false, prompts: [text()],
  variables: [{ name: "progress_location", prompt: null, what: "Where the notes are", sample: "the notes", example: "NOTES.md" },
    { name: "progress_location", prompt: "manager", what: "Where they go", sample: "x", example: null }],
  projects: [], next_before: null, ...over });
const READ: Read = { first: first(), projects: [
  { id: 2, rank: 1, name: "Shed", color: "#19838f", highlighted: false, values: [] },
  { id: 3, rank: 0, name: "Garden", color: "#19838f", highlighted: false,
    values: [{ name: "progress_location", value: "LOG.md" }] }] };
const page = (read: Read): string => render(h(PromptsPage, { data: promptsData(read, null), actions: {} as never,
  open: "manager" }));

test("the page is connected", () => assert.ok(screen !== null));

test("the server's answer becomes the view's data: projects by rank, values and a text's own meaning", () => {
  const data = promptsData(READ, null);
  assert.ok(data.load === "ok");
  assert.deepEqual(data.projects.map((one) => [one.name, one.values]),
    [["Garden", { progress_location: "LOG.md" }], ["Shed", {}]]);
  assert.equal(data.variables.progress_location?.in?.manager?.what, "Where they go");
  assert.equal(data.variables.progress_location?.example, "NOTES.md");
});

test("an owner may edit; a manager sees no way to, and hears that the owner's words are in use", () => {
  assert.ok(page(READ).includes(">Edit<"));
  const html = page({ first: first({ read_only: true, prompts: [text({ replaced: true })] }), projects: READ.projects });
  assert.ok(html.includes("The owner has changed this text"));
  assert.ok(!html.includes(">Edit<") && !html.includes("What you changed"));
});

test("an owner's change that no longer fits says that nothing is sent", () => {
  const override = { body: "gone", default_changed: true, fits: false, updated_at: "2027-01-01T03:00:00+00:00" };
  const html = page({ first: first({ prompts: [text({ override })] }), projects: [] });
  assert.ok(html.includes("cannot send it") && !html.includes("Claude still gets your text"));
});

test("every page of projects is read, and a refusal is the answer", async () => {
  const pages = [first({ projects: [READ.projects[1]!], next_before: 3 }),
    first({ prompts: [], variables: [], projects: [READ.projects[0]!] })];
  const asked: unknown[] = [];
  const api = { prompts: async (_body: null, params: { before: number | null }) => {
    asked.push(params.before);
    return { ok: true, value: pages[asked.length - 1]! };
  } };
  const read = await readPrompts(api as never);
  assert.ok(read.ok);
  assert.deepEqual([read.value.projects.map((one) => one.id), read.value.first.prompts.length, asked],
    [[3, 2], 1, [null, 3]]);
  const refused = { ok: false, code: "unavailable" };
  assert.equal(await readPrompts({ prompts: async () => refused } as never), refused);
});
