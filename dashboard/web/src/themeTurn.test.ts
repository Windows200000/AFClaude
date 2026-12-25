import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { setMotion } from "./motion.ts";
import { THEME_KEY, type MotionSetting, type Theme } from "./theme.ts";
import { covered, holdSticky, pageShapes, turnTheme } from "./themeTurn.ts";

interface Movement {
  readonly frames: Keyframe[];
  readonly options: KeyframeAnimationOptions;
  reversed: number;
  onfinish: (() => void) | null;
  reverse(): void;
  cancel(): void;
}

interface Page {
  readonly attributes: Map<string, string>;
  readonly kept: Map<string, string>;
  readonly movements: Movement[];
  skipped: boolean;
  /** The pictures are taken: the page is redrawn and the transition is ready. */
  ready(): Promise<void>;
  /** The browser takes the pictures away. */
  end(): Promise<void>;
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function browser(motion: MotionSetting, transitions: boolean): Page {
  const attributes = new Map<string, string>();
  const kept = new Map<string, string>();
  const movements: Movement[] = [];
  let ready = (): void => {};
  let end = (): void => {};
  const page: Page = { attributes, kept, movements, skipped: false,
    ready: async () => { ready(); await tick(); },
    end: async () => { end(); await tick(); } };
  const root = {
    setAttribute: (name: string, value: string) => { attributes.set(name, value); },
    removeAttribute: (name: string) => { attributes.delete(name); },
    classList: { add: (name: string) => { attributes.set("class", name); }, remove: () => {} },
    animate: (frames: Keyframe[], options: KeyframeAnimationOptions) => {
      const movement: Movement = { frames, options, reversed: 0, onfinish: null,
        reverse() { this.reversed += 1; }, cancel() {} };
      movements.push(movement);
      return movement;
    },
  };
  const startViewTransition = (update: () => void) => ({
    ready: new Promise<void>((resolve) => { ready = () => { update(); resolve(); }; }),
    finished: new Promise<void>((resolve) => { end = resolve; }),
    skipTransition: () => { page.skipped = true; },
  });
  Object.defineProperty(globalThis, "document", { configurable: true, value: {
    documentElement: root, querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {}, removeEventListener: () => {},
    ...(transitions ? { startViewTransition } : {}),
  } });
  Object.defineProperty(globalThis, "window", { configurable: true, value: { innerWidth: 390, innerHeight: 844 } });
  // the pictures' size: larger than the window, as on a phone with bars of its own
  Object.defineProperty(globalThis, "getComputedStyle", { configurable: true,
    value: () => ({ width: "390px", height: "1000px" }) });
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key: string) => kept.get(key) ?? null, setItem: (key: string, value: string) => { kept.set(key, value); },
  } });
  setMotion(motion);
  return page;
}

const look = (page: Page): [string | undefined, string | undefined] =>
  [page.attributes.get("data-theme"), page.kept.get(THEME_KEY)];

afterEach(() => {
  setMotion(null);
  for (const name of ["document", "window", "localStorage", "getComputedStyle"]) Reflect.deleteProperty(globalThis, name);
});

test("the paint pours from the top left until the page is covered, and drains back to it", () => {
  for (const [w, h] of [[390, 940], [1280, 896]] as const) {
    for (const to of ["light", "dark"] as Theme[]) {
      const way = pageShapes(w, h, to, 3);
      const counts = way.map((shape) => covered(shape, w, h));
      const [first, last] = [counts[0]!, counts.at(-1)!];
      assert.deepEqual(to === "light" ? [first, last] : [last, first], [0, 169], `${w} ${to}`);
      // one outline moves into the next: all have the same number of points
      assert.equal(new Set(way.map((shape) => shape.split(",").length)).size, 1);
      // never more than a few steps without a change to be seen
      for (let at = 6; at < counts.length; at += 1) assert.notEqual(counts[at], counts[at - 6], `${w} ${to} ${at}`);
    }
    // halfway, the top left corner is light and the bottom right one still dark
    const way = pageShapes(w, h, "light", 3);
    const middle = way[Math.round(way.length / 2)]!;
    assert.ok(covered(middle, w / 4, h / 4) === 169 && covered(middle, w, h) < 169);
  }
});

test("a sticking part is held where it is while the pictures stand, and let go after", () => {
  // a top bar stuck at the window's top, 300px down a page on which it starts 40px below the top
  const styles = new Map<string, string>();
  const style = { removeProperty: (name: string) => { styles.delete(name); },
    set position(value: string) { styles.set("position", value); },
    set top(value: string) { styles.set("top", value); },
    set bottom(value: string) { styles.set("bottom", value); } };
  const bar = (position: string) => ({ position, style,
    getBoundingClientRect: () => ({ top: styles.get("position") === "relative"
      ? -260 + parseFloat(styles.get("top") ?? "0") : 0 }) });
  const parts = [bar("sticky"), bar("fixed")];
  Object.defineProperty(globalThis, "document", { configurable: true, value: { querySelectorAll: () => parts } });
  Object.defineProperty(globalThis, "getComputedStyle", { configurable: true,
    value: (part: { position: string }) => part });
  const letGo = holdSticky();
  assert.deepEqual([styles.get("position"), styles.get("top"), styles.get("bottom")], ["relative", "260px", "auto"]);
  assert.equal(parts[0]!.getBoundingClientRect().top, 0);
  letGo();
  assert.equal(styles.size, 0);
});

test("the paint is as large as the pictures, not only the window", async () => {
  const page = browser("vivid", true);
  turnTheme("light");
  await page.ready();
  const last = String(page.movements[0]!.frames.at(-1)!.clipPath);
  assert.equal(covered(last, 390, 1000), 169);
  await page.end();
});

test("to light the new picture is clipped, to dark the old one; the choice is kept at once", async () => {
  for (const [to, part] of [["light", "new"], ["dark", "old"]] as const) {
    const page = browser("vivid", true);
    turnTheme(to);
    assert.equal(page.kept.get(THEME_KEY), to);
    assert.equal(page.attributes.get("data-turn"), to);
    await page.ready();
    assert.equal(page.movements[0]!.options.pseudoElement, `::view-transition-${part}(root)`);
    await page.end();
    assert.deepEqual(look(page), [to, to]);
    assert.equal(page.attributes.has("data-turn"), false);
  }
});

test("pressed again halfway it turns round, and the page follows when it is back", async () => {
  const page = browser("vivid", true);
  turnTheme("light");
  await page.ready();
  turnTheme("dark");
  const [movement] = page.movements;
  assert.equal(movement!.reversed, 1);
  assert.deepEqual(look(page), ["light", "dark"], "the picture under the paint stays until the paint is gone");
  movement!.onfinish!();
  assert.deepEqual(look(page), ["dark", "dark"]);
  await page.end();
  assert.deepEqual(look(page), ["dark", "dark"]);
  // twice more: forwards again
  turnTheme("light");
  await page.ready();
  turnTheme("dark");
  turnTheme("light");
  assert.equal(page.movements[1]!.reversed, 2);
  page.movements[1]!.onfinish!();
  await page.end();
  assert.deepEqual(look(page), ["light", "light"]);
});

test("pressed back before anything is seen, nothing is played", async () => {
  const page = browser("vivid", true);
  turnTheme("light");
  turnTheme("dark");
  await page.ready();
  assert.equal(page.skipped, true);
  assert.equal(page.movements.length, 0);
  await page.end();
  assert.deepEqual(look(page), ["dark", "dark"]);
});

test("minimal crossfades, off changes at once, without View Transitions the colours fade", async () => {
  const calm = browser("minimal", true);
  turnTheme("light");
  assert.equal(calm.attributes.get("data-turn"), "fade");
  await calm.ready();
  assert.deepEqual(calm.movements[0]!.frames, [{ opacity: 0 }, { opacity: 1 }]);
  await calm.end();

  const off = browser("off", true);
  turnTheme("light");
  assert.deepEqual(look(off), ["light", "light"]);
  assert.equal(off.attributes.has("data-turn") || off.attributes.has("class"), false);

  const without = browser("vivid", false);
  turnTheme("light");
  assert.deepEqual(look(without), ["light", "light"]);
  assert.equal(without.attributes.get("class"), "motion-recolor");
});
