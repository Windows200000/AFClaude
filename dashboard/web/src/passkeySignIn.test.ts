// Signing in with a passkey or an outside provider (docs/phase6b_plan.md §3.11), against the faked
// server and a made-up authenticator.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "./app.ts";
import { providerRefusal, SignInSession, type SessionState } from "./session.ts";
import { browser, mount } from "./testing/mount.ts";
import { FakeAuthenticator } from "./testing/passkeys.ts";
import { FakeServer, PASSWORD, refused } from "./testing/server.ts";

const LOGIN_BEGIN = "/api/v1/auth/passkeys/login/begin";
const LOGIN_FINISH = "/api/v1/auth/passkeys/login/finish";
const FACTOR_FINISH = "/api/v1/auth/passkeys/factor/finish";

async function start(server = new FakeServer(), authenticator = new FakeAuthenticator()) {
  const session = new SignInSession(server.client(), undefined, { credentials: authenticator });
  await session.load();
  return { server, session, authenticator };
}

function at<S extends SessionState["step"]>(session: SignInSession, step: S): Extract<SessionState, { step: S }> {
  const state = session.state;
  assert.equal(state.step, step, JSON.stringify(state));
  return state as Extract<SessionState, { step: S }>;
}

const message = (session: SignInSession): string => {
  const error = at(session, "password").error;
  return error?.kind === "refused" ? error.message : String(error?.kind);
};

test("a hardware passkey signs in at once", async () => {
  const { server, session } = await start();
  await session.signInWithPasskey();
  at(session, "signed_in");
  const sent = server.bodies[server.calls.indexOf(`POST ${LOGIN_FINISH}`)] as Record<string, unknown>;
  assert.equal(sent["remember_device"], false);
  assert.equal((sent["credential"] as Record<string, unknown>)["id"], "BwgJ");
});

test("a synced passkey still asks for a code", async () => {
  const server = new FakeServer();
  server.passkeyKind = "synced";
  const { session } = await start(server);
  await session.signInWithPasskey();
  assert.equal(at(session, "code").passkey, false);
});

test("cancelled or timed out: said, and nothing is sent", async () => {
  const { server, session, authenticator } = await start();
  authenticator.refuse = "NotAllowedError";
  await session.signInWithPasskey();
  assert.match(message(session), /cancelled or took too long/);
  assert.equal(server.count(`POST ${LOGIN_FINISH}`), 0);
});

test("the server's refusal is said in its words; no connection is not", async () => {
  const { server, session } = await start();
  server.override.set(LOGIN_FINISH, refused(401, "unauthenticated", "that passkey is switched off"));
  await session.signInWithPasskey();
  assert.equal(message(session), "that passkey is switched off");
  server.override.set(LOGIN_BEGIN, "offline");
  await session.signInWithPasskey();
  assert.equal(message(session), "away");
});

test("while the browser asks, a second press adds nothing and the password still signs in", async () => {
  const { server, session, authenticator } = await start();
  authenticator.hold = true;
  const waiting = session.signInWithPasskey();
  while (at(session, "password").asking !== true) await new Promise((next) => setTimeout(next));
  assert.equal(at(session, "password").busy, false);
  await session.signInWithPasskey();
  assert.equal(authenticator.challenged.length, 1);
  await session.signIn("alex", PASSWORD);
  await waiting;
  assert.equal(authenticator.aborted, 1);
  // the ended request said nothing over the step that came next
  assert.equal(at(session, "code").error, null);
  assert.equal(server.count(`POST ${LOGIN_FINISH}`), 0);
});

test("starting over ends the second step's passkey request", async () => {
  const server = new FakeServer();
  server.owed = [];
  server.otherPasskey = true;
  const { session, authenticator } = await start(server);
  await session.signIn("alex", PASSWORD);
  authenticator.hold = true;
  const waiting = session.passkeyFactor(false);
  while (at(session, "code").asking !== true) await new Promise((next) => setTimeout(next));
  await session.load();
  await waiting;
  assert.equal(authenticator.aborted, 1);
  assert.equal(at(session, "password").error, null);
});

test("without passkey support nothing is asked", async () => {
  const server = new FakeServer();
  const session = new SignInSession(server.client());
  await session.load();
  assert.equal(session.passkeys, false);
  await session.signInWithPasskey();
  assert.equal(server.count(`POST ${LOGIN_BEGIN}`), 0);
});

test("after the password another passkey may stand in for a code, even as the only way", async () => {
  const server = new FakeServer();
  server.owed = [];
  server.otherPasskey = true;
  const { session } = await start(server);
  await session.signIn("alex", PASSWORD);
  assert.equal(at(session, "code").passkey, true);
  await session.passkeyFactor(true);
  at(session, "signed_in");
  const sent = server.bodies[server.calls.indexOf(`POST ${FACTOR_FINISH}`)] as Record<string, unknown>;
  assert.equal(sent["remember_device"], true);
});

test("the provider button shows its label and leaves for the provider", async () => {
  const server = new FakeServer();
  server.provider = "Example ID";
  const at_ = browser("/login");
  const left: string[] = [];
  const page = mount(h(App, { env: { ...at_.env, leave: (url) => left.push(url) }, client: server.client(),
    credentials: null }));
  await page.until(() => page.text().includes("Sign in with Example ID"));
  assert.ok(!page.text().includes("passkey"));
  await page.press(page.button("Sign in with Example ID"));
  assert.deepEqual(left, ["https://provider.example/authorize?state=made-up"]);
  assert.deepEqual(server.bodies[server.calls.indexOf("POST /api/v1/auth/oidc/begin")], { return_to: "/" });
});

test("what the provider sent back is said once, in plain words", async () => {
  const server = new FakeServer();
  const at_ = browser("/login");
  const page = mount(h(App, { env: { ...at_.env, takeError: () => "oidc_groups" }, client: server.client(),
    credentials: null }));
  await page.until(() => page.text().includes("which groups you are in"));
  const other = mount(h(App, { env: { ...at_.env, takeError: () => "<made up>" }, client: server.client(),
    credentials: null }));
  await other.until(() => other.text().includes("Signing in with the sign-in service didn't work"));
  // a name every object has is no error code
  for (const code of ["constructor", "toString", "__proto__"]) {
    assert.match(providerRefusal(code).message, /^signing in with the sign-in service didn't work/);
  }
});
