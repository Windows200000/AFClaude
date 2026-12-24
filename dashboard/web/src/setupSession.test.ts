// The setup link's page over a faked server: what each kind of link shows, and the way through it.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "./app.ts";
import type { NavigationEnv } from "./router.ts";
import { mount } from "./testing/mount.ts";
import type { CredentialSource } from "./auth/webauthn.ts";
import { FakeAuthenticator } from "./testing/passkeys.ts";
import { FakeServer, LINK, refused, TOO_LONG, TOTP } from "./testing/server.ts";

/** The made-up server's rule for a new one is the real one's: at least 12 characters. */
const LONG = "a made up password";

/** An address bar on /setup with a fragment; `paste` puts another link into the open page. */
function open(fragment: string, server = new FakeServer(), credentials: CredentialSource | null = null) {
  let path = "/setup";
  let hash = fragment;
  let changed = (): void => {};
  const env: NavigationEnv = {
    pathname: () => path,
    pushState: (next) => { path = next; },
    replaceState: (next) => { path = next; },
    onPopState: () => () => {},
    takeFragment: () => {
      const taken = hash;
      hash = "";
      return taken;
    },
    onFragment: (listener) => {
      changed = listener;
      return () => {};
    },
  };
  const page = mount(h(App, { env, client: server.client(), credentials }));
  const shows = (text: string): Promise<void> => page.until(() => page.text().includes(text));
  return {
    server,
    page,
    shows,
    path: () => path,
    hash: () => hash,
    paste: (next: string) => {
      hash = next;
      changed();
    },
  };
}

test("a good link: checked first, then name and password, the app's code, the recovery codes, the sign-in", async () => {
  const { server, page, shows, path, hash } = open(LINK);
  await shows("Step 1 of 3");
  assert.equal(hash(), "", "the token is off the address");
  assert.deepEqual(server.calls, ["GET /api/v1/me", "POST /api/v1/setup/check"]);
  assert.ok(!page.text().includes(LINK));
  await page.send({ username: "alex", password: LONG });
  await shows("Step 2 of 3");
  assert.ok(page.text().includes("ABCD EFGH JKMN PQRS"), page.text());
  await page.send({ code: "000000" });
  await page.until(() => page.alert() !== undefined);
  await page.send({ code: TOTP });
  await shows("AAAA-BBBB-CCCC-DDDD");
  assert.ok(!page.text().includes("ABCD EFGH"), "the seed is gone");
  const saved = page.field("saved");
  saved.checked = true;
  saved.dispatch("change");
  await page.until(() => page.button("Done").getAttribute("disabled") === null);
  await page.press(page.button("Done"));
  await shows("Sign in");
  await shows("Password");
  assert.equal(path(), "/login");
  assert.ok(!page.text().includes("AAAA-BBBB"));
});

test("a reset link keeps its account's name, and a refused password is explained", async () => {
  const server = new FakeServer();
  server.owned = true;
  server.link = { state: "open", kind: "reset", username: "sam" };
  const { page, shows } = open(LINK, server);
  await shows("New sign-in");
  await page.send({ password: "short" });
  await shows("The password needs at least 12 characters.");
  await page.send({ password: LONG.repeat(20) });
  await shows(TOO_LONG);
  await page.send({ password: LONG });
  await shows("Step 2 of 3");
  const begin = server.bodies.at(-1) as Record<string, unknown>;
  assert.equal(begin["username"], null);
});

test("expired, unknown, already set up and no link at all", async () => {
  const expired = new FakeServer();
  expired.link = { state: "expired", kind: "first_owner", username: null };
  await open(LINK, expired).shows("This link has expired");

  const unknown = open("something else");
  await unknown.shows("This link no longer works");
  assert.equal(unknown.server.count("POST /api/v1/setup/check"), 1);

  const done = new FakeServer();
  done.owned = true;
  done.link = null;
  const closed = open(LINK, done);
  await closed.shows("AFClaude is already set up");
  assert.ok(closed.page.text().includes("This link no longer works"));
  await closed.page.press(closed.page.button("Sign in"));
  await closed.shows("Password");
  assert.equal(closed.path(), "/login");

  const bare = open("", done);
  await bare.shows("Sign in to use it.");
  assert.equal(bare.server.count("POST /api/v1/setup/check"), 1, "no token, nothing to check");

  const none = open("");
  await none.shows("Open the whole setup link");
});

test("too many tries and no server: said as such, and tried again", async () => {
  const server = new FakeServer();
  server.override.set("/api/v1/setup/check", refused(429, "rate_limited", "no", { retry_after_s: 90 }));
  const { page, shows } = open(LINK, server);
  await shows("Too many tries. Try again in 2 minutes.");
  server.override.set("/api/v1/setup/check", "offline");
  await page.press(page.button("Try again"));
  await shows("Can't reach AFClaude.");
  server.override.clear();
  await page.press(page.button("Try again"));
  await shows("Step 1 of 3");
});

test("someone signed in is asked to sign out first", async () => {
  const server = new FakeServer();
  server.who = { kind: "in" };
  // the cookie's token isn't known to this page yet
  const { page, shows } = open(LINK, server);
  await shows("Sign out first");
  assert.equal(server.count("POST /api/v1/setup/check"), 0);
  server.who = { kind: "none" };
  await page.press(page.button("Sign out"));
  await shows("Step 1 of 3");
});

test("a session that ran out, a setup that ran out and a link that died in between", async () => {
  const { server, page, shows } = open(LINK);
  await shows("Step 1 of 3");
  server.expire();
  await page.send({ username: "alex", password: LONG });
  await shows("Step 2 of 3");
  server.begun = false;
  await page.send({ code: TOTP });
  await shows("This setup has run out: start over.");
  server.link = null;
  await page.send({ username: "alex", password: LONG });
  await shows("This link no longer works");
});

test("another link put into the open page is checked in its place", async () => {
  const { server, shows, paste, hash } = open("something else");
  await shows("This link no longer works");
  paste(LINK);
  await shows("Step 1 of 3");
  assert.equal(hash(), "");
  assert.equal(server.count("POST /api/v1/setup/check"), 2);
});

/** At the second step, the app's code still to be typed. */
async function appStep() {
  const made = open(LINK);
  await made.shows("Step 1 of 3");
  await made.page.send({ username: "alex", password: LONG });
  await made.shows("Step 2 of 3");
  return made;
}

test("the answer with the recovery codes is lost on the way: sending the code again gets them", async () => {
  const { server, page, shows } = await appStep();
  server.override.set("/api/v1/setup/confirm", "lost");
  await page.send({ code: TOTP });
  await shows("Can't reach AFClaude.");
  assert.ok(server.owned, "the account is written");
  server.override.clear();
  await page.send({ code: TOTP });
  await shows("AAAA-BBBB-CCCC-DDDD");
});

test("the recovery codes are shown whatever else was pressed meanwhile, and another link doesn't take them away", async () => {
  const { server, page, shows, paste, hash } = await appStep();
  const sent = page.send({ code: TOTP });
  await page.press(page.button("Start over"));
  await sent;
  await shows("AAAA-BBBB-CCCC-DDDD");
  const calls = server.calls.length;
  paste(LINK);
  await new Promise((done) => setTimeout(done, 5));
  assert.ok(page.text().includes("AAAA-BBBB-CCCC-DDDD"), page.text());
  assert.equal(server.calls.length, calls);
  assert.equal(hash(), "", "still taken off the address");
});

test("a passkey is offered first, with the note on its kinds; a hardware one finishes the setup", async () => {
  const key = new FakeAuthenticator();
  const { server, page, shows, path } = open(LINK, new FakeServer(), key);
  await shows("Save a passkey");
  assert.ok(page.text().includes("On a phone or a security key?"), page.text());
  assert.ok(!page.text().includes("Step 1 of 3"));
  await page.send({ username: "alex" });
  await shows("Your passkey is saved");
  assert.equal(key.asked.length, 1);
  assert.equal(server.count("POST /api/v1/setup/passkey/finish"), 1);
  await page.press(page.button("Sign in"));
  await shows("Password");
  assert.equal(path(), "/login");
});

test("a synced passkey is warned about, and is kept only with the app's code", async () => {
  const server = new FakeServer();
  server.passkeyKind = "synced";
  const { page, shows } = open(LINK, server, new FakeAuthenticator());
  await shows("Save a passkey");
  await page.send({ username: "alex" });
  await shows("This passkey can be copied");
  assert.ok(page.text().includes("made-up synced warning"));
  await page.press(page.button("Use it anyway"));
  await page.until(() => !page.text().includes("This passkey can be copied"));
  await page.send({ code: "000000" });
  await page.until(() => page.alert() !== undefined);
  await page.send({ code: TOTP });
  await shows("AAAA-BBBB-CCCC-DDDD");
  assert.equal(server.count("POST /api/v1/setup/passkey/confirm"), 2);
  assert.equal(server.count("POST /api/v1/setup/confirm"), 0);
});

test("a synced passkey that isn't wanted goes back to the start", async () => {
  const server = new FakeServer();
  server.passkeyKind = "synced";
  const { page, shows } = open(LINK, server, new FakeAuthenticator());
  await shows("Save a passkey");
  await page.send({ username: "alex" });
  await shows("This passkey can be copied");
  await page.press(page.button("Start over"));
  await page.until(() => !page.text().includes("This passkey can be copied"));
  await shows("Save a passkey");
});

test("choosing the password while the browser asks ends its request", async () => {
  const key = new FakeAuthenticator();
  key.hold = true;
  const { server, page, shows } = open(LINK, new FakeServer(), key);
  await shows("Save a passkey");
  await page.send({ username: "alex" });
  await page.until(() => key.asked.length === 1);
  await page.press(page.button("Use a password instead"));
  await shows("Step 1 of 3");
  assert.equal(key.aborted, 1);
  assert.equal(page.alert(), undefined);
  assert.equal(server.count("POST /api/v1/setup/passkey/finish"), 0);
  key.hold = false;
  await page.press(page.button("Use a passkey instead"));
  await page.send({ username: "alex" });
  await shows("Your passkey is saved");
});

test("a cancelled or already registered passkey is said, and the password still works", async () => {
  const key = new FakeAuthenticator();
  key.refuse = "NotAllowedError";
  const { server, page, shows } = open(LINK, new FakeServer(), key);
  await shows("Save a passkey");
  await page.send({ username: "alex" });
  await shows("was cancelled or took too long");
  key.refuse = "InvalidStateError";
  await page.send({ username: "alex" });
  await shows("already holds a passkey");
  assert.equal(server.count("POST /api/v1/setup/passkey/finish"), 0);
  await page.press(page.button("Use a password instead"));
  await shows("Step 1 of 3");
  await page.press(page.button("Use a passkey instead"));
  await shows("Save a passkey");
  await page.press(page.button("Use a password instead"));
  await page.send({ username: "alex", password: LONG });
  await shows("Step 2 of 3");
});

test("the answer to finishing is lost: a written account is offered the sign-in, an unwritten one starts over",
  async () => {
    const server = new FakeServer();
    server.override.set("/api/v1/setup/passkey/finish", "lost");
    const written = open(LINK, server, new FakeAuthenticator());
    await written.shows("Save a passkey");
    await written.page.send({ username: "alex" });
    await written.shows("Try signing in");
    await written.page.press(written.page.button("Sign in"));
    await written.shows("Password");

    const away = new FakeServer();
    away.override.set("/api/v1/setup/passkey/finish", "offline");
    const unsent = open(LINK, away, new FakeAuthenticator());
    await unsent.shows("Save a passkey");
    await unsent.page.send({ username: "alex" });
    await unsent.page.until(() => away.count("POST /api/v1/setup/check") === 2);
    await unsent.shows("Save a passkey");
    assert.ok(unsent.page.alert() !== undefined, unsent.page.text());
  });
