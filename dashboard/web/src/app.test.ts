// The real app over a faked server: which screen each address gets, and the way in and out.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "./app.ts";
import { browser, mount } from "./testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "./testing/server.ts";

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

const NOBODY = { id: 2, role: null, name: "kim", time_zone_set: false, time_zone_moves_run_hours: false };
/** What the server gives someone without a role (routes.py: "signed_in"), and the sign-in's own calls. */
const SIGNED_IN = ["/api/v1/me", "/api/v1/auth/oidc", "/api/v1/account", "/api/v1/account/passkeys"];

test("no role: the app's frame with an empty Home, the own account, and nothing that is refused (D-622)", async () => {
  const server = new FakeServer();
  server.user = NOBODY;
  const { page, path } = open("/", server);
  await signIn(page);
  await page.until(() => page.text().includes("You're signed in. An owner has to give you access."));
  const links = () => page.root.querySelectorAll("a").map((a) => a.getAttribute("href"));
  assert.deepEqual([...new Set(links())].sort(), ["/", "/settings"]);
  assert.ok(!page.text().includes("Your time zone"));
  // no On/Paused and no postbox
  assert.ok(page.root.querySelectorAll("button").every((b) => !/Pause|Resume|Postbox|Inbox/i.test(b.getAttribute("aria-label") ?? "")));
  assert.equal(page.root.querySelectorAll("textarea").length, 0);
  assert.ok(!page.text().includes("New "));
  const link = (to: string) => page.root.querySelectorAll("a").find((a) => a.getAttribute("href") === to)!;
  // the shell listens for moves once its effects have run
  await new Promise((done) => setTimeout(done, 100));
  await page.press(link("/settings"));
  await page.until(() => page.root.querySelectorAll("a").some((a) => a.getAttribute("href") === "/account"));
  await page.press(link("/account"));
  await page.until(() => page.text().includes("kim") && page.text().includes("No access"));
  assert.deepEqual([...new Set(links())].sort(), ["/", "/account", "/settings"]);
  assert.deepEqual(server.calls.filter((call) => call.startsWith("GET ")
    && !SIGNED_IN.includes(call.slice(4).split("?")[0]!)), []);
  await page.press(page.button("Sign out"));
  await page.until(() => page.text().includes("Password") && path() === "/login");
});

test("no role: another page's address says that there is no such page, and asks for nothing", async () => {
  const server = new FakeServer();
  server.user = NOBODY;
  const { page } = open("/queue", server);
  await signIn(page);
  await page.until(() => page.text().includes("No such page."));
  assert.deepEqual(server.calls.filter((call) => call.startsWith("GET ") && !["GET /api/v1/me", "GET /api/v1/auth/oidc"].includes(call)), []);
});

test("once an owner gave a role, the next load shows the app", async () => {
  const server = new FakeServer();
  server.user = NOBODY;
  const first = open("/", server);
  await signIn(first.page);
  await first.page.until(() => first.page.text().includes("An owner has to give you access."));
  server.user = { ...NOBODY, role: "viewer", time_zone_set: true };
  const { page } = open("/", server);
  await page.until(() => page.root.querySelectorAll("a").some((a) => a.getAttribute("href") === "/queue"));
  assert.ok(!page.text().includes("An owner has to give you access."));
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
