import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { Client } from "../api/client.ts";
import type { ColorsResponse } from "../api/types.gen.ts";
import { App } from "../app.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { browser, mount } from "../testing/mount.ts";
import { ColorsStore, colorsOf, NOT_SAVED } from "./colors.ts";

const READ: ColorsResponse = { projects: [{ id: 3, name: "Garden planner", color: "#19838f", default_color: "#19838f",
  highlighted: false, can_write: true }], meanings: [{ id: "done", color: "#112233" }], checks: null, version: 4,
  mine: { own_colors: true, meanings: [], projects: [{ id: 3, color: "#445566" }], checks: ["mono"], ask: [3],
    guide_done: false } };

/** A server of the two writes: each answer in `answers`, then all well; what was sent, in order. */
function server(answers: object[] = [], read: ColorsResponse = READ) {
  const sent: unknown[] = [];
  let version = read.version;
  const api = {
    colors: async () => ({ ok: true, value: { ...read, version } }),
    colors_share: async (body: { version: number }) => {
      sent.push(body);
      return answers.shift() ?? { ok: true, value: { version: ++version } };
    },
    preference: async (body: unknown) => {
      sent.push(body);
      return answers.shift() ?? { ok: true, value: { id: 1 } };
    },
  };
  return { sent, client: { api } as unknown as Client, move: () => ++version };
}

test("what is read: one's own beside the ones for everyone; the guide and the popup as the visit began", async () => {
  const colors = colorsOf(READ);
  assert.deepEqual([colors.onlyMe, colors.shared, colors.own.projects, colors.own.checks, colors.checks.length],
    [true, { done: "#112233" }, { "3": "#445566" }, ["mono"], 8]);
  const store = new ColorsStore(server().client, () => undefined);
  await store.load();
  assert.deepEqual([store.welcome, store.state?.ask], [true, ["3"]]);
  store.asked("3");
  await store.load();
  assert.deepEqual(store.state?.ask, []);
});

test("each change is written, and each write for everyone names the version the one before left", async () => {
  const fake = server();
  const store = new ColorsStore(fake.client, () => undefined);
  await store.load();
  const colors = store.state!.colors;
  void store.change({ ...colors, shared: {} }, "owner");
  void store.change({ ...store.state!.colors, own: { ...colors.own, projects: {} } }, "owner");
  await store.shareProject("3", "#000000");
  await store.shareProject("3", "#19838f");
  assert.deepEqual(fake.sent, [
    { version: 4, projects: [], meanings: [{ id: "done", color: null }], checks: null },
    { key: "color:project:3", value: "shared" },
    { version: 5, projects: [{ id: 3, color: "#000000" }], meanings: [], checks: null },
    { version: 6, projects: [{ id: 3, color: null }], meanings: [], checks: null },
  ]);
});

test("what everyone sees is written by an owner alone", async () => {
  const fake = server();
  const store = new ColorsStore(fake.client, () => undefined);
  await store.load();
  await store.change({ ...store.state!.colors, shared: {} }, "editor");
  assert.deepEqual(fake.sent, []);
});

test("changed by someone else meanwhile: said, the choice stays, and choosing again saves it", async () => {
  const fake = server([{ ok: false, code: "conflict", status: 409, message: "Someone else changed them.", details: null }]);
  const store = new ColorsStore(fake.client, () => undefined);
  await store.load();
  fake.move();
  await store.shareProject("3", "#000000");
  assert.equal(store.state!.projects[0]!.color, "#000000");
  assert.ok(store.state!.said !== null);
  await store.shareProject("3", "#000000");
  assert.equal((fake.sent[1] as { version: number }).version, 5);
  assert.equal(store.state!.said, null);
});

test("a write that failed is said and stays on the screen", async () => {
  const store = new ColorsStore(server([{ ok: false, code: "internal", status: 500, message: "x", details: null }])
    .client, () => undefined);
  await store.load();
  await store.change({ ...store.state!.colors, onlyMe: false }, "owner");
  assert.deepEqual([store.state!.said, store.state!.colors.onlyMe], [NOT_SAVED, false]);
});

async function signedIn(guided: boolean) {
  const fake = new FakeServer();
  fake.guided = guided;
  const at = browser("/login");
  const page = mount(h(App, { env: at.env, client: fake.client() }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  await page.until(() => !page.text().includes("Enter your code") && !page.text().includes("Loading"));
  return page;
}

test("in the app: the guide's screen comes until the guide was finished, and never after", async () => {
  assert.match((await signedIn(false)).text(), /What's next\?/);
  assert.doesNotMatch((await signedIn(true)).text(), /What's next\?/);
});
