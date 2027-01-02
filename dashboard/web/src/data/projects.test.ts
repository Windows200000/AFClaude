import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { ProjectsResponse, ThreadOut } from "../api/types.gen.ts";
import { DEFAULT_PALETTE } from "../palette.ts";
import { Projects } from "../views/projects.ts";
import { colors, coloursProjects, filesLines, openedIn, ownChange, projectInfo, projectsData, readAll, screen,
  thread, projectActions, type Detail } from "./projects.ts";

const LIST: ProjectsResponse = { can_create: true, unread: ["eta"], projects: [{
  id: 3, name: "Garden planner", color: "#19838f", default_color: "#19838f", highlighted: false, can_write: false, can_manage: false,
  built_in: false, version: "0000000000000000", about: "Plan the beds.", activity: "you", paused: false, for_you: 2, decisions: 4,
  phases: [{ id: "p3-1", name: "Dashboard 1", state: "doing", eta_ms: null,
    subtasks: [{ id: "7", title: "Sow", state: "done" }, { id: "8", title: "Water", state: "pending" }] }],
}] };
const TALK: ThreadOut = { id: 5, needs_you: true, quiet: false, seen: 1, messages: [
  { mine: true, text: "Which bed first?", at: "2027-01-01T10:00:00.000Z", failed: false, noted: false,
    sorting: false, suggestions: [], held_until: null, by: null, pictures: [] },
  { mine: false, text: "The north one.", at: "2027-01-01T10:01:00.000Z", failed: false, noted: false,
    sorting: false, suggestions: ["Yes, sow the north bed"], held_until: null, by: null, pictures: [] }] };
const DETAIL: Detail = { unread: [], threads: [TALK], lately: [{ id: 2, at: "2027-01-01T09:00:00.000Z", text: "Dug the bed" }],
  project: { goals: [{ id: "0", text: "Sow", state: "open" }], suggestions: [{ id: "1", text: "Add a bin" }],
    reports: [{ id: "d9", title: "Progress", at: "2027-01-01T08:00:00.000Z" }], files_unread: "", files_more: 0, clearing: null } };

test("both pages are connected", () => assert.ok(screen !== null && colors !== null));

test("the list is read into the view; only the opened project has its page's parts", () => {
  const data = projectsData(LIST, { id: 3, detail: DETAIL }, "viewer", "UTC", "2027-01-01T12:00:00.000Z");
  const project = data.projects[0]!;
  assert.deepEqual([project.id, project.forYou, project.threads[0]?.id, project.reports[0]?.blocks, data.places.offered],
    ["3", 2, "5", [], "server"]);
  assert.deepEqual(filesLines(DETAIL.project), []);
  assert.equal(filesLines({ ...DETAIL.project, files_unread: "folder", files_more: 3 }).length, 2);
  assert.equal(projectInfo(LIST.projects[0]!, DETAIL, (id) => id).reports[0]?.body?.(), "d9");
  assert.deepEqual(projectInfo(LIST.projects[0]!).threads, []);
  assert.deepEqual(coloursProjects(LIST)[0]?.color, "#19838f");
});

test("a message keeps only the marks it has", () => {
  assert.deepEqual(thread(TALK).messages[0], { from: "you", text: "Which bed first?", at: "2027-01-01T10:00:00.000Z" });
  assert.deepEqual(thread(TALK).messages[1]?.suggestions, ["Yes, sow the north bed"]);
});

const page = (open: string, data: ReturnType<typeof projectsData>) => render(h(Projects, { data, open,
  link: () => ({ href: "#", onClick: () => undefined }), page: () => ({ href: "#", onClick: () => undefined }),
  onCreated: () => undefined, actions: {} as never }));

test("another's message is named, with what came with it", () => {
  const sent = { ...TALK.messages[0]!, by: "The owner", held_until: "2027-01-01T11:00:00Z",
    pictures: [{ id: 4, label: "A", width: 2, height: 3, removed: "" }] };
  const got = thread({ ...TALK, messages: [sent] }).messages[0]!;
  assert.deepEqual([got.from, got.by, got.heldUntil, got.pictures?.[0]?.src, got.pictures?.[0]?.alt],
    ["other", "The owner", "2027-01-01T11:00:00Z", "/api/v1/pictures/4", "Picture A"]);
});

test("a viewer reads the conversation on the page, without a field or a way to put it away", () => {
  const html = page("3", projectsData(LIST, { id: 3, detail: DETAIL }, "viewer", "UTC", "2027-01-01T12:00:00.000Z"));
  assert.match(html, /Which bed first\?/);
  assert.match(html, /You can look, not write\./);
  assert.doesNotMatch(html, />Dismiss<|Dismiss moves|<textarea|Yes, sow the north bed/);
});

test("the address names the opened project", () => {
  assert.deepEqual([openedIn("/queue/3"), openedIn("/queue"), openedIn("/queue/new")], ["3", null, "new"]);
});

test("every page of a list is read, and a refusal is the answer", async () => {
  const pages = [{ items: [1], next_before: 5 }, { items: [2], next_before: null }];
  const asked: (number | null)[] = [];
  const all = await readAll<{ items: number[] }>(async (before) => {
    asked.push(before);
    return { ok: true, value: pages[asked.length - 1]! };
  }, (p) => p.items);
  assert.deepEqual([all, asked], [{ ok: true, value: [1, 2] }, [null, 5]]);
  const refused = { ok: false, code: "unavailable" } as never;
  assert.equal(await readAll<{ items: number[] }>(async () => refused, (p) => p.items), refused);
});

test("only what is the reader's own is taken on", () => {
  assert.equal(ownChange(DEFAULT_PALETTE, { ...DEFAULT_PALETTE, onlyMe: true }), true);
  assert.equal(ownChange(DEFAULT_PALETTE, { ...DEFAULT_PALETTE, shared: {} }), false);
});

test("a project's presses: what is sent, and why one failed", async () => {
  const sent: unknown[] = [];
  let answer: unknown = { ok: true, value: { id: 9 } };
  const record = async (...args: unknown[]) => {
    sent.push(args);
    return answer;
  };
  const ctx = { user: { id: 1, name: "a" }, onSignedOut: () => undefined,
    client: { api: { project_add: record, project_edit: record, suggestion_review: record } } } as unknown as
    Parameters<typeof projectActions>[0];
  let reloads = 0;
  const made: number[] = [];
  const presses = projectActions(ctx, () => reloads++, (id) => made.push(id), async () => "#123456");
  assert.equal(await presses.rename("3", "Shed", "v1"), null);
  assert.equal(await presses.decideSuggestion("3", "4", false), null);
  assert.equal(await presses.create({ name: "Shed", about: "", background: false }), null);
  assert.deepEqual(sent, [[{ name: "Shed", about: null, version: "v1" }, { project: 3 }], [{ take: false }, { suggestion: 4 }],
    [{ name: "Shed", about: "", color: "#123456" }]]);
  assert.deepEqual([reloads, made], [2, [9]]);
  answer = { ok: false, code: "validation", message: "A project with that name already exists.", status: 422,
    details: null };
  const line = await presses.describe("3", "Dry.");
  assert.ok(typeof line === "string" && line !== "" && !line.includes("Dry."));
  assert.deepEqual([reloads, made], [2, [9]]);
  // changed meanwhile: the server's words, and the page is read again
  answer = { ok: false, code: "conflict", message: "Changed meanwhile, so nothing was saved.", status: 409,
    details: null };
  assert.equal(await presses.describe("3", "Dry.", "v1"), "Changed meanwhile, so nothing was saved.");
  assert.deepEqual([reloads, made], [3, [9]]);
});
