import assert from "node:assert/strict";
import { test } from "node:test";
import { peopleSample } from "../preview/peopleDemo.ts";
import { applied, intoServerBy, movable, type Change, type PeopleState } from "./peopleModel.ts";
import { hasChoice, intoServer, placeOf } from "./places.ts";
import { visible } from "./visibility.ts";

const PROJECTS = [{ id: "a", name: "A", color: "#000000" }, { id: "b", name: "B", color: "#111111" }];
const state = (): PeopleState => peopleSample("normal", "2027-03-17T12:00:00Z", PROJECTS) as unknown as PeopleState;

test("with one place set up there is nothing to choose", () => {
  assert.ok(!hasChoice({ offered: "own", usual: "own" }) && hasChoice({ offered: "both", usual: "own" }));
  assert.equal(placeOf({ offered: "own", usual: "own" }, "server"), "own");
  assert.ok(!visible("chat_place_default", { chat_places: "server" }));
});

test("whoever gets a way into the server by a change is named, and the project can move instead", () => {
  const grant: Change = { kind: "grant", who: "sam", project: "a", to: "editor" };
  const data = { ...state(), people: state().people.map((person) =>
    person.id === "sam" ? { ...person, owner: false, grants: [] } : person) };
  assert.deepEqual(intoServerBy(data, grant), { name: "Sam", projects: ["a"] });
  assert.equal(intoServerBy(data, { ...grant, to: "viewer" }), null);
  assert.equal(intoServerBy(data, { ...grant, project: "b" }), null, "B runs in its own space");
  assert.equal(intoServerBy(data, { ...grant, who: "kim" }), null, "Kim writes on the server already");
  assert.ok(movable(data, ["a"]));
  const moved = applied(data, { ...grant, ownSpace: true }, "2027-03-19T12:00:00Z");
  assert.equal(moved.projects[0]?.place, "own");
  assert.equal(intoServerBy(data, { kind: "invite", name: "Jo", owner: false,
    grants: [{ project: "a", role: "manager", group: null }] })?.name, "Jo");
});

test("the warning names everyone", () => {
  assert.ok(intoServer(["Kim", "Noa"], "").startsWith("Kim and Noa get a way"));
});
