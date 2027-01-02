// A new project's colour (D-496): the two steps and their three cases.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { suggest, type CheckId } from "../colorMath.ts";
import { DEFAULT_PALETTE, statusColors, type Colors } from "../palette.ts";
import { PreviewApp } from "../preview/previewApp.ts";
import { sample } from "../preview/samples.ts";
import type { FakeElement } from "../testing/dom.ts";
import { browser, mount } from "../testing/mount.ts";
import { busy, CALM_MS } from "../components/calm.ts";
import { NewProjectColor, unasked } from "./newProjectColor.ts";
import type { Role } from "./types.ts";

const OTHERS = sample("typical").projects;
const NEW = suggest(OTHERS);

function popup(role: Role, start: Partial<Colors>, maker?: boolean) {
  let project = { ...OTHERS[0]!, id: "new", name: "Book club", color: NEW };
  let colors: Colors = { ...DEFAULT_PALETTE, ...start };
  const shared: string[] = [];
  const checked: { readonly checks: CheckId[]; readonly own: boolean }[] = [];
  const done: (string | undefined)[] = [];
  const element = () => h(NewProjectColor, { project, projects: [...OTHERS, project], colors, role, maker,
    onShared: (color) => {
      shared.push(color);
      project = { ...project, color };
      void view.redraw(element());
    },
    onChecks: (checks, own) => {
      checked.push({ checks, own });
      colors = own ? { ...colors, own: { ...colors.own, checks } } : { ...colors, checks };
      void view.redraw(element());
    },
    onDone: (own) => done.push(own) });
  const view = mount(element());
  const all = () => view.root.all();
  const press = async (text: string) => {
    const found = all().find((node) => node.localName === "button" && node.textContent === text);
    assert.ok(found !== undefined, `no button ${text}: ${view.text()}`);
    await view.press(found);
  };
  const code = (): string => String(all().find((node) => node.getAttribute("aria-label") === "Colour code")!.value);
  const type = async (color: string) => {
    const field: FakeElement = all().find((node) => node.getAttribute("aria-label") === "Colour code")!;
    field.value = color;
    field.dispatch("input");
    field.dispatch("change");
    await new Promise((later) => setTimeout(later, 20));
  };
  const swatch = (who: string) => all().find((node) => node.getAttribute("data-swatch") === who);
  const check = (name: string) => all().find((node) => node.name === name)!;
  return { view, press, code, type, swatch, check, shared, checked, done };
}

const has = (view: { text: () => string }, words: RegExp) => assert.match(view.text(), words);

test("an owner with own colours takes two steps, each said plainly, with the swatches side by side", async () => {
  const { view, press, code, swatch, shared, done } = popup("owner", { onlyMe: true });
  has(view, /1 of 2For everyoneEveryone will see this colour/);
  assert.equal(code(), NEW);
  assert.equal(swatch("everyone")!.getAttribute("data-on"), "false");
  assert.equal(swatch("everyone")!.getAttribute("data-current"), "true");
  assert.ok(swatch("me")!.className.includes("cp-swatch--empty"));
  await press("Next: yours");
  assert.deepEqual(shared, [NEW]);
  has(view, /2 of 2Only for you/);
  has(view, /Preselected: the colour furthest from /);
  const mine = OTHERS.map((other) => ({ name: other.name, color: other.color }));
  assert.equal(code(), suggest(mine, DEFAULT_PALETTE.checks, statusColors({})));
  assert.equal(swatch("everyone")!.getAttribute("data-on"), "true");
  assert.equal(swatch("me")!.getAttribute("data-current"), "true");
  await press("Use for me");
  assert.equal(done.length, 1);
});

test("a manager who makes a project chooses its colour for everyone too (D-496)", async () => {
  const { view, press, shared } = popup("manager", {}, true);
  has(view, /For everyoneEveryone will see this colour/);
  await press("Use for everyone");
  assert.deepEqual(shared, [NEW]);
});

test("step 2 starts with the colour furthest from one's own, by one's own checks, not with everyone's", async () => {
  const { press, code, done } = popup("owner", { onlyMe: true,
    own: { roles: {}, projects: { [OTHERS[0]!.id]: NEW }, checks: ["others"] } });
  await press("Next: yours");
  const others = OTHERS.map((other, at) => ({ name: other.name, color: at === 0 ? NEW : other.color }));
  assert.equal(code(), suggest(others, ["others"], statusColors({})));
  assert.notEqual(code(), NEW);
  const own = code();
  await press("Use for me");
  assert.deepEqual(done, [own]);
});

test("the popup has the Personalisation tab's list: another colour can be hidden from the comparison", async () => {
  const { view, check } = popup("owner", {});
  const hide = view.root.all().find((node) => node.getAttribute("aria-label") === `Hide ${OTHERS[0]!.name}`)!;
  assert.equal(hide.getAttribute("aria-pressed"), "false");
  await view.press(hide);
  assert.equal(hide.getAttribute("aria-pressed"), "true");
  assert.ok(check("all") !== undefined);
});

test("going back and on again keeps what was chosen, and a new colour for everyone is taken up", async () => {
  const { press, code, type, swatch, shared } = popup("owner", { onlyMe: true });
  await press("Next: yours");
  await type("#2a8fa8");
  await press("Back");
  assert.equal(code(), NEW);
  assert.equal(swatch("everyone")!.getAttribute("data-on"), "true", "still chosen");
  await press("Next: yours");
  assert.equal(code(), "#2a8fa8", "one's own pick stays");
  await press("Back");
  await type("#b5651d");
  assert.equal(swatch("everyone")!.getAttribute("data-on"), "false");
  await press("Next: yours");
  assert.deepEqual(shared, [NEW, NEW, "#b5651d"]);
  assert.equal(code(), "#2a8fa8", "it does not depend on the colour for everyone");
});

test("closing halfway: the colour for everyone chosen so far stays, one's own falls back to it", async () => {
  const early = popup("owner", { onlyMe: true });
  has(early.view, /Closing now keeps the .+ for everyone, and you see it too\./);
  await early.type("#2a8fa8");
  await early.press("Close");
  assert.deepEqual([early.shared, early.done], [[], [undefined]], "an unconfirmed pick is not taken");

  const late = popup("owner", { onlyMe: true });
  await late.type("#2a8fa8");
  await late.press("Next: yours");
  await late.type("#b5651d");
  has(late.view, /Closing now keeps the colour for everyone, .+, for you too\./);
  await late.press("Close");
  assert.deepEqual([late.shared, late.done], [["#2a8fa8"], [undefined]]);
});

test("without own colours there is only the step for everyone", async () => {
  const { view, press, type, swatch, shared, done } = popup("owner", {});
  has(view, /For everyoneEveryone will see this colour/);
  assert.doesNotMatch(view.text(), /of 2|Only for you|Back/);
  assert.equal(swatch("me"), undefined);
  await type("#2a8fa8");
  await press("Use for everyone");
  assert.deepEqual([shared, done], [["#2a8fa8"], [undefined]]);
});

test("without the right to set the shared colour there is only one's own, and that is said", async () => {
  const { view, press, code, swatch, shared, done } = popup("editor", { onlyMe: true });
  has(view, /Only for youThe colour for everyone was chosen already/);
  assert.doesNotMatch(view.text(), /of 2|Back|Use for everyone/);
  assert.equal(swatch("everyone")!.getAttribute("data-on"), "true");
  const own = code();
  await press("Use for me");
  assert.deepEqual([shared, done], [[], [own === NEW ? undefined : own]]);
});

test("each step changes its own checks", async () => {
  const { view, press, check, checked } = popup("owner", { onlyMe: true });
  has(view, /Checks for everyone/);
  await view.press(check("mono"));
  assert.equal(checked.at(-1)!.own, false);
  await press("Next: yours");
  has(view, /Your own checks/);
  assert.equal(check("mono").getAttribute("aria-pressed"), "false", "one's own start from everyone's");
  await view.press(check("tritan"));
  assert.equal(checked.at(-1)!.own, true);
  await press("Back");
  assert.equal(check("tritan").getAttribute("aria-pressed"), "true");
});

test("the preview's \"New project\" shows each of the three cases, chosen in its own bar", async () => {
  const view = mount(h(PreviewApp, { env: browser("/settings/colours").env }));
  const all = () => view.root.all();
  const press = async (text: string) => view.press(all().find((node) => node.localName === "button"
    && node.textContent === text)!);
  const cases = [["both", /1 of 2For everyone/], ["everyone", /For everyoneEveryone will see/],
    ["own", /Only for youThe colour for everyone was chosen already/]] as const;
  for (const [id, words] of cases) {
    const select = all().find((node) => node.getAttribute("aria-label") === "New project's popup")!;
    select.value = id;
    select.dispatch("change");
    await new Promise((done) => setTimeout(done, 20));
    await press("New project");
    // somebody else's project comes by itself, at a calm moment
    if (id === "own") await new Promise((done) => setTimeout(done, CALM_MS + 100));
    has(view, words);
    if (id !== "both") assert.doesNotMatch(view.text(), /of 2/);
    await press("Close");
    assert.ok(!all().some((node) => node.localName === "dialog"), id);
  }
});

test("a reader with own colours is asked about every new project, one after the other (D-557)", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }];
  const known = new Set(["a"]);
  const mine = { ...DEFAULT_PALETTE, onlyMe: true };
  assert.equal(unasked(mine, list, known)!.id, "b");
  assert.equal(unasked(mine, list, new Set([...known, "b"]))!.id, "c");
  assert.equal(unasked(mine, list, new Set(["a", "b", "c"])), undefined);
  assert.equal(unasked(DEFAULT_PALETTE, list, known), undefined, "without own colours there is nothing to ask");
});

test("such a popup waits while something is typed or another popup is open", () => {
  const doc = (activeElement: object | null, dialog: object | null) =>
    ({ activeElement, querySelector: () => dialog }) as unknown as Document;
  assert.equal(busy(doc(null, null)), false);
  assert.equal(busy(doc({ localName: "button" }, null)), false);
  assert.equal(busy(doc({ localName: "input", type: "checkbox" }, null)), false);
  assert.equal(busy(doc({ localName: "input", type: "text" }, null)), true);
  assert.equal(busy(doc({ localName: "textarea" }, null)), true);
  assert.equal(busy(doc(null, {})), true);
});
