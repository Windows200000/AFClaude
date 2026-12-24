// The account page against the faked server (testing/server.ts): every change, the step-up in the
// middle of one, a session that ran out or changed hands, an answer that never arrived, and that
// nothing goes out beside a request that gives the browser another session.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { AccountPage, type AccountState } from "./accountPage.ts";
import { App } from "./app.ts";
import type { CredentialSource } from "./auth/webauthn.ts";
import { clientFromCore, RequestCore, type Transport } from "./api/client.ts";
import { browser, mount } from "./testing/mount.ts";
import { FakeAuthenticator } from "./testing/passkeys.ts";
import { FakeServer, PASSWORD, refused, TOO_LONG, TOTP } from "./testing/server.ts";

const USER = { id: 1, name: "alex" };
const NEW_PASSWORD = "another made up one";

/** A page already signed in, loaded. */
async function loaded(server = new FakeServer(), credentials: CredentialSource | null = null) {
  server.signInElsewhere(server.user);
  const client = server.client();
  client.setCsrfToken((await ask(client)) ?? "");
  let left = 0;
  const page = new AccountPage(client, USER, () => { left += 1; }, credentials);
  await page.load();
  return { server, client, page, left: () => left };
}

async function ask(client: ReturnType<FakeServer["client"]>): Promise<string | null> {
  const me = await client.api.me(null);
  return me.ok ? me.value.csrf_token : null;
}

const values = (current = PASSWORD, next = NEW_PASSWORD) => () => ({ current, next });

test("loads the overview; a failure shows no old data and can be tried again", async () => {
  const { server, page } = await loaded();
  assert.equal(page.state.overview?.sessions.length, 3);
  assert.equal(page.state.overview?.codes_left, 3);
  server.override.set("/api/v1/account", "offline");
  await page.load();
  assert.equal(page.state.overview, null);
  assert.deepEqual(page.state.problem, { kind: "away" });
  server.override.clear();
  await page.load();
  assert.equal(page.state.problem, null);
  assert.ok(page.state.overview !== null);
});

test("password: changed, wrong, refused with the server's sentence, too many tries", async () => {
  const { server, page } = await loaded();
  await page.changePassword(values());
  assert.deepEqual(page.state.password, { kind: "changed" });
  await page.changePassword(values("not it"));
  assert.deepEqual(page.state.password, { kind: "wrong" });
  await page.changePassword(values(PASSWORD, "password password"));
  assert.deepEqual(page.state.password, { kind: "refused", message: "That password is too common." });
  const pasted = "a long one ".repeat(20);
  await page.changePassword(values(PASSWORD, pasted));
  assert.equal((server.bodies.at(-1) as { new_password: string }).new_password, pasted);
  assert.deepEqual(page.state.password, { kind: "refused", message: TOO_LONG });
  server.override.set("/api/v1/account/password",
    refused(429, "rate_limited", "wait", { retry_after_s: 90 }));
  await page.changePassword(values());
  assert.deepEqual(page.state.password, { kind: "locked", minutes: 2 });
  // the token of each rotated answer is used for the next change
  server.override.clear();
  await page.changePassword(values());
  await page.changePassword(values());
  assert.deepEqual(page.state.password, { kind: "changed" });
  assert.equal(server.count("GET /api/v1/me"), 1);
});

test("a new app: wrong code, then done; run out drops the key; cancel keeps the old one", async () => {
  const { server, page } = await loaded();
  await page.replaceApp();
  assert.ok(page.state.app?.step === "adding" && page.state.app.app.secret === "NEWAPPKEY");
  await page.confirmApp("000000");
  assert.ok(page.state.app?.step === "adding" && page.state.app.error?.kind === "wrong");
  await page.confirmApp(TOTP);
  assert.deepEqual(page.state.app, { step: "done" });
  assert.equal(page.state.overview?.app_added_at, server.app_added_at);

  await page.replaceApp();
  server.appBegun = false;
  await page.confirmApp(TOTP);
  assert.deepEqual(page.state.app, { step: "failed", error: { kind: "expired" } });
  assert.ok(!JSON.stringify(page.state).includes("NEWAPPKEY"));

  await page.replaceApp();
  page.cancelApp();
  assert.equal(page.state.app, undefined);
});

test("new codes: in use only once confirmed, then gone from memory", async () => {
  const { server, page } = await loaded();
  await page.newCodes();
  assert.ok(page.state.codes?.step === "saving" && page.state.codes.codes.length === 2);
  assert.equal(server.codesLeft, 3);
  await page.codesSaved();
  assert.deepEqual(page.state.codes, { step: "done" });
  assert.equal(page.state.overview?.codes_left, 10);
  assert.ok(!JSON.stringify(page.state).includes("NEW1"));

  await page.newCodes();
  server.pendingCodes = null;
  await page.codesSaved();
  assert.deepEqual(page.state.codes, { step: "failed", error: { kind: "expired" } });

  await page.newCodes();
  page.cancelCodes();
  assert.equal(page.state.codes, undefined);
});

test("a lost answer to the codes' confirmation leads to the sign-in, never to a wrong claim", async () => {
  const { server, page, left } = await loaded();
  await page.newCodes();
  server.override.set("/api/v1/account/recovery-codes/confirm", "lost");
  await page.codesSaved();
  // not known whether they are in use: they stay on the screen
  assert.ok(page.state.codes?.step === "saving" && page.state.codes.error?.kind === "away");
  // the new cookie never came: the old one is dead
  server.override.clear();
  server.expire();
  await page.codesSaved();
  assert.equal(left(), 1);
  assert.deepEqual(page.state, { overview: null, busy: false, problem: null, passkeys: [] });
});

test("a confirmation whose cookie came but not its answer says so when it is sent again", async () => {
  const { server, page, left } = await loaded();
  await page.newCodes();
  server.override.set("/api/v1/account/recovery-codes/confirm", "lost");
  await page.codesSaved();
  assert.ok(page.state.codes?.step === "saving" && page.state.codes.error?.kind === "away");
  server.override.clear();
  await page.codesSaved();
  assert.deepEqual(page.state.codes, { step: "done" });
  assert.equal(page.state.overview?.codes_left, 10);

  await page.replaceApp();
  server.override.set("/api/v1/account/app/confirm", "lost");
  await page.confirmApp(TOTP);
  assert.ok(page.state.app?.step === "adding" && page.state.app.error?.kind === "away");
  server.override.clear();
  await page.confirmApp(TOTP);
  assert.deepEqual(page.state.app, { step: "done" });
  assert.equal(left(), 0);
});

test("step-up in the middle: asked, then the change goes through once with the new token", async () => {
  const { server, page } = await loaded();
  server.fresh = false;
  await page.changePassword(values());
  assert.deepEqual(page.state.step_up, {});
  assert.equal(page.state.password, undefined);
  // nothing else is started meanwhile
  await page.newCodes();
  assert.equal(server.count("POST /api/v1/account/recovery-codes/begin"), 0);
  await page.stepUp("not it", "totp", TOTP);
  assert.deepEqual(page.state.step_up, { error: { kind: "wrong" } });
  await page.stepUp(PASSWORD, "totp", TOTP);
  assert.equal(page.state.step_up, undefined);
  assert.deepEqual(page.state.password, { kind: "changed" });
  assert.equal(server.count("POST /api/v1/account/password"), 2);
  assert.ok(!JSON.stringify(page.state).includes(PASSWORD));
});

test("step-up: cancelled, nothing happens; asked again right after, it isn't looped", async () => {
  const { server, page } = await loaded();
  server.fresh = false;
  await page.newCodes();
  page.cancelStepUp();
  assert.equal(page.state.step_up, undefined);
  assert.equal(page.state.codes, undefined);
  assert.equal(server.count("POST /api/v1/account/recovery-codes/begin"), 1);

  await page.replaceApp();
  server.override.set("/api/v1/account/app/begin", refused(403, "step_up_required", "confirm it's you"));
  await page.stepUp(PASSWORD, "totp", TOTP);
  assert.equal(page.state.step_up, undefined);
  assert.deepEqual(page.state.problem, { kind: "error" });
  assert.equal(server.count("POST /api/v1/account/app/begin"), 2);
});

test("a session that ran out, and another person: everything is dropped", async () => {
  for (const change of [(server: FakeServer) => server.expire(),
    (server: FakeServer) => server.signInElsewhere({ ...server.user, id: 2, name: "sam" })]) {
    const { server, page, left } = await loaded();
    await page.newCodes();
    change(server);
    await page.codesSaved();
    assert.equal(left(), 1);
    assert.equal(page.state.overview, null);
    assert.equal(page.state.codes, undefined);
    assert.equal(server.codesLeft, 3);
  }
  // reads need no token: the other person's list is never shown as one's own
  const { server, page, left } = await loaded();
  server.signInElsewhere({ ...server.user, id: 2, name: "sam" });
  await page.load();
  assert.equal(left(), 1);
  assert.equal(page.state.overview, null);
});

test("sessions and devices: one or all others, and the list is loaded again", async () => {
  const { server, page } = await loaded();
  await page.endSession(2);
  assert.deepEqual(page.state.overview?.sessions.map((item) => item.id), [1, 3]);
  await page.endOtherSessions();
  assert.deepEqual(page.state.overview?.sessions.map((item) => item.id), [1]);
  await page.forgetDevice(4);
  assert.deepEqual(page.state.overview?.devices.map((item) => item.id), [5]);
  await page.forgetAllDevices();
  assert.deepEqual(page.state.overview?.devices, []);
  // one that is already gone says so
  await page.forgetDevice(4);
  assert.deepEqual(page.state.problem, { kind: "refused", message: "no such device" });
  assert.equal(server.count("GET /api/v1/account"), 6);
});

test("a closed page keeps nothing and takes no late answer", async () => {
  const { page } = await loaded();
  const under = page.newCodes();
  page.close();
  await under;
  assert.deepEqual(page.state, { overview: null, busy: false, problem: null, passkeys: [] });
});

test("nothing goes out beside a request that gives the browser another session", async () => {
  const seen: string[] = [];
  const open = new Map<string, () => void>();
  const transport: Transport = {
    fetch: (path, init) => new Promise((resolve) => {
      const token = (init.headers as Record<string, string>)["x-csrf-token"] ?? "-";
      seen.push(`${path.slice("/api/v1/".length)} ${token}`);
      const body = path.endsWith("/confirm") ? { csrf_token: "new" } : {};
      open.set(path.slice("/api/v1/".length), () => resolve(new Response(JSON.stringify(body),
        { status: 200, headers: { "content-type": "application/json" } })));
    }),
  };
  const core = new RequestCore(transport);
  core.setCsrfToken("old");
  const api = clientFromCore(core);
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const first = api.account_overview(null);
  const rotating = api.account_app_confirm({ code: TOTP });
  const after = api.account_time_zone({ time_zone: "UTC" });
  await settle();
  // a read sends no token
  assert.deepEqual(seen, ["account -"]);
  open.get("account")?.();
  await settle();
  assert.deepEqual(seen, ["account -", "account/app/confirm old"]);
  open.get("account/app/confirm")?.();
  await settle();
  assert.deepEqual(seen, ["account -", "account/app/confirm old", "account/time-zone new"]);
  open.get("account/time-zone")?.();
  await Promise.all([first, rotating, after]);
});

test("leaving the page takes new codes and the new app's key out of the document", async () => {
  const server = new FakeServer();
  server.signInElsewhere(server.user);
  const at = browser("/account");
  const page = mount(h(App, { env: at.env, client: server.client() }));
  await page.until(() => page.text().includes("Safari on iPhone"));
  await page.press(page.button("Make new codes"));
  await page.until(() => page.text().includes("NEW1-NEW1"));
  await page.press(page.button("Replace"));
  await page.until(() => page.text().includes("NEWA PPKE"));
  // another tab signed another person in: the next call finds out
  server.signInElsewhere({ ...server.user, id: 2, name: "sam" });
  // with lists of their own: their page may be drawn before this test looks again, and whatever it
  // then shows of the first person's can't be theirs
  server.sessions = [{ id: 6, label: "Opera on Android", last_seen_at: "2026-10-02T08:00:00.000Z", current: true }];
  server.devices = [];
  const former = ["alex", "NEW1-NEW1", "NEWA PPKE", "Safari on iPhone", "Edge on Windows", "Chrome on Windows"];
  const left = (): string[] => former.filter((word) => page.text().includes(word));
  await page.press(page.button("Sign out all others"));
  // everything goes at once: at the first look without the codes, nothing else of theirs is left
  await page.until(() => !page.text().includes("NEW1-NEW1"));
  assert.deepEqual(left(), []);
  // and nothing comes back with the other person's page
  await page.until(() => page.text().includes("Opera on Android"));
  assert.deepEqual(left(), []);
});

test("in the app: the account page loads, confirms it's you, and signs out to the sign-in", async () => {
  const server = new FakeServer();
  server.signInElsewhere(server.user);
  server.fresh = false;
  const at = browser("/account");
  const page = mount(h(App, { env: at.env, client: server.client() }));
  await page.until(() => page.text().includes("Safari on iPhone"));
  assert.ok(page.text().includes("This browser") && page.text().includes("3 left"));
  await page.press(page.button("Make new codes"));
  await page.until(() => page.text().includes("Confirm it"));
  // the dialog's own form: the page behind it asks for a current password too
  const dialog = page.root.querySelector("dialog");
  for (const input of dialog?.querySelectorAll("input") ?? []) {
    if (input.name === "current") input.value = PASSWORD;
    if (input.name === "code") input.value = TOTP;
  }
  dialog?.querySelector("form")?.dispatch("submit");
  await page.until(() => page.text().includes("NEW1-NEW1"));
  assert.ok(!page.text().includes("Confirm it"));
  page.field("saved").checked = true;
  page.field("saved").dispatch("change");
  await page.until(() => page.button("Done").getAttribute("disabled") === null
    && !(page.button("Done") as unknown as { disabled: boolean }).disabled);
  await page.press(page.button("Done"));
  await page.until(() => page.text().includes("10 left"));
  assert.ok(!page.text().includes("NEW1-NEW1"));
  // the password form is read again after the step-up: nothing kept a copy
  server.fresh = false;
  await page.send({ current: PASSWORD, password: NEW_PASSWORD });
  await page.until(() => page.text().includes("Confirm it"));
  const again = page.root.querySelector("dialog");
  for (const input of again?.querySelectorAll("input") ?? []) {
    if (input.name === "current") input.value = PASSWORD;
    if (input.name === "code") input.value = TOTP;
  }
  again?.querySelector("form")?.dispatch("submit");
  await page.until(() => page.text().includes("Password changed."));
  assert.deepEqual(server.bodies.filter((body) => body !== null && typeof body === "object"
    && "new_password" in body).at(-1), { current_password: PASSWORD, new_password: NEW_PASSWORD });
  assert.equal(page.field("password").value, "");
  await page.press(page.button("Sign out"));
  await page.until(() => at.path() === "/login");
  assert.ok(!page.text().includes("Safari on iPhone"));
});

test("passkeys: added, renamed and removed, each after the other, with the new token", async () => {
  const server = new FakeServer();
  const key = new FakeAuthenticator();
  const { page } = await loaded(server, key);
  assert.ok(server.calls.indexOf("GET /api/v1/account") < server.calls.indexOf("GET /api/v1/account/passkeys"));
  await page.addPasskey();
  assert.equal(key.asked.length, 1);
  assert.equal(page.state.synced, undefined);
  assert.deepEqual(page.state.passkeys.map((item) => item.kind), ["hardware"]);
  await page.renamePasskey(1, "Blue key");
  assert.equal(page.state.passkeys[0]?.label, "Blue key");
  await page.removePasskey(1);
  assert.deepEqual(page.state.passkeys, []);
  assert.equal(page.state.problem, null);
});

test("passkeys: a synced one is kept only once confirmed, or removed", async () => {
  const server = new FakeServer();
  server.passkeyKind = "synced";
  const { page } = await loaded(server, new FakeAuthenticator());
  await page.addPasskey();
  assert.deepEqual(page.state.synced, { id: 1, warning: "made-up synced warning" });
  await page.keepPasskey();
  assert.equal(page.state.synced, undefined);
  assert.equal(page.state.passkeys[0]?.pending_until, null);
  await page.addPasskey();
  // read again later, from the list: what a synced one means is said there too (D-159)
  page.reviewPasskey(2);
  assert.match((page.state as AccountState).synced?.warning ?? "", /you still need a second step/);
  await page.dropPasskey();
  assert.deepEqual(page.state.passkeys.map((item) => item.id), [1]);
});

test("passkeys: leaving the page ends the browser's request", async () => {
  const server = new FakeServer();
  const key = new FakeAuthenticator();
  key.hold = true;
  const { page } = await loaded(server, key);
  const waiting = page.addPasskey();
  while (key.asked.length === 0) await new Promise((next) => setTimeout(next));
  page.close();
  await waiting;
  assert.equal(key.aborted, 1);
  assert.equal(server.count("POST /api/v1/auth/passkeys/register/finish"), 0);
});

test("passkeys: cancelled, already registered, step-up first, and a browser without them", async () => {
  const server = new FakeServer();
  const key = new FakeAuthenticator();
  const { page } = await loaded(server, key);
  key.refuse = "NotAllowedError";
  await page.addPasskey();
  assert.ok(page.state.problem?.kind === "refused" && page.state.problem.message.includes("cancelled"));
  key.refuse = "InvalidStateError";
  await page.addPasskey();
  assert.ok(page.state.problem?.kind === "refused" && page.state.problem.message.includes("already holds"));
  assert.equal(server.count("POST /api/v1/auth/passkeys/register/finish"), 0);

  key.refuse = null;
  server.fresh = false;
  await page.addPasskey();
  assert.deepEqual(page.state.step_up, {});
  await page.stepUp(PASSWORD, "totp", TOTP);
  assert.equal(page.state.passkeys.length, 1);

  const bare = await loaded(new FakeServer());
  assert.equal(bare.page.canPasskey, false);
  await bare.page.addPasskey();
  assert.equal(bare.server.count("POST /api/v1/auth/passkeys/register/begin"), 0);
});

test("passkeys: a list that can't be loaded shows no page", async () => {
  const server = new FakeServer();
  server.override.set("/api/v1/account/passkeys", "offline");
  const { page } = await loaded(server);
  assert.equal(page.state.overview, null);
  assert.deepEqual(page.state.problem, { kind: "away" });
});
