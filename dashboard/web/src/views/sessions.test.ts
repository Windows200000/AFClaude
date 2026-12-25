import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { SESSION_STATES, sessionsSample, sessionsRole, viewerProjects, type SessionDemoState }
  from "../preview/sessionsDemo.ts";
import { SessionsPage, type SessionsData } from "./sessions.ts";
import { projectsOf, split, visible, type Session } from "./sessionsModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = [{ id: "a", name: "Alpha", color: "#112233" }, { id: "b", name: "Beta", color: "#445566" }];
const all = (state: SessionDemoState = "normal"): readonly Session[] => {
  const data: SessionsData = sessionsSample(state, NOW, projects);
  return data.load === "ok" ? data.sessions : [];
};
const drawn = (state: SessionDemoState): string => render(h(SessionsPage, {
  data: sessionsSample(state, NOW, projects), actions: { reload() {} }, clock: { now: NOW, timeZone: "UTC" },
  role: sessionsRole(state), projects: viewerProjects(projects) }));

test("only an owner sees chats outside their projects, a stopped one among them (D-299)", () => {
  assert.equal(visible(all(), "owner", []).length, all().length);
  for (const role of ["viewer", "editor", "manager"] as const) {
    const seen = visible(all(), role, ["a"]);
    assert.ok(seen.length > 0 && seen.every((session) => session.project?.id === "a"), role);
  }
});

test("working first, finished apart, and the filter keeps one project's", () => {
  const { open, done } = split(all(), null);
  assert.deepEqual(open.map((session) => session.state), ["working", "saving", "waiting"]);
  assert.deepEqual(done.map((session) => session.id), ["manager-old", "review-1"]);
  assert.deepEqual(split(all(), "b").open.map((session) => session.id), ["manager-1"]);
  assert.deepEqual(projectsOf(all()).map((project) => project.id).sort(), ["a", "b"]);
});

test("the page says what is missing, and offers the filter only among projects", () => {
  for (const { id } of SESSION_STATES) assert.ok(drawn(id).length > 50, id);
  assert.ok(drawn("normal").includes("Open in Claude") && drawn("normal").includes("Which project"));
  assert.ok(drawn("idle").includes("Nothing is running") && drawn("idle").includes("Finished (2)"));
  assert.ok(drawn("empty").includes("No sessions yet"));
  assert.ok(drawn("nolink").includes("No link to open it"));
  assert.ok(!drawn("nonotes").includes("All its notes") && drawn("nonotes").includes("saved no notes yet"));
  assert.ok(drawn("failed").includes("Try again"));
  const viewer = drawn("viewer");
  assert.ok(!viewer.includes("Which project") && !viewer.includes("Fixing the photo") && !viewer.includes("Beta"));
});
