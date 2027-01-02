// A name changed where it stands: what the writer saw is what is sent with it.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { Editable } from "./projectEdit.ts";
import { mount } from "../testing/mount.ts";

test("the version is the one of when the box opened, and a refused change stays typed", async () => {
  const sent: unknown[][] = [];
  const element = (value: string, version: string) => h(Editable, { as: "p", className: "", value, version,
    what: "name", tip: "The name.", button: "Rename", onSave: async (next: string, seen?: string) => {
      sent.push([next, seen]);
      return "Changed meanwhile.";
    } });
  const view = mount(element("Shed", "v1"));
  const find = (is: (node: ReturnType<typeof view.root.all>[number]) => boolean) => view.root.all().find(is)!;
  // the test DOM has no selector lists: the focus on opening isn't what is tested
  Object.assign(find((node) => node.localName === "form"), { querySelector: () => null });
  await view.press(find((node) => node.textContent === "Rename" && node.localName === "button"));
  await view.redraw(element("Barn", "v2"));
  const box = find((node) => node.localName === "input");
  box.value = "Hut";
  box.dispatch("input");
  await new Promise((later) => setTimeout(later, 20));
  await view.press(find((node) => node.textContent === "Save" && node.localName === "button"));
  view.root.all().find((node) => node.localName === "form")!.dispatch("submit");
  await new Promise((later) => setTimeout(later, 20));
  assert.deepEqual(sent[0], ["Hut", "v1"]);
  assert.match(view.text(), /Changed meanwhile\./);
  assert.equal(find((node) => node.localName === "input").value, "Hut");
});
