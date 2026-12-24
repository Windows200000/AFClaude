// The real app over a faked server: which screen each address gets, and the way in and out.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "./app.ts";
import type { NavigationEnv } from "./router.ts";
import { mount } from "./testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "./testing/server.ts";

function browser(start: string): { readonly env: NavigationEnv; path: () => string } {
  let path = start;
  return {
    env: {
      pathname: () => path,
      pushState: (next) => { path = next; },
      replaceState: (next) => { path = next; },
      onPopState: () => () => {},
    },
    path: () => path,
  };
}

function open(start: string, server = new FakeServer()) {
  const at = browser(start);
  const page = mount(h(App, { env: at.env, client: server.client() }));
  return { server, page, path: at.path };
}

async function signIn(page: ReturnType<typeof open>["page"]): Promise<void> {
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
}

test("signing in from its address opens the app; signing out goes back there", async () => {
  const { server, page, path } = open("/login");
  assert.ok(page.text().includes("Loading"));
  await signIn(page);
  await page.until(() => path() === "/");
  assert.ok(!page.text().includes("Enter your code"));
  const link = (to: string) => {
    const found = page.root.querySelectorAll("a").find((a) => a.getAttribute("href") === to);
    assert.ok(found !== undefined, page.text());
    return found;
  };
  await page.press(link("/settings"));
  await page.press(link("/account"));
  await page.press(page.button("Sign out"));
  await page.until(() => page.text().includes("Password") && path() === "/login");
  assert.equal(server.who.kind, "pre");
  // and in again, from the sign-in's address
  await signIn(page);
  await page.until(() => path() === "/");
});

test("a page opened signed out asks for the sign-in and then shows that page", async () => {
  const { page, path } = open("/account");
  await signIn(page);
  await page.until(() => page.text().includes("Sign out"));
  assert.equal(path(), "/account");
});

test("no role yet: only that, and the way out", async () => {
  const server = new FakeServer();
  server.user = { id: 2, role: null, name: "kim", time_zone_set: false, time_zone_moves_run_hours: false };
  const { page } = open("/", server);
  await signIn(page);
  await page.until(() => page.text().includes("No access yet"));
  await page.press(page.button("Sign out"));
  await page.until(() => page.text().includes("Password"));
});

test("a server that can't be reached: said, and tried again", async () => {
  const server = new FakeServer();
  server.override.set("/api/v1/me", "offline");
  const { page } = open("/", server);
  await page.until(() => page.alert() !== undefined);
  assert.equal(page.alert()?.textContent, "Can't reach AFClaude. Try again.");
  server.override.clear();
  await page.press(page.button("Try again"));
  await page.until(() => page.text().includes("Password"));
});


test("a person without a time zone is asked once, the browser's offered first (D-148)", async () => {
  const server = new FakeServer();
  server.user = { ...server.user, time_zone_set: false, time_zone_moves_run_hours: true };
  server.time_zone = "Pacific/Auckland";
  const { page } = open("/login", server);
  await signIn(page);
  await page.until(() => page.text().includes("Your time zone"));
  assert.ok(page.text().includes("The run hours use it too."));
  server.override.set("/api/v1/account/time-zone", "offline");
  await page.press(page.button("Save"));
  await page.until(() => page.text().includes("Can't reach AFClaude."));
  server.override.clear();
  await page.press(page.button("Save"));
  await page.until(() => !page.text().includes("Your time zone"));
  assert.deepEqual(server.bodies[server.calls.lastIndexOf("POST /api/v1/account/time-zone")],
    { time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone });
});

test("keeping the zone in use saves that one", async () => {
  const server = new FakeServer();
  server.user = { ...server.user, time_zone_set: false };      // a later owner: the display only
  server.time_zone = "Pacific/Auckland";
  const { page } = open("/login", server);
  await signIn(page);
  await page.until(() => page.text().includes("Your time zone"));
  assert.ok(!page.text().includes("The run hours use it too."));
  await page.press(page.button("Keep Pacific/Auckland"));
  await page.until(() => !page.text().includes("Your time zone"));
  assert.equal(server.time_zone, "Pacific/Auckland");
  assert.equal(server.count("POST /api/v1/account/time-zone"), 1);
});

test("someone else signed in meanwhile in another tab: their time zone isn't set by this page", async () => {
  const server = new FakeServer();
  server.signInElsewhere({ ...server.user, time_zone_set: false });
  const { page } = open("/", server);
  await page.until(() => page.text().includes("Your time zone"));
  server.signInElsewhere({ id: 2, role: "owner", name: "kim", time_zone_set: false, time_zone_moves_run_hours: true });
  await page.press(page.button("Save"));
  await page.until(() => page.text().includes("The run hours use it too."));     // now asked as kim
  assert.equal(server.user.time_zone_set, false);
  assert.equal(server.time_zone, "Europe/Berlin");
});
