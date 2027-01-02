import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import type { SettingsResponse } from "../api/types.gen.ts";
import { FIXTURES } from "../preview/fixtures.ts";
import { GeneralSettings, shown, type GeneralActions } from "../views/general.ts";
import { grouped, groupOf, onPage } from "../views/generalModel.ts";
import { board, boardData, generalData, readBoard, screen, settingOf, type BoardRead } from "./settings.ts";

type Item = SettingsResponse["settings"][number];
const item = (key: string, more: Partial<Item> = {}): Item => ({ key, section: "budget", type: "number",
  important: false, doc: "The server's line.", value: 92, default: 95, min: 50, max: 99, choices: null,
  readonly: false, by_you: false, ...more });
/** What decides whether other settings apply (visibility.ts), and what the Sign-in tile reads. */
const CHOICES: readonly Item[] = [
  item("usage_model", { type: "enum", value: "pacing", default: "pacing", min: null, max: null,
    choices: ["pacing", "linear"] }),
  item("auth_sign_in_ways", { type: "enum", value: "all", default: "all", readonly: true }),
  item("auth_oidc_enabled", { type: "boolean", value: false, default: false, readonly: true }),
];
const SENT: SettingsResponse = { settings: [
  item("session_stop_pct", { by_you: true, important: true }),
  item("last_stretch_target_pct", { value: 97, default: 99, min: 90, max: 100 }),
  ...CHOICES,
] };
const ACTIONS: GeneralActions = { set: () => {}, reset: () => {}, undo: () => {}, dismiss: () => {} };
const page = (read: SettingsResponse): string => render(h(GeneralSettings,
  { data: generalData(read, null), actions: ACTIONS, hours: { href: "#", onClick: () => {} } }));

test("both are connected", () => assert.ok(screen !== null && board !== null));

test("what the server sends is the setting; absent bounds and choices are left out", () => {
  const got = settingOf(item("x", { min: null, max: null }));
  assert.deepEqual(["min" in got, "max" in got, "choices" in got, got.byYou, got.doc],
    [false, false, false, false, "The server's line."]);
});

test("Changed by you lists what a person set, not what set-up or AFClaude wrote", () => {
  const html = page(SENT);
  const changed = html.slice(html.indexOf('aria-label="Changed by you"'), html.indexOf('aria-label="Groups"'));
  assert.ok(changed.includes('data-setting="session_stop_pct"'));
  assert.ok(!changed.includes('data-setting="last_stretch_target_pct"'));
});

test("a setting the page has no text, group or control for is shown, with the server's line", () => {
  const added = settingOf(item("brand_new_thing", { type: "shape_of_tomorrow", value: { a: 1 }, default: {},
    by_you: true }));
  assert.equal(groupOf(added), "other");
  assert.equal(shown(added), '{"a":1}');
  assert.equal(grouped(onPage([added, ...SENT.settings.map(settingOf)])).at(-1)!.id, "other");
  assert.ok(page({ settings: [...SENT.settings, item("brand_new_thing")] }).includes('aria-label="Other"'));
});

const READ: BoardRead = {
  projects: FIXTURES.projects, account: FIXTURES.account_overview, passkeys: FIXTURES.account_passkeys.passkeys,
  history: { next_before: null, stopped: false, items: [
    { id: 3, at: "2027-01-01T11:00:00.000Z", actor: { kind: "person", name: "Sam" },
      project: { id: 1, name: "Balcony", color: "#19838f", highlighted: false }, say: "Something changed", before: null, after: null, secret: false },
    { id: 2, at: "2027-01-01T10:00:00.000Z", actor: { kind: "app", name: "AFClaude" },
      project: null, say: "Something changed", before: null, after: null, secret: false },
    { id: 1, at: "2026-12-31T10:00:00.000Z", actor: { kind: "app", name: "AFClaude" },
      project: null, say: "Something changed", before: null, after: null, secret: false }] },
  settings: SENT,
  server: FIXTURES.server,
  prompts: null,
  hours: null,
  people: { you: 1, projects: [{ id: 1, name: "Balcony", color: "#19838f", highlighted: false }], people: [
    { id: 2, name: "Kim", owner: false, owner_group: null, version: 0,
      grants: [{ project: 1, role: "viewer", group: null }] },
    { id: 1, name: "Sam", owner: true, owner_group: null, version: 0, grants: [] }] },
};
const NOW = "2027-01-01T12:00:00.000Z";

test("each tile shows what its page reads; today is the reader's", () => {
  const data = boardData(READ, "owner", NOW, "UTC");
  assert.deepEqual(data.colors, ["#19838f"]);
  assert.deepEqual(data.audit, { colors: ["#19838f", null], state: "2 today" });
  assert.deepEqual(data.general, { changed: [true], state: "1 changed" });
  assert.deepEqual(data.signin, { open: [true, true, false], state: "Every way" });
  assert.equal(data.account!.good.length > 2, true);
  assert.deepEqual(data.people, [{ name: "Sam", patches: [{ color: null, looks: false }] },
    { name: "Kim", patches: [{ color: "#19838f", looks: true }] }]);
  assert.equal(boardData({ ...READ, history: { ...READ.history, next_before: 1, items: READ.history.items.slice(0, 2) } },
    "owner", NOW, "UTC").audit!.state, "2+ today");
});

test("the Prompts tile draws the changed texts first, an owner's change hidden from the reader included", () => {
  const [one] = FIXTURES.prompts.prompts;
  const text = (more: Partial<typeof one>) => ({ ...one!, override: null, replaced: false, ...more });
  const tile = (...prompts: ReturnType<typeof text>[]) =>
    boardData({ ...READ, prompts: { ...FIXTURES.prompts, prompts } }, "manager", NOW, "UTC").prompts;
  assert.deepEqual(tile(text({}), text({ replaced: true })), { changed: [true, false], state: "1 changed" });
  assert.deepEqual(tile(text({})), { changed: [false], state: "None changed" });
  assert.equal("prompts" in boardData(READ, "viewer", NOW, "UTC"), false);
});

test("without an owner's tiles the settings are neither read nor shown", async () => {
  const asked: string[] = [];
  const api = new Proxy({}, { get: (_, name: string) => async () => {
    asked.push(name);
    return { ok: true, value: FIXTURES[name as keyof typeof FIXTURES] };
  } }) as Parameters<typeof readBoard>[0];
  const read = await readBoard(api, ["colors", "account", "audit"]);
  assert.ok(read.ok && !asked.includes("settings") && !asked.includes("people"));
  const data = boardData(read.value, "viewer", NOW, "UTC");
  assert.deepEqual(["general" in data, "signin" in data], [false, false]);
  await readBoard(api, ["general"]);
  assert.ok(asked.includes("settings"));
});

test("the Hours tile draws the week's sessions and the next start in the run hours' zone", async () => {
  const off = { mon: null, tue: null, wed: null, thu: null, fri: null, sat: null, sun: null };
  const hours: NonNullable<BoardRead["hours"]> = { ...FIXTURES.hours, zone: "UTC", paused: false, off_page: [],
    week: { ...off, mon: { start: 23 * 60, n: 2 }, fri: { start: 23 * 60 + 30, n: 1 } } };
  // 1.1.2027 is a Friday
  const tile = (more: Partial<typeof hours> = {}, now = NOW) =>
    boardData({ ...READ, hours: { ...hours, ...more } }, "owner", now, "UTC").window;
  assert.equal(tile()!.state, "today 23:30");
  assert.equal(tile({}, "2027-01-03T12:00:00.000Z")!.state, "tomorrow 23");
  assert.deepEqual(tile()!.days.map((day) => day.length), [2, 0, 0, 0, 1, 0, 0]);
  assert.equal(tile({ week: off })!.state, "Off");
  assert.equal(tile({ paused: true })!.state, "Paused");
  assert.equal(tile({ off_page: [{ day: "mon", start: "01:15", n: 1 }] }), undefined);
  const asked: string[] = [];
  const api = new Proxy({}, { get: (_, name: string) => async () => {
    asked.push(name);
    return { ok: true, value: FIXTURES[name as keyof typeof FIXTURES] };
  } }) as Parameters<typeof readBoard>[0];
  await readBoard(api, ["colors"]);
  assert.ok(!asked.includes("hours"));
  const read = await readBoard(api, ["window"]);
  assert.ok(read.ok && asked.includes("hours") && "window" in boardData(read.value, "owner", NOW, "UTC"));
});
