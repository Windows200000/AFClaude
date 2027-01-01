import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { GENERAL_STATES, generalSample, type GeneralState } from "../preview/generalDemo.ts";
import { REGISTRY } from "../preview/settingsRegistry.ts";
import { MAX_KEYWORDS_SHOWN, MAX_TEXT, mostShown, plain, refsOf, join, unmarked, bare } from "../glossary.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { found, GeneralSettings, shown, textsOf, type GeneralActions, type GeneralData } from "./general.ts";
import { apply, CATEGORIES, differs, FAILED, GONE, grouped, groupOf, onPage, resettable, toReset, UNADVISED, unadvised,
  type Held, type Setting } from "./generalModel.ts";
import { SETTING_TEXTS } from "./generalTexts.ts";
import { CONDITIONS, unmet, visible } from "./visibility.ts";

const nothing = (): void => {};
const ACTIONS: GeneralActions = { set: nothing, reset: nothing, undo: nothing, dismiss: nothing };
const HOURS = { href: "#/window", onClick: nothing };
const data = (state: GeneralState, more: Partial<GeneralData> = {}): GeneralData =>
  ({ settings: generalSample(state, false), done: null, problem: null, mayEdit: true, ...more });
const element = (of: GeneralData, actions = ACTIONS) => h(GeneralSettings, { data: of, actions, hours: HOURS });
const page = (of: GeneralData): string => render(element(of) as VNode);
const held = (state: GeneralState = "default"): Held =>
  ({ settings: generalSample(state, false), done: null, problem: null });
const value = (of: Held, key: string): unknown => of.settings.find((setting) => setting.key === key)!.value;

test("every setting has a plain name and a full explanation, and no other text is left over", () => {
  assert.deepEqual(Object.keys(SETTING_TEXTS).sort(),
    REGISTRY.map((entry) => entry.key).filter((key) => !GONE.has(key)).sort());
  for (const setting of generalSample("unadvised", false).filter((one) => !GONE.has(one.key))) {
    const meta = textsOf(setting.key);
    assert.ok(!meta.name.includes("_"), meta.name);
    const tip = join([meta.about, `Now: ${shown(setting)}. Default: ${shown(setting, setting.default)}.`]);
    assert.ok(plain(tip).length <= MAX_TEXT, `${setting.key}: ${plain(tip).length} characters`);
    assert.ok(mostShown(refsOf(tip)).count <= MAX_KEYWORDS_SHOWN, setting.key);
    assert.deepEqual(unmarked(bare(meta.about), refsOf(meta.about)), [], setting.key);
  }
});

test("every setting with its place here is in exactly one group; the others are set elsewhere or gone", () => {
  const settings = generalSample("normal", false);
  const here = onPage(settings);
  const all = grouped(here).flatMap((group) => group.settings);
  assert.equal(new Set(all.map((setting) => setting.key)).size, here.length);
  assert.equal(all.length, here.length);
  for (const key of ["pacing_min_gap", "reserve_threshold", "last_mile_hours", "window_days", "automation_paused"]) {
    assert.ok(!here.some((setting) => setting.key === key), key);
  }
  assert.ok(!settings.filter((setting) => setting.key === "pacing_min_gap").some((s) => found([s], "smallest").length));
});

test("every setting of the registry is in exactly one category, and no category names one that is not there", () => {
  const listed = CATEGORIES.flatMap((category) => category.keys);
  assert.equal(new Set(listed).size, listed.length, "a setting is listed twice");
  const expected = REGISTRY.map((entry) => entry.key).filter((key) => !GONE.has(key));
  const settings = generalSample("normal", false).filter((setting) => !GONE.has(setting.key));
  assert.deepEqual(settings.filter((setting) => !listed.includes(setting.key) && groupOf(setting) !== "limits"), []);
  assert.deepEqual(listed.filter((key) => !expected.includes(key)), []);
  assert.deepEqual(grouped(settings).flatMap((group) => group.settings.map((setting) => setting.key)).sort(),
    expected.sort());
  assert.equal(grouped(settings).at(-1)!.id, "limits");
});

test("every condition names known settings, and each holds on one side and not on the other", () => {
  const known = new Set(REGISTRY.map((entry) => entry.key));
  const values = Object.fromEntries(REGISTRY.map((entry) => [entry.key, entry.default]));
  for (const [key, needs] of Object.entries(CONDITIONS)) {
    assert.ok(known.has(key), key);
    for (const need of needs) {
      assert.ok(known.has(need.to), `${key}: to ${need.to}`);
      // every need met, then this one failed by every choice of it being the other way
      const met = { ...values };
      const failed: Record<string, unknown> = {};
      for (const other of needs) {
        const choice = other.oneOf[0]!;
        met[choice.key] = "is" in choice ? choice.is : "other";
      }
      for (const choice of need.oneOf) {
        assert.ok(known.has(choice.key), `${key}: ${choice.key}`);
        failed[choice.key] = "is" in choice ? "other" : choice.not;
      }
      assert.equal(visible(key, met), true, key);
      assert.equal(unmet(key, { ...met, ...failed }), need, key);
      assert.equal(visible(key, { ...met, ...failed }), false, key);
      assert.ok(need.why.endsWith("."), key);
    }
  }
  assert.throws(() => visible("fillup_factor", {}), /fillup_enabled/);
});

test("a choice brings its settings and takes the others away, keeping their values", () => {
  const keys = (of: Held) => onPage(of.settings).map((setting) => setting.key);
  const start = apply(held(), { kind: "set", key: "pacing_session_cap", value: 70 });
  assert.ok(keys(start).includes("pacing_session_cap") && !keys(start).includes("projection_threshold"));
  const simple = apply(start, { kind: "set", key: "usage_model", value: "linear" });
  assert.ok(!keys(simple).includes("pacing_session_cap") && keys(simple).includes("projection_threshold"));
  assert.equal(value(simple, "pacing_session_cap"), 70);
});

test("the search finds a setting that is not shown, says why and leads to the choice", async () => {
  const view = mount(element(data("default")));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const input = view.root.all().find((node: FakeElement) => node.getAttribute("aria-label") === "Search the settings")!;
  const type = async (text: string) => {
    (input as unknown as { value: string }).value = text;
    input.dispatch("input");
    await settle();
  };
  await type("today's pace stop");
  assert.ok(view.text().includes("Only used with today's pace: choose “Go by today's pace”"));
  assert.ok(view.root.all().some((node: FakeElement) => node.textContent === "Go to How your weekly limit is judged"));
  await type("room kept");
  assert.ok(view.text().includes("Set on Hours."));
  assert.ok(view.text().includes("Open Hours"));
  await type("smallest budget");
  assert.ok(view.text().includes("No setting has these words."));
});

test("at the default nothing is changed or not advised; the normal sample has changes only", () => {
  const standard = generalSample("default", false);
  assert.deepEqual(toReset(standard), []);
  assert.deepEqual(standard.flatMap((setting) => unadvised(setting.key, standard)), []);
  const normal = generalSample("normal", false);
  assert.ok(toReset(normal).length > 3);
  assert.deepEqual(normal.flatMap((setting) => unadvised(setting.key, normal)), []);
});

test("every rule names a setting; values that are not advised say why and are saved all the same", () => {
  for (const rule of UNADVISED) assert.ok(REGISTRY.some((entry) => entry.key === rule.key), rule.key);
  const after = apply(held(), { kind: "set", key: "session_stop_pct", value: 99 });
  assert.equal(value(after, "session_stop_pct"), 99);
  assert.match(unadvised("session_stop_pct", after.settings)[0]!, /session can fill up/);
  const disk = apply(held(), { kind: "set", key: "host_disk_warn_gb", value: 1 });
  assert.equal(unadvised("host_disk_warn_gb", disk.settings).length, 1);
  assert.ok(page(data("unadvised")).includes("not advised"));
});

test("a change can be undone; a value out of range or a silent server leaves all as it was", () => {
  const start = held();
  const set = apply(start, { kind: "set", key: "session_stop_pct", value: 90 });
  assert.equal(set.done?.at, "session_stop_pct");
  assert.deepEqual(apply(set, { kind: "undo" }).settings, start.settings);
  const wide = apply(start, { kind: "set", key: "session_stop_pct", value: 40 });
  assert.equal(value(wide, "session_stop_pct"), 95);
  assert.match(wide.problem!.text, /from 50 to 99/);
  assert.equal(apply(start, { kind: "set", key: "session_stop_pct", value: Number.NaN }).settings, start.settings);
  const failed = apply(start, { kind: "set", key: "session_stop_pct", value: 90 }, true);
  assert.equal(value(failed, "session_stop_pct"), 95);
  assert.equal(failed.problem?.text, FAILED);
  assert.equal(apply(failed, { kind: "dismiss" }).problem, null);
  // shown only, or set elsewhere
  assert.equal(value(apply(start, { kind: "set", key: "working_root", value: "/x" }), "working_root"),
    "/work/afclaude");
  assert.equal(value(apply(start, { kind: "set", key: "window_tz", value: "UTC" }), "window_tz"), "Europe/Berlin");
});

test("a reset of all reaches what has a default here, and one undo takes all of it back", () => {
  const start = held("unadvised");
  const keys = toReset(start.settings).map((setting) => setting.key);
  assert.ok(keys.length > 5);
  for (const kept of ["claude_plan", "working_root", "window_days", "automation_paused"]) {
    assert.ok(!keys.includes(kept), kept);
  }
  const reset = apply(start, { kind: "reset", keys: start.settings.map((s) => s.key), at: "all" });
  assert.deepEqual(reset.settings.filter((s) => resettable(s) && differs(s)), []);
  assert.equal(value(reset, "claude_plan"), "team");
  assert.equal(reset.done?.what, `Reset ${keys.length} settings.`);
  assert.deepEqual(apply(reset, { kind: "undo" }).settings, start.settings);
});

test("every state draws, names no key, and draws no card", () => {
  for (const { id } of GENERAL_STATES) {
    const html = page(data(id, { mayEdit: id !== "editor" && id !== "viewer" }));
    const words = html.replace(/<[^>]*>/g, " ");
    for (const { key } of REGISTRY) {
      if (key.includes("_")) assert.ok(!words.includes(key), `${id}: ${key}`);
    }
    assert.ok(!/class="[^"]*\b(card|block)/.test(html), id);
  }
});

test("who may not change reads only", () => {
  const html = page(data("normal", { mayEdit: false }));
  assert.ok(html.includes("Only the owner can change them."));
  assert.ok(!/<(select|input(?![^>]*type="search"))\b/.test(html));
  assert.ok(!/class="(chip|button|link-button)\b/.test(html), "nothing to change");
});

test("saved and undo stand at the setting; a reset warns first and lists what changes", async () => {
  const resets: string[][] = [];
  const settings = generalSample("normal", false);
  const view = mount(element(data("normal", { done: { at: "session_stop_pct", what: "Saved.", before: {} } }),
    { ...ACTIONS, reset: (keys) => resets.push([...keys]) }));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const row = (key: string) => view.root.all().find((node: FakeElement) => node.getAttribute("data-setting") === key)!;
  assert.ok(row("session_stop_pct").textContent.includes("Undo"));
  assert.ok(!row("pacing_idle_min").textContent.includes("Undo"));
  const press = (words: string) => view.root.all().find((node: FakeElement) => node.localName === "button"
    && node.textContent === words)!.dispatch("click");
  press("All back to default");
  await settle();
  assert.equal(resets.length, 0);
  assert.ok(view.text().includes("Stop at this session use: now 92%, default 95%"));
  press("Reset");
  assert.deepEqual(resets[0], toReset(onPage(settings)).map((setting: Setting) => setting.key));
  assert.ok(!resets[0]!.includes("last_mile_hours"));
});

test("a group's name opens it in place, and nothing follows the groups", async () => {
  const view = mount(element(data("normal")));
  const settle = () => new Promise((done) => setTimeout(done, 30));
  const panel = () => view.root.all().find((node: FakeElement) => node.getAttribute("data-group") !== null);
  assert.equal(panel(), undefined);
  view.root.all().find((node: FakeElement) => node.getAttribute("aria-label") === "Using up your week")!.dispatch("click");
  await settle();
  assert.equal(panel()!.getAttribute("data-group"), "sprint");
  assert.ok(panel()!.textContent.includes("When a sprint ends"));
});

test("a setting without a default still says saved and offers undo", () => {
  const html = page(data("normal", { done: { at: "claude_plan", what: "Saved.", before: {} } }));
  assert.ok(html.includes("Undo"));
});

test("an on or off setting is its row's heading: pressed while on, and it sets the other", async () => {
  const set: unknown[] = [];
  const view = mount(element(data("default"), { ...ACTIONS, set: (key, to) => { set.push([key, to]); } }));
  const search = view.root.querySelector("input")!;
  search.value = "open the session on time";
  search.dispatch("input");
  await new Promise((done) => setTimeout(done, 0));
  const buttons = () => view.root.all().find((node: FakeElement) => node.getAttribute("data-setting") === "window_ping")!
    .querySelectorAll("button");
  const row = buttons()[0]!;
  const on = row.getAttribute("aria-pressed") === "true";
  assert.ok(row.textContent.endsWith(on ? "On" : "Off"));
  assert.equal(buttons().length, 1);
  await view.press(row);
  assert.deepEqual(set, [["window_ping", !on]]);
});
