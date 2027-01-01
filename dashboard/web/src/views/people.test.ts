import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { finished, PEOPLE_STATES, peopleSample, type PeopleDemoState } from "../preview/peopleDemo.ts";
import { mayOpen, SETTINGS_PAGES } from "../shell.ts";
import { ComputerRows, PeoplePage, type PeopleData } from "./people.ts";
import { allowed, lacking, needsStepUp, ownerBlock, readerOf, removeBlock, undoOf, visiblePeople, visibleProjects,
  type Change, type Member } from "./peopleModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = [{ id: "a", name: "Alpha", color: "#112233" }, { id: "b", name: "Beta", color: "#445566" }];
const loaded = (state: PeopleDemoState = "normal"): Extract<PeopleData, { load: "ok" }> => {
  const data = peopleSample(state, NOW, projects);
  assert.equal(data.load, "ok");
  return data as Extract<PeopleData, { load: "ok" }>;
};
const drawn = (data: PeopleData): string => render(h(PeoplePage, {
  data, actions: { act() {}, dismiss() {}, reload() {} }, clock: { now: NOW, timeZone: "UTC" } }));
const member = (data: ReturnType<typeof loaded>, id: string): Member =>
  [...data.people, ...data.computers].find((item) => item.id === id)!;
const grant = (who: string, project: string, to: "viewer" | "editor" | "manager" | null): Change =>
  ({ kind: "grant", who, project, to });

test("the page is in the menu of owners and managers only, before Account", () => {
  assert.ok(mayOpen("owner", "people") && mayOpen("manager", "people"));
  assert.ok(!mayOpen("editor", "people") && !mayOpen("viewer", "people"));
  assert.equal(SETTINGS_PAGES[SETTINGS_PAGES.indexOf("account") - 1], "people");
  const data = loaded();
  const editor = { ...data, you: "kim" };
  assert.equal(readerOf(editor).kind, "none");
  assert.deepEqual(visiblePeople(editor), []);
  assert.ok(!drawn(editor).includes("Noa"));
});

test("a manager sees their own project's people and nothing of other projects, invites or computers", () => {
  const data = loaded("manager");
  assert.deepEqual(visibleProjects(data).map((project) => project.id), ["a"]);
  assert.deepEqual(visiblePeople(data).map((person) => person.id), ["you", "kim", "ren"]);
  assert.ok(visiblePeople(data).every((person) => person.grants.every((item) => item.project === "a")));
  const page = drawn(data);
  for (const hidden of ["Noa", "Sam", "Beta", "Invite", "Computers", "Reset sign-in", "Remove", "pl-who\" aria-expanded"]) {
    assert.ok(!page.includes(hidden), hidden);
  }
});

test("a manager gives and takes Editor and Viewer in their project, and nothing more", () => {
  const data = loaded("manager");
  for (const to of ["viewer", "editor", null] as const) assert.ok(allowed(data, grant("kim", "a", to)));
  assert.ok(!allowed(data, grant("kim", "a", "manager")));
  assert.ok(!allowed(data, grant("kim", "b", "editor")));
  assert.ok(!allowed(data, grant("you", "a", "viewer")), "a manager's own role is the owner's to change");
  assert.ok(!allowed(data, grant("sam", "a", "viewer")));
  assert.ok(!allowed(data, grant("ren", "a", "editor")), "a group's role");
  assert.ok(!allowed(data, grant("laptop", "a", "viewer")));
  const others: Change[] = [{ kind: "owner", who: "kim", to: true }, { kind: "remove", who: "kim" },
    { kind: "reset", who: "kim" }, { kind: "addComputer" }, { kind: "revoke", who: "laptop" },
    { kind: "invite", name: "Jo", owner: false, grants: [] }];
  assert.ok(others.every((change) => !allowed(data, change)));
});

test("the last owner made here can't be removed or demoted; a group's owner doesn't count", () => {
  const data = loaded("lastowner");
  assert.match(ownerBlock(data, member(data, "you"))!, /only owner/);
  assert.ok(!allowed(data, { kind: "owner", who: "you", to: false }));
  assert.ok(!allowed(data, { kind: "remove", who: "you" }));
  assert.match(ownerBlock(data, member(data, "sam"))!, /group/);
  assert.ok(!allowed(data, { kind: "remove", who: "sam" }));
  // a computer that is an owner is no way back in either
  const machine = { ...data, computers: data.computers.map((item) => ({ ...item, owner: true })) };
  assert.ok(!allowed(machine, { kind: "owner", who: "you", to: false }));
  assert.ok(allowed(machine, { kind: "owner", who: "laptop", to: false }));
  // with a second one made here it is allowed
  assert.equal(removeBlock(loaded(), member(loaded(), "you")), null);
});

test("waiting people come first, and what a group gave is said and can't be changed", () => {
  const data = loaded("waiting");
  assert.equal(visiblePeople(data)[0]?.id, "mika");
  assert.ok(drawn(data).includes("No access yet"));
  assert.ok(!allowed(loaded(), grant("ren", "a", null)));
  assert.ok(drawn(loaded()).includes("From group gardeners"));
});

test("a change is made, can be undone where it can be, and rights changes ask that it is you", () => {
  const data = loaded();
  const change = grant("kim", "a", "manager");
  assert.deepEqual(undoOf(data, change), grant("kim", "a", "editor"));
  const next = finished(data, change, NOW) as typeof data;
  assert.equal(member(next, "kim").grants.find((item) => item.project === "a")?.role, "manager");
  assert.equal(member(next, "kim").version, 2);
  assert.ok(drawn(next).includes("Undo"));
  assert.ok(drawn(next).includes(">M<"), "the patch says the new right");
  assert.equal(undoOf(data, { kind: "remove", who: "kim" }), null);
  assert.ok(needsStepUp(change) && needsStepUp({ kind: "reset", who: "kim" }));
  assert.ok(!needsStepUp({ kind: "rename", who: "laptop", name: "x" }));
});

test("a link's secret is shown once, and the states say what happened", () => {
  const invited = loaded("invited");
  assert.ok(drawn(invited).includes("#invite-demo-"));
  assert.ok(!drawn({ ...invited, job: null }).includes("#invite-demo-"));
  assert.ok(drawn(loaded("failed")).includes("Not saved. The server did not answer."));
  assert.ok(drawn(loaded("conflict")).includes("Sam changed this while you were looking"));
  assert.ok(drawn(loaded("alone")).includes("Only you so far."));
  for (const { id } of PEOPLE_STATES) assert.ok(drawn(peopleSample(id, NOW, projects)).length > 0, id);
});

test("a patch says its right with a letter and a share of paint; an owner has one, \"Everything\"", () => {
  const data = loaded();
  const page = drawn(data);
  for (const [letter, share] of [["V", "viewer"], ["E", "editor"], ["M", "manager"]] as const) {
    assert.ok(page.includes(`>${letter}<`) && page.includes(`pl-share--${share}`), share);
  }
  assert.ok(page.includes("Everything"));
  assert.ok(page.includes("Add a project for Kim") === false, "she is in both");
  assert.ok(page.includes("Add a project for Noa"));
});

test("\"+\" offers only what the reader may give", () => {
  const data = loaded("manager");
  assert.deepEqual(lacking(data, member(data, "noa")).map((project) => project.id), ["a"]);
  assert.deepEqual(lacking(loaded(), member(loaded(), "noa")).map((project) => project.id), ["a"]);
  assert.deepEqual(lacking(loaded(), member(loaded(), "you")), []);
});

test("the last owner is told why, under the name or \"Everything\"", () => {
  const data = loaded("lastowner");
  const job = { change: { kind: "owner", who: "you", to: false }, state: "failed" } as const;
  assert.ok(drawn({ ...data, job }).includes("Make another person owner first"));
});

test("the computers are listed on the Server page, not here (D-574)", () => {
  const data = loaded();
  const page = drawn(data);
  assert.ok(!page.includes("Computers") && !page.includes("build-box"));
  const rows = render(h(ComputerRows, { data, actions: { act() {}, dismiss() {}, reload() {} },
    clock: { now: NOW, timeZone: "UTC" } }));
  assert.ok(rows.includes("laptop") && rows.includes("build-box") && !rows.includes("Kim"));
  assert.equal(render(h(ComputerRows, { data: loaded("alone"), actions: { act() {}, dismiss() {}, reload() {} },
    clock: { now: NOW, timeZone: "UTC" } })), '<div class="people pl-computers"></div>');
});
