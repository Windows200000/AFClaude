import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, test } from "node:test";
import { setMotion } from "./motion.ts";
import { THEME_COLORS, THEME_KEY, type MotionSetting, type Theme } from "./theme.ts";
import { covered, FADE_MS, HOLD_MS, pageShapes, sheetFrames, turnTheme } from "./themeTurn.ts";

interface Movement {
  readonly frames: Keyframe[];
  readonly options: KeyframeAnimationOptions;
  currentTime: number;
  reversed: number;
  onfinish: (() => void) | null;
  reverse(): void;
}

interface Page {
  readonly attributes: Map<string, string>;
  readonly kept: Map<string, string>;
  readonly movements: Movement[];
  /** What lies on the body. */
  readonly added: unknown[];
  /** Runs what waits for the next frame. */
  frame(): void;
}

/** A page on which the turn may do only what is here: anything else it asks of the document, the window or an
 * element is not there and fails. So it cannot touch layout, scrolling or any element of the page. */
function browser(motion: MotionSetting): Page {
  const attributes = new Map<string, string>();
  const kept = new Map<string, string>();
  const movements: Movement[] = [];
  const added: unknown[] = [];
  let waiting: (() => void)[] = [];
  const root = {
    setAttribute: (name: string, value: string) => { attributes.set(name, value); },
    removeAttribute: (name: string) => { attributes.delete(name); },
    classList: { add: (name: string) => { attributes.set("class", name); }, remove: () => {} },
  };
  const sheet = () => {
    const element = {
      className: "", popover: "", style: {} as Record<string, string>, clientWidth: 412, clientHeight: 915,
      setAttribute: () => {},
      showPopover: () => {},
      remove: () => { added.splice(added.indexOf(element), 1); },
      animate: (frames: Keyframe[], options: KeyframeAnimationOptions) => {
        const movement: Movement = { frames, options, currentTime: 0, reversed: 0, onfinish: null,
          reverse() { this.reversed += 1; } };
        movements.push(movement);
        return movement;
      },
    };
    return element;
  };
  Object.defineProperty(globalThis, "document", { configurable: true, value: {
    documentElement: root, querySelector: () => null, createElement: sheet,
    body: { append: (element: unknown) => { added.push(element); } },
  } });
  Object.defineProperty(globalThis, "requestAnimationFrame",
    { configurable: true, value: (run: () => void) => waiting.push(run) });
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key: string) => kept.get(key) ?? null, setItem: (key: string, value: string) => { kept.set(key, value); },
  } });
  setMotion(motion);
  return { attributes, kept, movements, added,
    frame: () => { const now = waiting; waiting = []; for (const run of now) run(); } };
}

const look = (page: Page): [string | undefined, string | undefined] =>
  [page.attributes.get("data-theme"), page.kept.get(THEME_KEY)];

afterEach(() => {
  setMotion(null);
  for (const name of ["document", "localStorage", "requestAnimationFrame"]) Reflect.deleteProperty(globalThis, name);
});

test("the paint pours from the top left until the page is covered", () => {
  for (const [w, h] of [[412, 915], [1280, 896]] as const) {
    const way = pageShapes(w, h, 3);
    const counts = way.map((shape) => covered(shape, w, h));
    assert.deepEqual([counts[0], counts.at(-1)], [0, 169], `${w}`);
    // one outline moves into the next: all have the same number of points
    assert.equal(new Set(way.map((shape) => shape.split(",").length)).size, 1);
    // never more than a few steps without a change to be seen
    for (let at = 6; at < counts.length; at += 1) assert.notEqual(counts[at], counts[at - 6], `${w} ${at}`);
    // halfway, the top left corner is painted and the bottom right one not yet
    const middle = way[Math.round(way.length / 2)]!;
    assert.ok(covered(middle, w / 4, h / 4) === 169 && covered(middle, w, h) < 169);
  }
});

test("the sheet pours, lies over everything while the look changes, and fades; offsets rise", () => {
  const { frames, duration, switchAt } = sheetFrames(pageShapes(412, 915, 3));
  const offsets = frames.map((frame) => frame.offset!);
  assert.ok(offsets.every((offset, at) => at === 0 || offset > offsets[at - 1]!) && offsets.at(-1) === 1);
  assert.equal(switchAt, duration - FADE_MS - HOLD_MS / 2);
  assert.equal(covered(String(frames.at(-1)!.clipPath), 412, 915), 169);
  // only outline and opacity move: nothing is scaled or shifted
  assert.deepEqual(new Set(frames.flatMap((frame) => Object.keys(frame))), new Set(["clipPath", "opacity", "offset"]));
});

test("to light the look changes under the covering sheet; to dark the same runs backwards", () => {
  for (const [to, from, direction] of [["light", "dark", "normal"], ["dark", "light", "reverse"]] as const) {
    const page = browser("vivid");
    page.attributes.set("data-theme", from);
    turnTheme(to);
    const [movement] = page.movements;
    assert.equal(movement!.options.direction, direction);
    assert.equal(page.kept.get(THEME_KEY), to);
    assert.equal(page.added.length, 1);
    assert.equal((page.added[0] as HTMLElement).style.backgroundColor, THEME_COLORS.light);
    const { duration, switchAt } = sheetFrames(pageShapes(412, 915, 3));
    const half = to === "light" ? switchAt / 2 : (duration - switchAt) / 2;
    movement!.currentTime = half;
    page.frame();
    assert.equal(page.attributes.get("data-theme"), from, `${to}: not yet`);
    movement!.currentTime = duration - 1;
    page.frame();
    assert.equal(page.attributes.get("data-theme"), to);
    movement!.onfinish!();
    assert.deepEqual(look(page), [to, to]);
    assert.equal(page.attributes.has("data-turn"), false);
    assert.equal(page.added.length, 0);
  }
});

test("pressed again halfway it turns round, and ends where it began", () => {
  const page = browser("vivid");
  page.attributes.set("data-theme", "dark");
  turnTheme("light");
  turnTheme("dark");
  turnTheme("dark");
  const [movement] = page.movements;
  assert.equal(movement!.reversed, 1);
  assert.equal(page.movements.length, 1);
  assert.deepEqual(look(page), ["dark", "dark"]);
  turnTheme("light");
  turnTheme("dark");
  assert.equal(movement!.reversed, 3);
  movement!.onfinish!();
  assert.deepEqual(look(page), ["dark", "dark"]);
  assert.equal(page.added.length, 0);
});

test("minimal fades the colours and lays no sheet, off changes at once", () => {
  for (const [level, faded] of [["minimal", "motion-recolor"], ["off", undefined]] as const) {
    const theme: Theme = "light";
    const page = browser(level);
    turnTheme(theme);
    assert.deepEqual(look(page), [theme, theme]);
    assert.equal(page.attributes.get("class"), faded);
    assert.equal(page.added.length + page.movements.length, 0);
  }
});

test("the styles of the turn leave the page's layout alone", () => {
  const css = readFileSync(new URL("./styles.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.ok(!css.includes("view-transition-old(root)") && !css.includes("view-transition-new(root)"));
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  // while the page turns, the only thing changed on it is that it does not ease its colours
  const turn = rules.filter(([, selector]) => selector!.includes("data-turn"));
  assert.deepEqual(turn.map(([, , body]) => body!.trim()), ["transition: none !important;"]);
  const sheet = rules.find(([, selector]) => selector!.trim() === ".turn-paint")![2]!;
  assert.match(sheet, /position: fixed;/);
  assert.match(sheet, /pointer-events: none;/);
});
