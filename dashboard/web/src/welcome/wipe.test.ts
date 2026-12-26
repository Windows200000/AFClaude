// The change of card during set-up (wipe.ts, D-669): how often the big splash plays on every path, and
// which way the cards wipe.
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { h } from "preact";
import { App } from "../app.ts";
import { setMotion } from "../motion.ts";
import { SetupDemo, SignInDemo, type Answer } from "../preview/previewAuth.ts";
import { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { created, asserted } from "../testing/passkeys.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import type { NavigationEnv } from "../router.ts";
import { sendingNow } from "./pool.ts";
import { keepOld, signUp, wipeBack, wipeIn, WIPE_MS } from "./wipe.ts";

/** The fake page lets no submit bubble to the card: this says what the real one says there, before each
 * send, so that a splash on the way would be seen. */
const send = (page: ReturnType<typeof mount>, values: Record<string, string>): Promise<void> => {
  sendingNow();
  return page.send(values);
};

/** Gives the fake page what the paint needs, and counts the splashes. */
function count(page: ReturnType<typeof mount>): { splashes: number } {
  const seen = { splashes: 0 };
  const context: unknown = new Proxy(() => context, { get: (_, name) => name === Symbol.toPrimitive ? () => 0 : context,
    set: () => true, apply: () => context });
  const make = page.document.createElement.bind(page.document);
  page.document.createElement = (name: string): FakeElement => {
    const made = make(name);
    if (name === "canvas") Object.assign(made, { getContext: () => context });
    return made;
  };
  Object.assign(page.document.body, { append: (...nodes: FakeElement[]) => {
    for (const node of nodes) {
      if (node.className === "welcome-splash") seen.splashes += 1;
      page.document.body.insertBefore(node, null);
    }
  } });
  Object.assign((globalThis as unknown as { window: object }).window,
    { innerWidth: 400, innerHeight: 800, addEventListener: () => {} });
  Object.assign(globalThis, { requestAnimationFrame: () => 0, cancelAnimationFrame: () => {} });
  return seen;
}

function vivid(t: TestContext): void {
  setMotion("vivid");
  signUp(false);
  t.after(() => {
    signUp(false);
    setMotion(null);
  });
}

const nothing = (): void => {};
const NEXT = { onProject: nothing, onSettings: nothing, onColors: nothing, onSkip: nothing };

/** The setup link's address of the real app, over the faked server. */
function app(t: TestContext, server = new FakeServer()) {
  vivid(t);
  let path = "/setup";
  let hash = "made-up-link-token";
  const env: NavigationEnv = { pathname: () => path, pushState: (next) => { path = next; },
    replaceState: (next) => { path = next; }, onPopState: () => () => {},
    takeFragment: () => {
      const taken = hash;
      hash = "";
      return taken;
    } };
  const credentials = { create: async () => created(), get: async () => asserted() };
  const page = mount(h(App, { env, client: server.client(), credentials }));
  const seen = count(page);
  const shows = (text: string): Promise<void> => page.until(() => page.text().includes(text));
  return { server, page, seen, shows };
}

/** Name and password, the app's code, the recovery codes; then the sign-in and its code. */
async function byPassword(flow: ReturnType<typeof app>): Promise<void> {
  const { page, shows, seen } = flow;
  const LONG = `${PASSWORD} and more`;
  await shows("Use a password instead");
  await page.press(page.button("Use a password instead"));
  await send(page, { username: "alex", password: LONG });
  await shows("Step 2 of 3");
  await send(page, { code: TOTP });
  await shows("Save your recovery codes");
  const saved = page.field("saved");
  saved.checked = true;
  saved.dispatch("change");
  await page.press(page.button("Done"));
  await shows("Password");
  await send(page, { username: "alex", password: PASSWORD });
  await shows("Enter your code");
  assert.equal(seen.splashes, 0, "none on the way");
  await send(page, { code: TOTP });
}

for (const kind of ["first_owner", "reset"] as const) {
  test(`${kind} link by password: one splash, on the way into the dashboard`, async (t) => {
    const server = new FakeServer();
    server.link = { state: "open", kind, username: kind === "reset" ? "alex" : null };
    const flow = app(t, server);
    await byPassword(flow);
    await flow.shows("What's next?");
    assert.equal(flow.seen.splashes, 0);
    await flow.page.press(flow.page.button("Go to the dashboard"));
    await flow.page.until(() => !flow.page.text().includes("What's next?"));
    await new Promise((done) => setTimeout(done, 20));
    assert.equal(flow.seen.splashes, 1);
  });
}

test("by passkey: one splash, on the way into the dashboard", async (t) => {
  const flow = app(t);
  await flow.shows("Save a passkey");
  await send(flow.page, { username: "alex" });
  await flow.shows("Your passkey is saved");
  await flow.page.press(flow.page.button("Sign in"));
  await flow.shows("Password");
  await flow.page.press(flow.page.button("Sign in with a passkey"));
  await flow.shows("What's next?");
  assert.equal(flow.seen.splashes, 0);
  await flow.page.press(flow.page.button("Go to the dashboard"));
  await new Promise((done) => setTimeout(done, 20));
  assert.equal(flow.seen.splashes, 1);
});

test("a set-up that ends with no access yet: one splash, there", async (t) => {
  const server = new FakeServer();
  server.user = { id: 2, role: null, name: "kim", time_zone_set: false, time_zone_moves_run_hours: false };
  const flow = app(t, server);
  await byPassword(flow);
  await flow.shows("No access yet");
  assert.equal(flow.seen.splashes, 1);
});

test("the preview's set-up: one splash, after What's next", async (t) => {
  vivid(t);
  const page = mount(h(SetupDemo, { answer: "new" satisfies Answer, next: NEXT }));
  const seen = count(page);
  await send(page, { username: "alex" });
  await page.until(() => page.text().includes("Your passkey is saved"));
  await page.press(page.button("Sign in"));
  await page.until(() => page.text().includes("Where may chats run?"));
  await page.press(page.button("Continue"));
  await page.until(() => page.text().includes("What's next?"));
  assert.equal(seen.splashes, 0);
  await page.press(page.button("Go to the dashboard"));
  assert.equal(seen.splashes, 1);
});

test("plain sign-in keeps its splashes, also after a set-up was left", async (t) => {
  vivid(t);
  signUp(true);
  const page = mount(h(SignInDemo, { answer: "works", onSignedIn: nothing }));
  const seen = count(page);
  await send(page, { username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  assert.equal(seen.splashes, 1);
});

/** A card as far as the wipe asks: it counts what it is told to move. */
function card(moves: Keyframe[][]) {
  const rect = { left: 20, right: 380, top: 100, bottom: 500, width: 360, height: 400 };
  const animate = (frames: Keyframe[]) => {
    moves.push(frames);
    return { cancel: () => {} };
  };
  const element = (): Record<string, unknown> => ({ isConnected: true, style: {}, animate, setAttribute: () => {},
    removeAttribute: () => {}, remove: () => {}, querySelectorAll: () => [], classList: { add: () => {} },
    getBoundingClientRect: () => rect });
  const node = { ...element(), cloneNode: element,
    parentNode: { append: () => {} }, ownerDocument: { createElement: element } };
  return node as unknown as HTMLElement;
}

/** Where the new card's first frame leaves it: all of it to the right of the seam, or to the left. */
const firstSide = (moves: Keyframe[][]): number =>
  Number(/polygon\((-?[\d.]+)px/.exec(String(moves[0]![0]!.clipPath))![1]);

test("a step in set-up wipes once, the other way round when going back, and not outside it", (t) => {
  vivid(t);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const moves: Keyframe[][] = [];
  assert.equal(wipeIn(card(moves), "one", "#111"), false, "outside set-up");
  signUp(true);
  assert.equal(wipeIn(card(moves), "one", "#111"), false, "the first card");
  keepOld("one");
  assert.equal(wipeIn(card(moves), "one", "#111"), false, "the same step");
  keepOld("two");
  assert.equal(wipeIn(card(moves), "two", "#222"), true);
  assert.equal(moves.length, 3, "the new card, the old one, the band");
  const forward = firstSide(moves);
  moves.length = 0;
  wipeBack();
  keepOld("one");
  // a second press before the first wipe is over
  assert.equal(wipeIn(card(moves), "one", "#111"), true);
  assert.ok(forward > 0 && firstSide(moves) < 0, `${forward} ${firstSide(moves)}`);
  t.mock.timers.tick(WIPE_MS + 30);
  for (const quiet of ["minimal", "off"] as const) {
    setMotion(quiet);
    moves.length = 0;
    keepOld("two");
    assert.equal(wipeIn(card(moves), "two", "#222"), false);
    assert.equal(moves.length, 0);
  }
});
