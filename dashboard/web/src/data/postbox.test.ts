import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { Client } from "../api/client.ts";
import type { PostEntryOut, PostboxResponse } from "../api/types.gen.ts";
import { App } from "../app.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { SCREENS } from "./index.ts";
import { postboxShows, postEntry, readPostbox, READING, UNREAD } from "./postbox.ts";

const ENTRY: PostEntryOut = { id: 7, who: "Sam", what: "changed", project: 1, at: "2027-03-17T10:00:00.000Z",
  title: "Use clay pots", change: { before: "clay", after: "glazed clay" }, answer: null };
const PROJECT = { id: 1, name: "Balcony", color: "#19838f", highlighted: false };

test("an entry is the view's, without what the server left empty", () => {
  assert.deepEqual(postEntry(ENTRY), { id: "7", who: "Sam", what: "changed", project: "1",
    at: ENTRY.at, title: "Use clay pots", change: { before: "clay", after: "glazed clay" } });
  assert.deepEqual(postEntry({ ...ENTRY, what: "answered", project: null, change: null, answer: "Yes" }),
    { id: "7", who: "Sam", what: "answered", project: null, at: ENTRY.at, title: "Use clay pots", answer: "Yes" });
});

test("loading and a failed read say so, never that nothing is new", () => {
  assert.deepEqual([postboxShows({ load: "loading" }, new Set(), false).line,
    postboxShows({ load: "failed", code: "unavailable" }, new Set(), false).line], [READING, UNREAD]);
  const ok = { load: "ok", value: { items: [ENTRY], projects: [PROJECT] } } as const;
  assert.equal(postboxShows(ok, new Set(), false).line, undefined);
  assert.deepEqual(postboxShows(ok, new Set(["7"]), false).entries, []);
});

test("a read takes every page", async () => {
  const page = (items: PostEntryOut[], next_before: number | null): PostboxResponse =>
    ({ items, next_before, projects: [PROJECT] });
  const api = { postbox: (_body: null, params: { before: number | null }) => Promise.resolve({ ok: true as const,
    value: params.before === null ? page([ENTRY], 7) : page([{ ...ENTRY, id: 3 }], null) }) };
  const got = await readPostbox(api as unknown as Client["api"]);
  assert.ok(got.ok);
  assert.deepEqual(got.value.items.map((item) => item.id), [7, 3]);
});

test("in the app the badge counts the entries, and a dismissed one is written", async () => {
  const at = browser("/");
  const server = new FakeServer();
  const client = server.client();
  const put: number[] = [];
  const page = mount(h(App, { env: at.env, screens: SCREENS, client: { ...client, api: { ...client.api,
    postbox: () => Promise.resolve({ ok: true as const, value: { items: [ENTRY], next_before: null,
      projects: [PROJECT] } }),
    postbox_put_away: (body: { id: number }) => {
      put.push(body.id);
      return Promise.resolve({ ok: true as const, value: body });
    } } } }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  const opener = () => page.root.querySelectorAll("button")
    .find((b) => b.getAttribute("aria-label")?.startsWith("Postbox:") ?? false);
  await page.until(() => opener()?.getAttribute("aria-label") === "Postbox: 1 new from others");
  await page.press(opener()!);
  await page.until(() => page.text().includes("Use clay pots"));
  await page.press(page.root.querySelectorAll("button")
    .find((b) => b.getAttribute("aria-label") === "Dismiss: Use clay pots")!);
  await page.until(() => opener()?.getAttribute("aria-label") === "Postbox: 0 new from others");
  assert.deepEqual(put, [7]);
});
