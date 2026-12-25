// Step-up (docs/phase6b_plan.md §3.8 "Client"): the dialog's ways, the write sent again once under its
// key, cancel, the provider's window, two writes at once, and `/auth/done`. Against the faked server.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "../app.ts";
import { RequestCore, type ApiResult, type Client } from "../api/client.ts";
import { AccountDemo } from "../preview/previewAuth.ts";
import { settle } from "../testing/dom.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeAuthenticator } from "../testing/passkeys.ts";
import { FakeServer, PASSWORD, RECOVERY, refused, TOTP } from "../testing/server.ts";
import { announceStepUp, StepUp, stepUpDoneMessage, stepUpWays, type StepUpEnv } from "./stepup.ts";

type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;

const ALL = { methods: ["passkey", "factor", "oidc"],
  factors: ["password", "totp", "recovery_code", "passkey_synced"] };
const refusal = (details: unknown = ALL): Refusal =>
  ({ ok: false, code: "step_up_required", message: "confirm it's you", details: details as null });

/** Windows, a channel between the pages of this site, focus and timers, all by hand. */
function fakeEnv(blocked = false) {
  const channels: { listener: ((data: unknown) => void) | null }[] = [];
  const focused = new Set<() => void>();
  const timers = new Set<() => void>();
  const windows: { url: string | null; closed: boolean }[] = [];
  const pages: string[] = [];
  let closed = 0;
  const env: StepUpEnv = {
    openWindow: () => {
      if (blocked) return null;
      const opened = { url: null as string | null, closed: false };
      windows.push(opened);
      return { go: (url) => { opened.url = url; }, close: () => { opened.closed = true; } };
    },
    leave: (url) => pages.push(url),
    channel: () => {
      const own: { listener: ((data: unknown) => void) | null } = { listener: null };
      channels.push(own);
      return {
        // like BroadcastChannel: the others hear it, not the sender
        post: (message) => {
          for (const other of channels) if (other !== own) other.listener?.(message);
        },
        listen: (listener) => { own.listener = listener; },
        close: () => { own.listener = null; },
      };
    },
    onFocus: (listener) => {
      focused.add(listener);
      return () => focused.delete(listener);
    },
    later: (run) => {
      timers.add(run);
      return () => timers.delete(run);
    },
    closeWindow: () => { closed += 1; },
  };
  return {
    env, windows, pages,
    closed: () => closed,
    timers: () => timers.size,
    listening: () => channels.filter((channel) => channel.listener !== null).length,
    /** A message from another page of the site. */
    tell: (message: unknown) => {
      for (const channel of channels) channel.listener?.(message);
    },
    /** The person is back on this page, and the wait for a message runs out. */
    comeBack: () => {
      for (const listener of focused) listener();
      for (const run of [...timers]) {
        timers.delete(run);
        run();
      }
    },
  };
}

async function until(done: () => boolean): Promise<void> {
  for (let tries = 0; !done(); tries += 1) {
    assert.ok(tries < 200, "never happened");
    await settle();
  }
}

/** Signed in, with a step-up of its own. `confirmed` collects what each write was told. */
async function signedIn(options: { readonly blocked?: boolean; readonly key?: FakeAuthenticator | null } = {}) {
  const server = new FakeServer();
  server.signInElsewhere(server.user);
  server.provider = "Company sign-in";
  server.fresh = false;
  const client: Client = server.client();
  const me = await client.api.me(null);
  client.setCsrfToken(me.ok ? me.value.csrf_token : null);
  const faked = fakeEnv(options.blocked);
  let left = 0;
  const roles: (string | null | undefined)[] = [];
  const key = options.key === undefined ? new FakeAuthenticator() : options.key;
  const stepUp = new StepUp(client, server.user.id, key, faked.env, () => { left += 1; },
    (read) => { roles.push(read.user?.role); });
  const confirmed: boolean[] = [];
  const ask = (signal?: AbortSignal, details: unknown = ALL): void => {
    void stepUp.confirm(refusal(details), signal).then((yes) => confirmed.push(yes));
  };
  return { server, client, stepUp, ask, confirmed, key, roles, left: () => left, ...faked };
}

test("the refusal's methods and factors decide the ways; a browser without passkeys drops theirs", () => {
  const all = stepUpWays(ALL, true);
  assert.equal(all.passkey, true);
  assert.equal(all.provider, true);
  assert.deepEqual(all.pairs.map((pair) => [pair.password, pair.kind, pair.passkey]), [[true, "totp", false],
    [true, "recovery_code", false], [true, null, true], [false, "totp", true], [false, "recovery_code", true]]);
  const bare = stepUpWays(ALL, false);
  assert.deepEqual([bare.passkey, bare.pairs.length, bare.unsupported], [false, 2, true]);
  // never the app's code with a recovery code: they are one factor
  assert.deepEqual(stepUpWays({ methods: ["factor"], factors: ["totp", "recovery_code"] }, true).pairs, []);
  // a hardware passkey the server can't vouch for just now counts as one factor among the others
  const old = stepUpWays({ methods: ["factor"], factors: ["password", "passkey_synced"] }, true);
  assert.deepEqual([old.passkey, old.provider, old.pairs.map((pair) => [pair.password, pair.passkey])],
    [false, false, [[true, true]]]);
  // and with nothing to pair it with there is no way at all
  assert.deepEqual(stepUpWays({ methods: [], factors: ["passkey_synced"] }, true),
    { passkey: false, pairs: [], provider: false, unsupported: false });
  for (const odd of [null, "x", { methods: "factor", factors: {} }, {}]) {
    assert.deepEqual(stepUpWays(odd, true), { passkey: false, pairs: [], provider: false, unsupported: false });
  }
});

test("a hardware passkey alone confirms it; a synced one is told to add a second way", async () => {
  const { server, stepUp, ask, confirmed, client } = await signedIn();
  server.passkeyKind = "synced";
  ask();
  await stepUp.passkey();
  assert.ok(stepUp.view?.error?.kind === "refused" && stepUp.view.error.message.includes("on its own"));
  assert.deepEqual(confirmed, []);
  server.passkeyKind = "hardware";
  await stepUp.passkey();
  await settle();
  assert.deepEqual(confirmed, [true]);
  assert.equal(stepUp.view, null);
  // the new session's token is in use: the next write goes through
  assert.equal((await client.api.account_recovery_codes_begin(null)).ok, true);
});

test("each pair of factors sends just its two", async () => {
  const sent: unknown[] = [];
  for (let at = 0; at < 5; at += 1) {
    const { server, stepUp, ask, confirmed } = await signedIn();
    ask();
    stepUp.choosePair(at);
    const code = stepUp.view?.pairs[at]?.kind === "recovery_code" ? RECOVERY : TOTP;
    await stepUp.factors(() => ({ password: PASSWORD, code }));
    await settle();
    assert.deepEqual(confirmed, [true], String(at));
    const body = server.bodies.at(-1) as { password: unknown; kind: unknown; code: unknown; passkey?: unknown };
    sent.push([body.password !== null, body.kind, body.code !== null, body.passkey !== undefined]);
  }
  assert.deepEqual(sent, [[true, "totp", true, false], [true, "recovery_code", true, false],
    [true, null, false, true], [false, "totp", true, true], [false, "recovery_code", true, true]]);
});

test("a wrong code says so and the dialog stays", async () => {
  const { stepUp, ask, confirmed } = await signedIn();
  ask();
  await stepUp.factors(() => ({ password: PASSWORD, code: "000000" }));
  assert.deepEqual(stepUp.view?.error, { kind: "wrong" });
  assert.equal(stepUp.view?.busy, false);
  assert.deepEqual(confirmed, []);
  await stepUp.factors(() => ({ password: PASSWORD, code: TOTP }));
  await settle();
  assert.deepEqual(confirmed, [true]);
});

test("cancel closes, ends the passkey request and sends nothing more", async () => {
  const key = new FakeAuthenticator();
  key.hold = true;
  const { server, stepUp, ask, confirmed } = await signedIn({ key });
  ask();
  const running = stepUp.passkey();
  await until(() => stepUp.view?.asking === true);
  stepUp.cancel();
  await running;
  await settle();
  assert.deepEqual(confirmed, [false]);
  assert.equal(stepUp.view, null);
  assert.equal(key.aborted, 1);
  assert.equal(server.count("POST /api/v1/auth/stepup/passkey/finish"), 0);
});

test("two writes at once share one dialog; one going away leaves it for the other", async () => {
  const { stepUp, ask, confirmed } = await signedIn();
  let drawn = 0;
  stepUp.subscribe((view) => { if (view !== null && !view.busy) drawn += 1; });
  const first = new AbortController();
  ask(first.signal);
  const shown = stepUp.view;
  ask();
  assert.equal(stepUp.view, shown);
  first.abort();
  assert.ok(stepUp.view !== null);
  await stepUp.factors(() => ({ password: PASSWORD, code: TOTP }));
  await settle();
  assert.deepEqual(confirmed, [true, true]);
  assert.ok(drawn > 0);
  const only = new AbortController();
  ask(only.signal);
  only.abort();
  await settle();
  assert.equal(stepUp.view, null);
  assert.deepEqual(confirmed, [true, true, false]);
});

test("provider: the window opens on the tap, its page's message is checked with the server", async () => {
  const { server, client, stepUp, ask, confirmed, roles, windows, tell, listening } = await signedIn();
  ask();
  await until(() => stepUp.view?.provider?.label === "Company sign-in");
  stepUp.provider();
  // before anything is awaited, or the browser would block it
  assert.equal(windows.length, 1);
  await until(() => windows[0]?.url !== null);
  assert.equal(stepUp.view?.provider?.state, "waiting");
  const asked = server.count("GET /api/v1/me");
  server.signInElsewhere({ ...server.user, role: "editor" });
  server.provided();
  tell(stepUpDoneMessage(""));
  await until(() => confirmed.length === 1);
  assert.deepEqual(confirmed, [true]);
  assert.equal(server.count("GET /api/v1/me"), asked + 1);
  // what `me` says now goes to the app, before the write is sent again
  assert.deepEqual(roles, ["editor"]);
  assert.equal(listening(), 0);
  assert.equal((await client.api.account_recovery_codes_begin(null)).ok, true);
});

test("provider: its refusals are said, nothing is confirmed, and the address's code is never shown", async () => {
  for (const [code, words] of [["oidc_other_account", "different account"], ["oidc_not_fresh", "ask you to sign in"],
    ["oidc_failed", "didn't work"], ["constructor", "didn't work"], ["<img src=x>", "didn't work"]] as const) {
    const { stepUp, ask, confirmed, windows, tell } = await signedIn();
    ask();
    stepUp.provider();
    await until(() => windows[0]?.url !== null);
    tell({ type: "something else" });
    tell(stepUpDoneMessage(code));
    await settle();
    const error = stepUp.view?.error;
    assert.ok(error?.kind === "refused" && error.message.includes(words) && !error.message.includes(code), code);
    assert.equal(stepUp.view?.provider?.state, "idle");
    assert.deepEqual(confirmed, []);
  }
});

test("provider: a message that nothing stands behind only makes the page ask, and the real one still counts", async () => {
  const { server, stepUp, ask, confirmed, roles, windows, tell, comeBack, listening } = await signedIn();
  ask();
  // the page opened by hand, or another tab's: also before a window was opened here
  tell(stepUpDoneMessage(""));
  tell(stepUpDoneMessage("oidc_failed"));
  await settle();
  assert.equal(stepUp.view?.error, null);
  stepUp.provider();
  await until(() => windows[0]?.url !== null);
  const asked = server.count("GET /api/v1/me");
  tell(stepUpDoneMessage(""));
  await until(() => server.count("GET /api/v1/me") === asked + 1);
  await settle();
  assert.deepEqual([confirmed, roles, stepUp.view?.busy, stepUp.view?.provider?.state], [[], [], false, "waiting"]);
  comeBack();
  assert.equal(stepUp.view?.provider?.state, "silent");
  // an older window's refusal doesn't end what the last one is still to say
  tell(stepUpDoneMessage("oidc_failed"));
  assert.equal(stepUp.view?.provider?.state, "idle");
  server.provided();
  tell(stepUpDoneMessage(""));
  await until(() => confirmed.length === 1);
  assert.deepEqual([confirmed, listening()], [[true], 0]);
});

test("provider: a message during another way is no answer to that one", async () => {
  const key = new FakeAuthenticator();
  key.hold = true;
  const { stepUp, ask, confirmed, windows, tell } = await signedIn({ key });
  ask();
  stepUp.provider();
  await until(() => windows[0]?.url !== null);
  const running = stepUp.passkey();
  await until(() => stepUp.view?.asking === true);
  tell(stepUpDoneMessage("oidc_failed"));
  tell(stepUpDoneMessage(""));
  await settle();
  assert.deepEqual([stepUp.view?.busy, stepUp.view?.asking, stepUp.view?.error, key.aborted], [false, true, null, 0]);
  stepUp.cancel();
  await running;
  assert.deepEqual(confirmed, [false]);
});

test("provider: confirmed another way, its window is closed too", async () => {
  const { stepUp, ask, confirmed, windows } = await signedIn();
  ask();
  stepUp.provider();
  await until(() => windows[0]?.url !== null);
  await stepUp.factors(() => ({ password: PASSWORD, code: TOTP }));
  await settle();
  assert.deepEqual([confirmed, windows[0]?.closed], [[true], true]);
});

test("a passkey as one of two: the server's reason is said when it isn't just a wrong entry", async () => {
  const { server, stepUp, ask, confirmed } = await signedIn();
  ask();
  const pair = stepUp.view?.pairs.findIndex((item) => item.passkey) ?? -1;
  assert.ok(pair >= 0);
  stepUp.choosePair(pair);
  for (const [status, code, words] of [[422, "validation", "that passkey is switched off"],
    [409, "conflict", "this took too long: start again"]] as const) {
    server.override.set("/api/v1/auth/stepup/factor", refused(status, code, words));
    await stepUp.factors(() => ({ password: PASSWORD, code: TOTP }));
    assert.deepEqual(stepUp.view?.error, { kind: "refused", message: words });
  }
  assert.deepEqual(confirmed, []);
});

test("in the app: closing the browser's passkey prompt is said, but not as an error, and keeps what was typed", async () => {
  const server = new FakeServer();
  server.signInElsewhere(server.user);
  server.fresh = false;
  server.ways = ALL;
  const key = new FakeAuthenticator();
  key.refuse = "NotAllowedError";
  const page = mount(h(App, { env: browser("/account").env, client: server.client(), credentials: key }));
  await page.until(() => page.text().includes("Recovery codes"));
  await page.press(page.block("Recovery codes"));
  await page.press(page.button("Make new codes"));
  await page.until(() => page.text().includes("Confirm it"));
  const dialog = page.root.querySelector("dialog");
  const password = [...dialog?.querySelectorAll("input") ?? []].find((input) => input.name === "current");
  assert.ok(password !== undefined);
  password.value = PASSWORD;
  const use = [...dialog?.querySelectorAll("button") ?? []].find((item) => item.textContent === "Use a passkey");
  assert.ok(use !== undefined);
  use.dispatch("click");
  await page.until(() => page.text().includes("was cancelled"));
  const note = [...dialog?.querySelectorAll("p") ?? []].find((item) => item.textContent?.includes("was cancelled"));
  assert.deepEqual([note?.className, note?.getAttribute("role")], ["form-note", "status"]);
  assert.equal(password.value, PASSWORD);
});

test("provider: a window closed without a word is not done, and can be tried again", async () => {
  const { server, stepUp, ask, confirmed, windows, comeBack } = await signedIn();
  ask();
  stepUp.provider();
  await until(() => windows[0]?.url !== null);
  comeBack();
  assert.equal(stepUp.view?.provider?.state, "silent");
  assert.deepEqual(confirmed, []);
  stepUp.provider();
  await until(() => windows[1]?.url !== null);
  assert.equal(windows[0]?.closed, true);
  assert.equal(stepUp.view?.provider?.state, "waiting");
  stepUp.cancel();
  await settle();
  assert.equal(windows[1]?.closed, true);
  assert.deepEqual(confirmed, [false]);
  assert.equal(server.count("POST /api/v1/auth/stepup/factor"), 0);
});

test("provider: a blocked window is said, and the full page is offered", async () => {
  const { stepUp, ask, pages } = await signedIn({ blocked: true });
  ask();
  stepUp.provider();
  assert.equal(stepUp.view?.provider?.state, "blocked");
  await stepUp.fullPage();
  assert.deepEqual(pages, ["https://provider.example/authorize?state=step-up"]);
});

test("provider: it can't be started: the window closes and the server's words are shown", async () => {
  const { server, stepUp, ask, windows } = await signedIn();
  server.override.set("/api/v1/auth/stepup/oidc/begin", refused(503, "unavailable", "the database is unavailable"));
  ask();
  stepUp.provider();
  await until(() => windows[0]?.closed === true);
  assert.equal(stepUp.view?.provider?.state, "idle");
  assert.equal(stepUp.view?.error?.kind, "refused");
});

test("another person signed in by then: handed back to the sign-in, nothing confirmed", async () => {
  const { server, stepUp, ask, confirmed, left } = await signedIn();
  ask();
  server.signInElsewhere({ ...server.user, id: 2, name: "sam" });
  await stepUp.factors(() => ({ password: PASSWORD, code: TOTP }));
  await settle();
  assert.equal(left(), 1);
  assert.deepEqual(confirmed, [false]);
});

test("a write sent again keeps its Idempotency-Key", async () => {
  const keys: (string | undefined)[] = [];
  const core = new RequestCore({
    fetch: async (_path, init) => {
      keys.push((init.headers as Record<string, string>)["idempotency-key"]);
      return keys.length === 1 ? refused(403, "step_up_required") : new Response("{}", { status: 200 });
    },
  });
  for (let sends = 0; sends < 2; sends += 1) await core.send("POST", "/api/v1/x", {}, { idempotent: true });
  assert.ok(keys[0] !== undefined && keys[0] === keys[1]);
});

test("`/auth/done`: an open dialog hears it and the window closes; alone it says how to go on", async () => {
  const server = new FakeServer();
  const env = fakeEnv();
  const open = (address: string) => {
    let error = address;
    const at = browser("/auth/done");
    return mount(h(App, { env: { ...at.env, takeError: () => {
      const taken = error;
      error = "";
      return taken;
    } }, client: server.client(), stepUpEnv: env.env }));
  };
  const listener = env.env.channel();
  listener.listen(() => listener.post({ type: "step-up-heard" }));
  const heard = open("");
  await until(() => heard.text().includes("close this window"));
  assert.ok(heard.text().includes("Confirmed"));
  assert.equal(env.closed(), 1);

  const failed = open("oidc_not_fresh");
  await until(() => failed.text().includes("Close this window"));
  assert.ok(failed.text().includes("Not confirmed") && failed.text().includes("ask you to sign in"));
  assert.equal(env.closed(), 1);
  listener.close();

  const alone = open("");
  await until(() => env.timers() > 0);
  env.comeBack();
  await until(() => alone.text().includes("Back to AFClaude"));
  assert.ok(alone.text().includes("tap the action again"));
  assert.equal(env.closed(), 1);
  // the page needs no session and asks the server for nothing
  assert.deepEqual(server.calls, []);
});

test("`/auth/done`'s message carries no secret", async () => {
  const env = fakeEnv();
  const heard: unknown[] = [];
  const listener = env.env.channel();
  listener.listen((data) => heard.push(data));
  const answer = announceStepUp(env.env, "");
  env.comeBack();
  assert.equal(await answer, false);
  assert.deepEqual(heard, [{ type: "step-up-done", error: null }]);
});

test("in the app: the dialog offers the server's ways, and cancel leaves the inputs as they were", async () => {
  const server = new FakeServer();
  server.signInElsewhere(server.user);
  server.fresh = false;
  server.provider = "Company sign-in";
  server.ways = ALL;
  const env = fakeEnv(true);
  const page = mount(h(App, { env: browser("/account").env, client: server.client(),
    credentials: new FakeAuthenticator(), stepUpEnv: env.env }));
  await page.until(() => page.text().includes("Recovery codes"));
  await page.press(page.block("Password"));
  page.field("current").value = PASSWORD;
  await page.send({ password: "another made up one" });
  await page.until(() => page.text().includes("Confirm with Company sign-in"));
  for (const text of ["Use a passkey", "Confirm", "Use password and recovery code", "Cancel"]) page.button(text);
  await page.press(page.button("Confirm with Company sign-in"));
  assert.ok(page.text().includes("blocked the sign-in window"));
  page.button("Sign in on this page instead");
  await page.press(page.button("Cancel"));
  await page.until(() => !page.text().includes("Confirm it"));
  assert.equal(page.field("password").value, "another made up one");
  assert.equal(page.field("current").value, PASSWORD);
  assert.ok(!page.text().includes("Password changed"));
  assert.equal(server.count("POST /api/v1/account/password"), 1);

  server.ways = { methods: [], factors: [] };
  await page.press(page.block("Recovery codes"));
  await page.press(page.button("Make new codes"));
  await page.until(() => page.text().includes("no way to confirm it's you right now. Ask an owner."));
});

test("preview: every step-up state is reached by a press on the sample account page", async () => {
  const open = async (answer: Parameters<typeof AccountDemo>[0]["answer"]) => {
    const page = mount(h(AccountDemo, { answer, role: "owner", now: "2026-10-01T10:00:00Z", timeZone: "Europe/Berlin",
      onSignOut: () => {}, onTimeZone: () => {} }));
    await page.press(page.block("Recovery codes"));
    await page.press(page.button("Make new codes"));
    await page.until(() => page.text().includes("Confirm it"));
    return page;
  };
  const passkey = await open("step_up");
  await passkey.press(passkey.button("Use a passkey"));
  await passkey.until(() => !passkey.text().includes("Confirm it"));
  const synced = await open("step_up_synced");
  await synced.press(synced.button("Use a passkey"));
  await synced.until(() => synced.text().includes("on its own"));
  const wrong = await open("step_up_wrong");
  // the account page has a password field of its own: the dialog's form is the one to fill
  const form = wrong.container.querySelector("dialog")?.querySelector("form");
  assert.ok(form);
  for (const input of form.querySelectorAll("input")) input.value = "123456";
  form.dispatch("submit");
  await wrong.until(() => wrong.text().includes("didn't match"));
  const blocked = await open("step_up_blocked");
  await blocked.press(blocked.button("Confirm with Single sign-on"));
  assert.ok(blocked.text().includes("blocked the sign-in window"));
  assert.ok((await open("step_up_none")).text().includes("no way to confirm"));
});

test("the session ended while the provider's window was open: trying again goes to the sign-in", async () => {
  const { server, stepUp, ask, windows, comeBack, left, confirmed } = await signedIn();
  ask();
  stepUp.provider();
  await until(() => windows[0]?.url !== null);
  // its window landed on the sign-in page, which says nothing to this one
  server.expire();
  comeBack();
  assert.equal(stepUp.view?.provider?.state, "silent");
  stepUp.provider();
  await until(() => left() === 1);
  await settle();
  assert.deepEqual(confirmed, [false]);
  assert.equal(windows[1]?.closed, true);
});
