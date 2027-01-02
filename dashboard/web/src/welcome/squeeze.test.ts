// The change of card during set-up (squeeze.ts, D-675, D-669): how often the big splash plays on every path, and
// how one card becomes the next.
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
import { goBack, keepOld, signUp, squeezeIn, SQUEEZE_MS } from "./squeeze.ts";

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

test("a set-up that ends without a role: one splash, there", async (t) => {
  const server = new FakeServer();
  server.user = { id: 2, role: null, name: "kim", time_zone_set: false, time_zone_moves_run_hours: false };
  const flow = app(t, server);
  await byPassword(flow);
  await flow.shows("An owner has to give you access.");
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

const OLD = { left: 20, right: 380, top: 100, bottom: 500, width: 360, height: 400 };

/** A card as far as the change asks: it counts what it is told to move. */
function card(moves: Keyframe[][], rect = OLD) {
  const animate = (frames: Keyframe[]) => {
    moves.push(frames);
    return { cancel: () => {} };
  };
  const element = (): Record<string, unknown> => ({ isConnected: true, style: {}, animate, setAttribute: () => {},
    removeAttribute: () => {}, remove: () => {}, querySelectorAll: () => [], classList: { add: () => {} },
    append: () => {}, getBoundingClientRect: () => rect });
  const node = { ...element(), cloneNode: element,
    parentNode: { append: () => {} }, ownerDocument: { createElement: element } };
  return node as unknown as HTMLElement;
}

const points = (frame: Keyframe): [number, number][] =>
  [...String(frame.clipPath).matchAll(/(-?[\d.]+)px (-?[\d.]+)px/g)].map((found) => [Number(found[1]), Number(found[2])]);

/** The middle of the paint's first shape that covers anything. */
const startsAt = (paint: readonly Keyframe[]): number => {
  const xs = points(paint[2]!).map(([x]) => x);
  return (Math.min(...xs) + Math.max(...xs)) / 2;
};

test("a step in set-up: filled, squeezed, drained, the other way round when going back, and not outside it", (t) => {
  vivid(t);
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const moves: Keyframe[][] = [];
  assert.equal(squeezeIn(card(moves), "one"), false, "outside set-up");
  signUp(true);
  assert.equal(squeezeIn(card(moves), "one"), false, "the first card");
  keepOld("one");
  assert.equal(squeezeIn(card(moves), "one"), false, "the same step");
  keepOld("two");
  const taller = { ...OLD, bottom: 700, height: 600 };
  assert.equal(squeezeIn(card(moves, taller), "two"), true);
  assert.equal(moves.length, 4, "the new card, the old one, the outline, the paint");
  const [coming, old, outlines, paint] = moves as [Keyframe[], Keyframe[], Keyframe[], Keyframe[]];
  // the parts of the cards are seen before the fill and after the drain only
  const at = (frames: Keyframe[], opacity: number): number => frames.find((f) => f.opacity === opacity)!.offset!;
  assert.ok(at(old, 0) < at(coming, 1), "the old one is gone before the new one comes");
  assert.ok(coming.every((f) => f.transform === undefined && f.scale === undefined), "nothing is scaled");
  // as many points all through, so that one outline moves into the next, from the old card to the new one
  assert.equal(new Set(outlines.map((f) => points(f).length)).size, 1);
  const low = (frame: Keyframe): number => Math.max(...points(frame).map(([, y]) => y));
  assert.equal(low(outlines[0]!), OLD.bottom);
  assert.equal(low(outlines.at(-1)!), taller.bottom);
  assert.ok(outlines.some((f) => low(f) > taller.bottom), "a small overshoot");
  assert.ok(paint.every((f, i) => i === 0 || f.offset! >= paint[i - 1]!.offset!), "in order");
  const forward = startsAt(paint);
  moves.length = 0;
  goBack();
  keepOld("one");
  // a second press before the first change is over, onto a card of the same size
  assert.equal(squeezeIn(card(moves), "one"), true);
  const same = moves[2]!;
  assert.ok(same.some((f) => String(f.clipPath) !== String(same[0]!.clipPath)), "squeezed all the same");
  assert.ok(forward < 200 && startsAt(moves[3]!) > 200, `${forward} ${startsAt(moves[3]!)}`);
  t.mock.timers.tick(SQUEEZE_MS + 30);
  for (const quiet of ["minimal", "off"] as const) {
    setMotion(quiet);
    moves.length = 0;
    keepOld("two");
    assert.equal(squeezeIn(card(moves), "two"), false);
    assert.equal(moves.length, 0);
  }
});
