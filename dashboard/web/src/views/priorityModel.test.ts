// The priority list's logic (D-502 to D-505): parts, splits, gluing, what a drag takes, and what marks put first.
import assert from "node:assert/strict";
import { test } from "node:test";
import { projectSample } from "../preview/projectSamples.ts";
import { landing, leavesOf, moved, NOTHING_OPEN, partWords, places, reorderedInside, rowsOf, runsFirst, runsOf, stepped, takenFrom, toggle,
  withProjects, type Leaf } from "./priorityModel.ts";

/** "a1": project a, phase 1. Two tasks in a phase: "a1x a1y". */
const list = (words: string): readonly Leaf[] => words.split(" ").map((word) => ({
  id: word, project: word[0]!, phase: { id: word.slice(0, 2), name: `Phase ${word.slice(0, 2)}` },
  task: word.length > 2 ? word : null,
}));
const words = (leaves: readonly Leaf[]): string => leaves.map((leaf) => leaf.id).join(" ");
const runs = (leaves: readonly Leaf[]): string => runsOf(leaves).map((run) => `${run.project}${run.end - run.start}`)
  .join(" ");

test("a run is what of one project lies directly together", () => {
  assert.equal(runs(list("a1 a2 b1 a3 c1 c2")), "a2 b1 a1 c2");
});

test("a drag takes everything of the project directly below", () => {
  const leaves = list("a1 a2 a3 a4 a5 b1 a6");
  assert.deepEqual(takenFrom(leaves, 2), { start: 2, end: 5 });
  assert.deepEqual(takenFrom(leaves, 0), { start: 0, end: 5 });
  assert.deepEqual(takenFrom(leaves, 6), { start: 6, end: 7 });
});

test("dragging phase 3 down takes 3, 4 and 5 and splits the project", () => {
  const leaves = list("a1 a2 a3 a4 a5 b1 c1");
  const after = moved(leaves, takenFrom(leaves, 2), 6);
  assert.equal(words(after), "a1 a2 b1 a3 a4 a5 c1");
  assert.equal(runs(after), "a2 b1 a3 c1");
});

test("put back right after its project it is glued, from below and from above", () => {
  const split = list("a1 a2 b1 a3 a4");
  assert.equal(runs(moved(split, takenFrom(split, 3), 2)), "a4 b1");
  // the upper part moved down to just before the lower one
  const down = moved(split, takenFrom(split, 0), 3);
  assert.equal(words(down), "b1 a1 a2 a3 a4");
  assert.equal(runs(down), "b1 a4");
  // and put after the lower one
  assert.equal(words(moved(split, takenFrom(split, 0), 5)), "b1 a3 a4 a1 a2");
});

test("a drag that ends where it began changes nothing", () => {
  const leaves = list("a1 a2 b1 c1");
  const taken = takenFrom(leaves, 1);
  for (const to of [1, 2]) assert.equal(moved(leaves, taken, to), leaves);
});

test("a task can be dragged out of its phase, with the rest of the project below", () => {
  const leaves = list("a1x a1y a1z a2 b1x b1y");
  const after = moved(leaves, takenFrom(leaves, 1), 5);
  assert.equal(words(after), "a1x b1x a1y a1z a2 b1y");
  const open = { runs: new Set(leaves.map((leaf) => leaf.id)), phases: new Set(["a1x", "a1y", "a1z", "b1x", "b1y"]) };
  assert.deepEqual(rowsOf(after, open).map((row) => row.key), [
    "run:a1x", "phase:a1x", "task:a1x", "run:b1x", "phase:b1x", "task:b1x",
    "run:a1y", "phase:a1y", "task:a1y", "task:a1z", "phase:a2", "run:b1y", "phase:b1y", "task:b1y"]);
});

test("rows follow what is opened; a split leaves both parts open", () => {
  const leaves = list("a1 a2 b1");
  const closed = rowsOf(leaves, NOTHING_OPEN);
  assert.deepEqual(closed.map((row) => row.kind), ["run", "run"]);
  const opened = toggle(leaves, NOTHING_OPEN, closed[0]!);
  assert.deepEqual(rowsOf(leaves, opened).map((row) => row.kind), ["run", "phase", "phase", "run"]);
  const split = moved(leaves, { start: 1, end: 2 }, 3);
  assert.deepEqual(rowsOf(split, opened).map((row) => row.kind), ["run", "phase", "run", "run", "phase"]);
  assert.deepEqual(rowsOf(split, toggle(split, opened, rowsOf(split, opened)[0]!)).map((row) => row.open),
    [false, false, true, false]);
});

test("places are the shown rows' edges, its own counted once", () => {
  const leaves = list("a1 b1 b2 c1");
  const rows = rowsOf(leaves, NOTHING_OPEN);
  const taken = takenFrom(leaves, 1);
  assert.deepEqual(places(leaves, rows, taken), [0, 1, 4]);
  assert.equal(stepped(places(leaves, rows, taken), taken, -1), 0);
  assert.equal(stepped(places(leaves, rows, taken), taken, 1), 4);
  assert.equal(stepped(places(leaves, rows, taken), taken, "bottom"), 4);
  assert.equal(stepped(places(leaves, rows, { start: 0, end: 1 }), { start: 0, end: 1 }, -1), null);
});

test("marks put repeating ones first together, then the marked in list order, interleaved", () => {
  const order = list("a1 b1 c1 a2 b2 b3");
  const first = runsFirst(order, ["r", "s"], new Set(["b", "a", "s"]));
  assert.deepEqual(first.together, ["s"]);
  assert.equal(words(first.leaves), "a1 b1 a2 b2 b3");
  assert.equal(words(order), "a1 b1 c1 a2 b2 b3");
  // with what lay between unmarked, the parts stand together on top only
  assert.equal(runs(runsFirst(order, [], new Set(["a"])).leaves), "a2");
});

test("repeating projects are not listed and new ones go to the bottom", () => {
  const { projects } = projectSample("typical");
  const all = withProjects([], projects);
  assert.ok(!all.some((leaf) => ["photos", "links", "self"].includes(leaf.project)));
  const reversed = [...all].reverse();
  const made = { ...projects[0]!, id: "new-1", phases: [] };
  const after = withProjects(reversed, [...projects, made]);
  assert.deepEqual(after.slice(0, -1), reversed);
  assert.equal(after.at(-1)!.project, "new-1");
  assert.equal(partWords(after, { start: after.length - 1, end: after.length }), "No plan yet");
  assert.ok(withProjects(after, projects).every((leaf) => leaf.project !== "new-1"));
});

test("a phase that comes up twice in a part is named once", () => {
  const leaves = list("a1x b1 a1y a2 a1z");
  assert.equal(partWords(leaves, { start: 0, end: 1 }), "Phase a1");
  assert.equal(partWords(leaves, { start: 2, end: 5 }), "Phase a1, Phase a2");
});

test("only open work is listed", () => {
  const garden = projectSample("typical").projects[0]!;
  assert.ok(leavesOf(garden).every((leaf) => !["Plant list", "Bed layout"].includes(leaf.phase!.name)));
});

test("the gap opens where the drag is nearest, and where it began nothing moves", () => {
  // four rows of 40 with 10 between
  const rows = [0, 1, 2, 3].map((start) => ({ start, top: start * 50, height: 40 }));
  const taken = { start: 1, end: 2 };
  const at = [0, 1, 3, 4];
  assert.deepEqual(landing(rows, taken, at, 55), { to: 1, top: 50, height: 40, shifts: [0, 0, 0, 0] });
  assert.deepEqual(landing(rows, taken, at, 8), { to: 0, top: 0, height: 40, shifts: [50, 0, 0, 0] });
  assert.deepEqual(landing(rows, taken, at, 98), { to: 3, top: 100, height: 40, shifts: [0, 0, -50, 0] });
  assert.deepEqual(landing(rows, taken, at, 500), { to: 4, top: 150, height: 40, shifts: [0, 0, -50, -50] });
});

test("a project counts as reordered only where its own pieces swap, not when others move between them (D-535)", () => {
  const piece = (project: string, name: string): Leaf => ({ id: `${project}/${name}`, project, phase: null,
    task: name });
  const [a, b, c, x, y] = [piece("p", "a"), piece("p", "b"), piece("p", "c"), piece("q", "x"), piece("q", "y")];
  const confirmed = [a, b, x, y, c];
  assert.deepEqual(reorderedInside(confirmed, confirmed), []);
  assert.deepEqual(reorderedInside(confirmed, [x, a, y, b, c]), [], "only others moved between them");
  assert.deepEqual(reorderedInside(confirmed, [c, a, b, x, y]), ["p"], "a later piece above an earlier one");
  assert.deepEqual(reorderedInside(confirmed, [b, a, y, x, c]), ["p", "q"]);
  assert.deepEqual(reorderedInside(confirmed, [a, c, piece("p", "new"), x]), [], "new and gone pieces don't count");
  assert.deepEqual(reorderedInside([], confirmed), []);
});
