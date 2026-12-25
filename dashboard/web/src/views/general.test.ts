import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { GENERAL_STATES, generalSample, type GeneralState } from "../preview/generalDemo.ts";
import { REGISTRY } from "../preview/settingsRegistry.ts";
import { MAX_KEYWORDS_SHOWN, MAX_TEXT, mostShown, plain, refsOf, join, unmarked, bare } from "../glossary.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { GeneralSettings, shown, textsOf, type GeneralActions, type GeneralData } from "./general.ts";
import { apply, differs, FAILED, grouped, resettable, toReset, UNADVISED, unadvised,
  type Held, type Setting } from "./generalModel.ts";
import { SETTING_TEXTS } from "./generalTexts.ts";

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
  assert.deepEqual(Object.keys(SETTING_TEXTS).sort(), REGISTRY.map((entry) => entry.key).sort());
  for (const setting of generalSample("unadvised", false)) {
    const meta = textsOf(setting.key);
    assert.ok(!meta.name.includes("_"), meta.name);
    const tip = join([meta.about, `Now: ${shown(setting)}.`]);
    assert.ok(plain(tip).length <= MAX_TEXT, `${setting.key}: ${plain(tip).length} characters`);
    assert.ok(mostShown(refsOf(tip)).count <= MAX_KEYWORDS_SHOWN, setting.key);
    assert.deepEqual(unmarked(bare(meta.about), refsOf(meta.about)), [], setting.key);
  }
});

test("the important settings stand apart; every other one is in exactly one group", () => {
  const { important, groups } = grouped(generalSample("normal", false));
  assert.deepEqual(important.map((setting) => setting.key),
    ["window_days", "reserve_threshold", "last_mile_hours", "automation_paused"]);
  const all = [...important, ...groups.flatMap((group) => group.settings)];
  assert.equal(new Set(all.map((setting) => setting.key)).size, REGISTRY.length);
  assert.equal(all.length, REGISTRY.length);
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
  assert.ok(page(data("unadvised")).includes("Not advised: "));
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

test("every state draws, names no key, and puts no box in a box", () => {
  for (const { id } of GENERAL_STATES) {
    const html = page(data(id, { mayEdit: id !== "editor" && id !== "viewer" }));
    const words = html.replace(/<[^>]*>/g, " ");
    for (const { key } of REGISTRY) {
      if (key.includes("_")) assert.ok(!words.includes(key), `${id}: ${key}`);
    }
    assert.ok(!/class="[^"]*(card|panel|tile)/.test(html), id);
  }
});

test("who may not change reads only", () => {
  const html = page(data("normal", { mayEdit: false }));
  assert.ok(html.includes("Only the owner can change them."));
  assert.ok(!/<(input|select)\b/.test(html));
  assert.ok(!html.includes("<button"), "nothing to press");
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
  press("Reset all settings");
  await settle();
  assert.equal(resets.length, 0);
  assert.ok(view.text().includes("Stop at this session use: now 92%, default 95%"));
  press("Reset");
  assert.deepEqual(resets[0], toReset(settings).map((setting: Setting) => setting.key));
});

test("a setting without a default still says saved and offers undo", () => {
  const html = page(data("normal", { done: { at: "claude_plan", what: "Saved.", before: {} } }));
  assert.ok(html.includes("Undo"));
});
