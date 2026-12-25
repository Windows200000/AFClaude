// A repeating project's nights and steps (D-486, D-487).
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { nextNight } from "../preview/projectPreview.ts";
import { mount } from "../testing/mount.ts";
import { FIRST_SCHEDULE, StepsEditor, WhenItRuns } from "./flowEditor.ts";
import { scheduleWords, type Schedule } from "./projectTypes.ts";

test("the nights are said in plain words", () => {
  assert.equal(scheduleWords({ days: ["mon"], every: 1 }), "Every Monday night");
  assert.equal(scheduleWords({ days: ["fri"], every: 2 }), "Every second week, Friday night");
  assert.equal(scheduleWords({ days: ["thu", "mon"], every: 1 }), "Monday and Thursday nights");
  assert.equal(scheduleWords({ days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], every: 1 }), "Every night");
});

test("the next night is the first chosen day from today", () => {
  const now = "2027-03-22T09:00:00+01:00";
  assert.equal(nextNight(now, FIRST_SCHEDULE), "2027-03-22T23:00:00+01:00");
  assert.equal(nextNight(now, { days: ["sun"], every: 1 }), "2027-03-28T23:00:00+01:00");
  assert.equal(nextNight(now, null), null);
});

test("days are asked only where it runs regularly, and one stays chosen (D-538)", async () => {
  const said: (Schedule | null)[] = [];
  const view = mount(h(WhenItRuns, { value: null, onChange: (next: Schedule | null) => said.push(next) }));
  assert.doesNotMatch(view.text(), /Mon|week/);
  const press = async (text: string) => view.press(view.root.all().find((node) => node.localName === "button"
    && node.textContent === text)!);
  await press("Regularly");
  assert.deepEqual([...said], [FIRST_SCHEDULE]);
  await view.redraw(h(WhenItRuns, { value: FIRST_SCHEDULE as Schedule | null, onChange: (next: Schedule | null) => said.push(next) }));
  assert.match(view.text(), /Every Monday night\./);
  await press("Thu");
  assert.deepEqual(said.at(-1), { days: ["mon", "thu"], every: 1 });
  const monday = view.root.all().find((node) => node.getAttribute("aria-label") === "Monday")!;
  assert.ok(monday.getAttribute("disabled") !== null);
  await press("On a button press");
  assert.equal(said.at(-1), null);
});

test("steps are added, moved, renamed and removed; a made project keeps one", async () => {
  let steps = ["Look", "Report"];
  const element = (keep = 0): unknown => h(StepsEditor, { steps, keep, onChange: (next) => {
    steps = next;
    void view.redraw(element(keep));
  } });
  const view = mount(element(1));
  const named = (name: string) => view.root.all().find((node) => node.getAttribute("aria-label") === name)!;
  await view.press(named("Step 2 earlier"));
  assert.deepEqual(steps, ["Report", "Look"]);
  const field = named("New step");
  field.value = "Tidy";
  field.dispatch("input");
  await new Promise((later) => setTimeout(later, 20));
  await view.press(view.root.all().find((node) => node.textContent === "Add" && node.localName === "button")!);
  assert.deepEqual(steps, ["Report", "Look", "Tidy"]);
  await view.press(named("Remove step 1"));
  await view.press(named("Remove step 1"));
  assert.deepEqual(steps, ["Tidy"]);
  assert.ok(named("Remove step 1").getAttribute("disabled") !== null);
});
