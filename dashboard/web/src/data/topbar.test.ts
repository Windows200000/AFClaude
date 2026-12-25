import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { TopBarResponse } from "../api/types.gen.ts";
import { App } from "../app.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { SCREENS } from "./index.ts";
import { topBarState, UNREAD } from "./topbar.ts";

const NOW = "2027-03-17T12:00:00.000Z";
const BAR: TopBarResponse = {
  paused: false, runner: "working", why: null, for_you: 3, can_pause: true, login_expired_since: null,
  backup_failing_since: null, state_at: NOW,
};
const ok = (value: TopBarResponse) => ({ load: "ok", value }) as const;

test("the endpoint's values are the bar's", () => {
  assert.deepEqual(topBarState(ok(BAR), "owner", NOW), { ready: true, role: "owner", paused: false,
    runner: "working", inboxCount: 3, canPause: true, backupFailing: null });
});

test("a failing backup is told by its age, a problem by its words", () => {
  const state = topBarState(ok({ ...BAR, runner: "problem", why: "signed_out",
    backup_failing_since: "2027-03-15T11:00:00.000Z", login_expired_since: NOW }), "owner", NOW);
  assert.equal(state.backupFailing, "2d");
  assert.equal(state.why, "Claude is signed out, so nothing runs.");
});

test("loading shows no values, a failed read a problem and no values", () => {
  assert.deepEqual([topBarState({ load: "loading" }, "viewer", NOW).ready,
    topBarState({ load: "loading" }, "viewer", NOW).runner], [false, "idle"]);
  const failed = topBarState({ load: "failed", code: "unavailable" }, "viewer", NOW);
  assert.deepEqual([failed.ready, failed.runner, failed.inboxCount, failed.why], [false, "problem", 0, UNREAD]);
});

test("in the app the bar shows the server's values, and pausing says it isn't built yet", async () => {
  const at = browser("/");
  const server = new FakeServer();
  const client = server.client();
  const page = mount(h(App, { env: at.env, screens: SCREENS,
    client: { ...client, api: { ...client.api, topbar: () => Promise.resolve({ ok: true as const, value: BAR }) } } }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  await page.until(() => page.root.querySelectorAll("span").some((s) => s.textContent === "3"));
  const pill = page.root.querySelectorAll("button").find((b) => b.getAttribute("aria-label") === "Pause AFClaude")!;
  await page.press(pill);
  await page.until(() => page.text().includes("isn't built yet. Nothing was changed."));
});
