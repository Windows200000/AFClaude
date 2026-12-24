// The sign-in's steps over the typed client, against a faked server (testing/server.ts).
import assert from "node:assert/strict";
import { test } from "node:test";
import { SignInSession, type SessionState } from "./session.ts";
import { FakeServer, page, PASSWORD, RECOVERY, refused, TOTP } from "./testing/server.ts";

const ME = "GET /api/v1/me";
const LOGIN = "POST /api/v1/auth/login";
const FACTOR = "POST /api/v1/auth/factor";
const LOGOUT = "POST /api/v1/auth/logout";

async function start(server = new FakeServer()) {
  const session = new SignInSession(server.client());
  await session.load();
  return { server, session };
}

/** The state, expected to be at `step`. */
function at<S extends SessionState["step"]>(session: SignInSession, step: S): Extract<SessionState, { step: S }> {
  const state = session.state;
  assert.equal(state.step, step, JSON.stringify(state));
  return state as Extract<SessionState, { step: S }>;
}

async function codeStep(server = new FakeServer()) {
  const made = await start(server);
  await made.session.signIn("alex", PASSWORD);
  at(made.session, "code");
  return made;
}

async function signedIn() {
  const made = await codeStep();
  await made.session.sendCode("totp", TOTP, false);
  at(made.session, "signed_in");
  return made;
}

test("right password, then code, then signed in; every post carries the latest token", async () => {
  const { server, session } = await start();
  at(session, "password");
  await session.signIn("alex", PASSWORD);
  const code = at(session, "code");
  assert.deepEqual(code.second_factors, ["totp", "recovery_code"]);
  assert.equal(code.remember_days, 7);
  await session.sendCode("totp", TOTP, true);
  assert.deepEqual(at(session, "signed_in").user, { id: 1, role: "owner", name: "alex", time_zone_set: true,
    time_zone_moves_run_hours: false });
  assert.deepEqual(server.bodies[server.calls.indexOf(FACTOR)], { kind: "totp", code: TOTP, remember_device: true });
  assert.deepEqual(server.calls, [ME, LOGIN, FACTOR, ME]);
});

test("a recovery code signs in too, and an open session is signed in at once", async () => {
  const server = new FakeServer();
  server.owed = ["recovery_code"];
  const { session } = await codeStep(server);
  await session.sendCode("recovery_code", RECOVERY, false);
  at(session, "signed_in");
  const again = await start(server);
  at(again.session, "signed_in");
});

test("a wrong password or code is wrong, and the step stays", async () => {
  const { session } = await start();
  await session.signIn("alex", "not it");
  assert.deepEqual(at(session, "password").error, { kind: "wrong" });
  await session.signIn("alex", PASSWORD);
  await session.sendCode("totp", "000000", false);
  assert.deepEqual(at(session, "code").error, { kind: "wrong" });
  await session.sendCode("totp", TOTP, false);
  at(session, "signed_in");
});

test("locked: the server's seconds, rounded up to minutes", async () => {
  const { server, session } = await start();
  for (const [seconds, minutes] of [[1, 1], [60, 1], [61, 2], [900, 15]] as const) {
    server.override.set("/api/v1/auth/login", refused(429, "rate_limited", "no", { retry_after_s: seconds }));
    await session.signIn("alex", PASSWORD);
    assert.deepEqual(at(session, "password").error, { kind: "locked", minutes });
  }
  server.override.set("/api/v1/auth/login", page(429));
  await session.signIn("alex", PASSWORD);
  assert.deepEqual(at(session, "password").error, { kind: "error" });
});

test("an expired half login, as 401 or 403, is said; starting over asks `me` for a new session", async () => {
  for (const reasons of [true, false]) {
    const server = new FakeServer();
    server.reasons = reasons;
    const { session } = await codeStep(server);
    server.expire();
    await session.sendCode("totp", TOTP, false);
    assert.deepEqual(at(session, "code").error, { kind: "expired" });
    assert.equal(server.count(ME), 1, "not before Start over");
    await session.load();
    assert.equal(server.count(ME), 2);
    await session.signIn("alex", PASSWORD);
    await session.sendCode("totp", TOTP, false);
    at(session, "signed_in");
  }
  const { server, session } = await codeStep();
  server.override.set("/api/v1/auth/factor", refused(401, "unauthenticated"));
  await session.sendCode("totp", TOTP, false);
  assert.deepEqual(at(session, "code").error, { kind: "expired" });
});

test("a sign-in page open past its pre-session: `me` again and the password sent once more", async () => {
  for (const reasons of [true, false]) {
    const server = new FakeServer();
    server.reasons = reasons;
    const { session } = await start(server);
    server.expire();
    await session.signIn("alex", PASSWORD);
    at(session, "code");
    assert.deepEqual(server.calls, [ME, LOGIN, ME, LOGIN]);
  }
});

test("a 403 that stays is sent twice at most and then shown; an unknown reason is not retried", async () => {
  const { server, session } = await start();
  server.override.set("/api/v1/auth/login", refused(403, "forbidden", "cross-origin request refused"));
  await session.signIn("alex", PASSWORD);
  assert.deepEqual(at(session, "password").error, { kind: "error" });
  assert.equal(server.count(LOGIN), 2);
  server.override.set("/api/v1/auth/login", refused(403, "forbidden", "no", { reason: "something_new" }));
  await session.signIn("alex", PASSWORD);
  assert.equal(server.count(LOGIN), 3);
});

test("no second sign-in step set up: the server's sentence, without a retry", async () => {
  const server = new FakeServer();
  server.owed = [];
  const { session } = await start(server);
  await session.signIn("alex", PASSWORD);
  const error = at(session, "password").error;
  assert.ok(error?.kind === "refused" && error.message.includes("no second sign-in step set up"));
  assert.equal(server.count(LOGIN), 1);
});

test("server away, a proxy's error page and internal errors, at each step", async () => {
  const cases = [["offline", "away"], [page(502), "away"], [page(504), "away"], [refused(503, "unavailable"), "away"],
    [refused(503, "maintenance"), "away"], [refused(500, "internal"), "error"], [page(413), "error"],
    [page(500), "error"]] as const;
  for (const [reply, kind] of cases) {
    const server = new FakeServer();
    server.override.set("/api/v1/me", reply);
    const { session } = await start(server);
    assert.deepEqual(at(session, "checking").error, { kind });
    server.override.clear();
    await session.load();
    at(session, "password");
    server.override.set("/api/v1/auth/login", reply);
    await session.signIn("alex", PASSWORD);
    assert.deepEqual(at(session, "password").error, { kind });
    server.override.clear();
    await session.signIn("alex", PASSWORD);
    server.override.set("/api/v1/auth/factor", reply);
    await session.sendCode("totp", TOTP, false);
    assert.deepEqual(at(session, "code").error, { kind });
  }
});

test("signed in but `me` can't say who: the try-again screen; a cookie that wasn't kept is an error", async () => {
  const { server, session } = await codeStep();
  server.override.set("/api/v1/me", "offline");
  await session.sendCode("totp", TOTP, false);
  assert.deepEqual(at(session, "checking").error, { kind: "away" });
  server.override.clear();
  await session.load();
  at(session, "signed_in");

  const lost = await codeStep();
  lost.server.override.set("/api/v1/me", new Response(JSON.stringify({ user: null, csrf_token: "t", time_zone: "UTC" })));
  await lost.session.sendCode("totp", TOTP, false);
  assert.deepEqual(at(lost.session, "password").error, { kind: "error" });
});

test("signing out asks `me` again, and the next sign-in works with its new token", async () => {
  const { server, session } = await signedIn();
  await session.signOut();
  assert.equal(at(session, "password").error, null);
  assert.deepEqual(server.calls.slice(-2), [LOGOUT, ME]);
  await session.signIn("alex", PASSWORD);
  at(session, "code");
  assert.equal(server.count(LOGIN), 2, "no retry: the token was already the new one");
});

test("signing out of a session that is gone, or with a stale token, ends signed out", async () => {
  for (const reasons of [true, false]) {
    const { server, session } = await signedIn();
    server.reasons = reasons;
    server.expire();
    await session.signOut();
    at(session, "password");
    assert.equal(server.count(LOGOUT), 1);
  }
  // another tab signed in again: its session's token is not this one
  const { server, session } = await signedIn();
  const other = await start(server);
  server.expire();
  await other.session.load();
  server.expire();
  await other.session.signIn("alex", PASSWORD);
  await other.session.signIn("alex", PASSWORD);
  server.who = { kind: "in" };
  await session.signOut();
  at(session, "password");
  assert.equal(server.count(LOGOUT), 2);
});

test("a sign-out that fails leaves you signed in and says so", async () => {
  const { server, session } = await signedIn();
  server.override.set("/api/v1/auth/logout", "offline");
  await session.signOut();
  assert.deepEqual(at(session, "signed_in").problem, { kind: "away" });
  server.override.clear();
  await session.signOut();
  at(session, "password");
});

test("while a call is under way, nothing else is sent", async () => {
  const { server, session } = await start();
  const first = session.signIn("alex", PASSWORD);
  await session.signIn("alex", PASSWORD);
  await session.load();
  await first;
  assert.deepEqual(server.calls, [ME, LOGIN]);
});
