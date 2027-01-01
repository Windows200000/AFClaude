import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { PeopleResponse } from "../api/types.gen.ts";
import { PeoplePage } from "../views/people.ts";
import { peopleState, readPeople, screen, type Read } from "./people.ts";

const READ: Read = { you: 1,
  projects: [{ id: 3, name: "Garden", color: "#19838f", highlighted: false }],
  people: [
    { id: 2, name: "Kim", owner: false, owner_group: null, version: 0,
      grants: [{ project: 3, role: "editor", group: "crew" }] },
    { id: 4, name: "Noa", owner: false, owner_group: null, version: 0, grants: [] },
    { id: 1, name: "Sam", owner: true, owner_group: null, version: 0, grants: [] },
  ] };
const page = (read: Read): string => render(h(PeoplePage, { data: { load: "ok", job: null, ...peopleState(read) },
  actions: {} as never, clock: { now: "2027-01-01T03:00:00Z", timeZone: "UTC" } }));

test("the page is connected", () => assert.ok(screen !== null));

test("an owner's reading: rights, the group one comes from, who waits; no computers part, no invites", () => {
  const html = page(READ);
  for (const shown of ["Kim", "Garden", "From group crew", "No access yet", "Everything"]) {
    assert.ok(html.includes(shown), shown);
  }
  assert.ok(!html.includes("Computers"));
  assert.ok(!html.includes("Invite open"));
});

test("a manager's reading shows their projects' people and no owner's part", () => {
  const manager: Read = { you: 2, projects: READ.projects, people: [
    { id: 2, name: "Kim", owner: false, owner_group: null, version: 0,
      grants: [{ project: 3, role: "manager", group: null }] }] };
  const html = page(manager);
  assert.ok(html.includes("Kim"));
  for (const hidden of ["Invite", "Computers", "Reset sign-in"]) assert.ok(!html.includes(hidden), hidden);
});

test("every page is read, and a refusal is the answer", async () => {
  const pages: PeopleResponse[] = [
    { you: 1, projects: READ.projects, people: [READ.people[0]!], next_before: 2 },
    { you: 1, projects: READ.projects, people: [READ.people[2]!], next_before: null }];
  const asked: unknown[] = [];
  const api = { people: async (_body: null, params: { before: number | null }) => {
    asked.push(params.before);
    return { ok: true, value: pages[asked.length - 1]! };
  } };
  const read = await readPeople(api as never);
  assert.deepEqual([read.ok && read.value.people.map((one) => one.id), asked], [[2, 1], [null, 2]]);
  const refused = { ok: false, code: "unavailable" };
  assert.equal(await readPeople({ people: async () => refused } as never), refused);
});
