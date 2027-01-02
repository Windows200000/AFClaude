import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { PriorityResponse } from "../api/types.gen.ts";
import { PriorityPage } from "../views/priority.ts";
import { priorityData, screen } from "./priority.ts";

const READ: PriorityResponse = {
  projects: [{ id: 3, name: "Garden planner", color: "#19838f", highlighted: false },
    { id: 4, name: "Recipes", color: "#9c585f", highlighted: false }],
  can_create: true, pieces: [
    { id: "3/p3-1/7", project: 3, phase_id: "p3-1", phase_name: "Dashboard 1", task: "Sow" },
    { id: "4/9", project: 4, phase_id: "9", phase_name: "Collect", task: null },
    { id: "3/all", project: 3, phase_id: null, phase_name: null, task: null }],
};

test("the page is connected", () => assert.ok(screen !== null));

test("the pieces are the list, unmarked and as the task-managers know it", () => {
  const data = priorityData(READ, "viewer");
  assert.deepEqual(data.order.map((leaf) => [leaf.project, leaf.phase?.name ?? null, leaf.task]),
    [["3", "Dashboard 1", "Sow"], ["4", "Collect", null], ["3", null, null]]);
  assert.equal(data.confirmed, data.order);
  assert.equal(data.marked.size, 0);
});

test("the view draws it, and an empty list too", () => {
  const draw = (read: PriorityResponse) => render(h(PriorityPage, { data: priorityData(read, "owner"),
    link: () => ({ href: "#", onClick: () => undefined }), actions: { reorder: () => false as const, mark: () => false as const } }));
  assert.match(draw(READ), /Garden planner/);
  assert.match(draw(READ), /Recipes/);
  assert.match(draw({ projects: [], can_create: true, pieces: [] }), /Nothing in the list yet\./);
});
