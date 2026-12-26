// The four actions that get the red warning (D-662): each asks first, closing changes nothing.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { peopleSample } from "../preview/peopleDemo.ts";
import { mount } from "../testing/mount.ts";
import type { FakeElement } from "../testing/dom.ts";
import { PeoplePage } from "./people.ts";
import type { Change } from "./peopleModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const projects = [{ id: "a", name: "Alpha", color: "#112233" }, { id: "b", name: "Beta", color: "#445566" }];

test("inviting an owner warns in red first; turning back makes no link", async () => {
  const done: Change[] = [];
  const page = mount(h(PeoplePage, { data: peopleSample("normal", NOW, projects),
    actions: { act: (change: Change) => { done.push(change); }, dismiss() {}, reload() {} },
    clock: { now: NOW, timeZone: "UTC" } }));
  const button = (label: string): FakeElement => [...page.root.querySelectorAll("button")]
    .find((one) => one.textContent === label)!;
  await page.press(button("Invite"));
  const name = page.root.querySelectorAll("input").find((one) => one.getAttribute("aria-label") === "Name")!;
  name.value = "Jo";
  name.dispatch("input");
  await page.press(button("Owner"));
  await page.press(button("Make the link"));
  assert.ok(page.root.querySelector("dialog")?.textContent.includes("Jo becomes an owner"));
  await page.press(button("Keep as it is"));
  assert.ok(page.root.querySelector("dialog") === null);
  assert.equal(done.length, 0);
  await page.press(button("Make the link"));
  await page.press([...page.root.querySelector("dialog")!.querySelectorAll("button")].at(-1)!);
  assert.deepEqual(done.map((change) => change.kind), ["invite"]);
});
