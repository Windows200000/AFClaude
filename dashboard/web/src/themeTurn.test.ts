import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, test } from "node:test";
import { ownLooks } from "./components/pageCopy.ts";
import { setMotion } from "./motion.ts";
import { THEME_KEY, type MotionSetting, type Theme } from "./theme.ts";
import { clipFrames, covered, pageShapes, turnTheme } from "./themeTurn.ts";

interface Movement {
  readonly frames: Keyframe[];
  readonly options: KeyframeAnimationOptions;
  currentTime: number;
  reversed: number;
  onfinish: (() => void) | null;
  effect: { setKeyframes(frames: Keyframe[]): void };
  reverse(): void;
}

/** A node of a page: only what the turn may ask of the document is here; anything else is not there and fails. */
class El {
  readonly attributes = new Map<string, string>();
  readonly style: Record<string, string> = {};
  children: El[] = [];
  parent: El | null = null;
  inert = false;
  popover = "";
  className = "";
  value = "";
  checked = false;
  scrollTop = 0;
  scrollLeft = 0;
  offsetWidth = 412;
  readonly localName: string;
  readonly page: Page;
  constructor(localName: string, page: Page) { this.localName = localName; this.page = page; }
  append(...more: El[]) { for (const one of more) { one.parent = this; this.children.push(one); } }
  replaceChildren(...more: El[]) { this.children = []; this.append(...more); }
  remove() { this.parent?.children.splice(this.parent.children.indexOf(this), 1); }
  get parentElement() { return this.parent; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0 }; }
  setAttribute(name: string, value: string) { this.attributes.set(name, value); }
  getAttribute(name: string) { return this.attributes.get(name) ?? null; }
  hasAttribute(name: string) { return this.attributes.has(name); }
  removeAttribute(name: string) { this.attributes.delete(name); }
  contains(other: El): boolean { return other === this || this.children.some((child) => child.contains(other)); }
  modal = false;
  matches(state: string) { return this.modal && state === ":modal"; }
  querySelectorAll(): El[] { return this.children.flatMap((child) => [child, ...child.querySelectorAll()]); }
  cloneNode(): El {
    const clone = new El(this.localName, this.page);
    for (const [name, value] of this.attributes) clone.attributes.set(name, value);
    clone.append(...this.children.map((child) => child.cloneNode()));
    return clone;
  }
  showPopover() {}
  hidePopover() {}
  /** Movements of its own, as a style sheet starts them on a new element. */
  getAnimations(): { id?: string; finish(): void; cancel(): void }[] { return this.className === "turn-page" ? this.page.entrances : []; }
  animate(frames: Keyframe[], options: KeyframeAnimationOptions): Movement {
    const movement: Movement = { frames, options, currentTime: 0, reversed: 0, onfinish: null,
      effect: { setKeyframes: (next: Keyframe[]) => { frames.splice(0, frames.length, ...next); } },
      reverse() { this.reversed += 1; } };
    this.page.movements.push(movement);
    return movement;
  }
}

interface Page {
  readonly root: El;
  readonly body: El;
  readonly kept: Map<string, string>;
  readonly movements: Movement[];
  readonly scrolled: { x: number; y: number };
  readonly entrances: { id?: string; finish(): void; cancel(): void }[];
  readonly heard: Map<string, (event: { target: unknown }) => void>;
  /** The copies lying over the page. */
  copies(): El[];
  /** Runs what waits for the next frame. */
  frame(): void;
}

function browser(motion: MotionSetting): Page {
  const kept = new Map<string, string>();
  const heard = new Map<string, (event: { target: unknown }) => void>();
  let waiting: (() => void)[] = [];
  const page = {
    kept, heard, movements: [] as Movement[], scrolled: { x: 0, y: 0 }, entrances: [] as { id?: string; finish(): void; cancel(): void }[],
    copies: () => page.body.children.filter((one) => one.className === "turn-page"),
    frame: () => { const now = waiting; waiting = []; for (const run of now) run(); },
  } as unknown as Page & { root: El; body: El };
  page.root = new El("html", page);
  page.body = new El("body", page);
  const shell = new El("div", page);
  const field = new El("input", page);
  field.setAttribute("id", "name-field");
  field.setAttribute("name", "who");
  field.value = "typed";
  shell.append(field);
  page.body.append(shell);
  Object.assign(page.root, { classList: { add: (name: string) => { page.root.setAttribute("class", name); },
    remove: () => {} } });
  const define = (name: string, value: unknown) => Object.defineProperty(globalThis, name, { configurable: true, value });
  define("document", { documentElement: page.root, body: page.body, querySelector: () => null,
    createElement: (tag: string) => new El(tag, page),
    addEventListener: (name: string, run: (event: { target: unknown }) => void) => { heard.set(name, run); },
    removeEventListener: (name: string) => { heard.delete(name); } });
  define("window", { get scrollX() { return page.scrolled.x; }, get scrollY() { return page.scrolled.y; },
    innerHeight: 800 });
  Object.assign(page.root, { clientWidth: 412 });
  define("getComputedStyle", () => ({ height: "915px", backgroundColor: "rgba(0, 0, 0, 0.6)" }));
  define("requestAnimationFrame", (run: () => void) => waiting.push(run));
  define("localStorage", { getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => { kept.set(key, value); } });
  setMotion(motion);
  return page;
}

/** The paint begins once the frame that answers the press is on the screen. */
function press(page: Page, next: Theme): void {
  turnTheme(next);
  page.frame();
  page.frame();
}

const look = (page: Page): [string | null, string | undefined] =>
  [page.root.getAttribute("data-theme"), page.kept.get(THEME_KEY)];

afterEach(() => {
  setMotion(null);
  for (const name of ["document", "window", "getComputedStyle", "localStorage", "requestAnimationFrame"]) {
    Reflect.deleteProperty(globalThis, name);
  }
});

test("the paint pours from the top left until the page is covered", () => {
  for (const [w, h] of [[412, 915], [1280, 896]] as const) {
    const way = pageShapes(w, h, 3);
    const counts = way.map((shape) => covered(shape, w, h));
    assert.deepEqual([counts[0], counts.at(-1)], [0, 169], `${w}`);
    // one outline moves into the next: all have the same number of points
    assert.equal(new Set(way.map((shape) => shape.split(",").length)).size, 1);
    // never more than a few steps without a change to be seen (but for the closing one)
    for (let at = 6; at < counts.length - 1; at += 1) assert.notEqual(counts[at], counts[at - 6], `${w} ${at}`);
    // halfway, the top left corner is painted and the bottom right one not yet
    const middle = way[Math.round(way.length / 2)]!;
    assert.ok(covered(middle, w / 4, h / 4) === 169 && covered(middle, w, h) < 169);
  }
});

test("the clip is the outline seen from the page's origin, and only the clip moves", () => {
  const way = pageShapes(412, 915, 3);
  const frames = clipFrames(way, 0, 700);
  assert.deepEqual(new Set(frames.flatMap((frame) => Object.keys(frame))), new Set(["clipPath"]));
  const first = (shape: string) => shape.slice(8, -1).split(", ")[0]!.split(" ").map(parseFloat);
  const [plain, moved] = [first(way[3]!), first(String(frames[3]!.clipPath))];
  assert.ok(Math.abs(moved[0]! - plain[0]!) < 0.11 && Math.abs(moved[1]! - plain[1]! - 700) < 0.11);
});

test("a light copy of the page lies over it: inert, unread, without ids and names, with what was typed", () => {
  const page = browser("vivid");
  page.root.setAttribute("data-theme", "dark");
  press(page, "light");
  const [copy] = page.copies();
  assert.equal(copy!.getAttribute("data-theme"), "light");
  assert.equal(copy!.getAttribute("aria-hidden"), "true");
  assert.ok(copy!.inert);
  const field = copy!.querySelectorAll().find((one) => one.localName === "input")!;
  assert.deepEqual([field.getAttribute("id"), field.getAttribute("name"), field.value], [null, null, "typed"]);
  page.movements[0]!.onfinish!();
});

test("where the copy lays the page out lower, its flow is moved until it stands on the live one", () => {
  const page = browser("vivid");
  page.root.setAttribute("data-theme", "dark");
  const [shell] = page.body.children as [El];
  const [field] = shell.children as [El];
  // two more places seen beside it: one stands as the field does, the other otherwise by itself
  const beside = new El("p", page);
  const odd = new El("span", page);
  shell.append(beside, odd);
  Object.assign(beside, { getBoundingClientRect: () => ({ left: 12, top: 200, width: 300, height: 20 }) });
  Object.assign(odd, { getBoundingClientRect: () => ({ left: 12, top: 300, width: 300, height: 20 }) });
  // as on the owner's phone: what is seen stands 28 px lower in the copy than on the page
  Object.assign(field, { getBoundingClientRect: () => ({ left: 12, top: 100, width: 300, height: 40 }) });
  const clone = shell.cloneNode.bind(shell);
  shell.cloneNode = () => {
    const made = clone();
    Object.assign(made.children[0]!, { getBoundingClientRect: () =>
      ({ left: 12, top: 128 + (parseFloat(made.style["top"] ?? "") || 0), width: 300, height: 40 }) });
    for (const [at, top] of [[1, 228], [2, 390]] as const) {
      Object.assign(made.children[at]!, { getBoundingClientRect: () =>
        ({ left: 12, top: top + (parseFloat(made.style["top"] ?? "") || 0), width: 300, height: 20 }) });
    }
    return made;
  };
  const added = new El("div", page);
  added.setAttribute("id", "added-by-the-host");
  Object.assign(added, { getBoundingClientRect: () => ({ left: 200, top: 700, width: 200, height: 28 }) });
  page.body.append(added);
  Object.defineProperty(globalThis, "getComputedStyle", { configurable: true, value: (of: El) =>
    ({ height: "915px", position: of === added ? "fixed" : "static" }) });
  press(page, "light");
  const [copy] = page.copies();
  const [first, second] = copy!.children as [El, El];
  assert.deepEqual([first.style["position"], first.style["top"]], ["relative", "-28px"]);
  // a fixed part that had its place from its id stays where it is seen, and is not moved with the flow
  assert.deepEqual([second.style["position"], second.style["top"]], ["fixed", "700px"]);
  page.frame();
  assert.equal(first.style["top"], "-28px");
  // a style taken over anew from the live part loses the place: it is found again, not added twice
  delete first.style["top"];
  page.frame();
  assert.equal(first.style["top"], "-28px");
  page.movements[0]!.onfinish!();
});

test("an open popup deep in the page is pinned in the copy, with its dimming under it", () => {
  const page = browser("vivid");
  const dialog = new El("dialog", page);
  dialog.modal = true;
  Object.assign(dialog, { getBoundingClientRect: () => ({ left: 16, top: 300, width: 380, height: 200 }) });
  page.body.children[0]!.append(dialog);
  press(page, "light");
  const [shade, rest] = page.copies()[0]!.children;
  assert.deepEqual([shade!.className, shade!.style.backgroundColor], ["turn-backdrop", "rgba(0, 0, 0, 0.6)"]);
  const double = rest!.querySelectorAll().find((one) => one.localName === "dialog")!;
  assert.deepEqual([double.style.position, double.style.top], ["fixed", "300px"]);
  page.movements[0]!.onfinish!();
});

test("a part that works its look out by script makes its own double, again after a change, and undoes it", () => {
  const page = browser("vivid");
  const made: string[] = [];
  let undone = 0;
  const part = page.body.children[0]!;
  ownLooks.set(part as unknown as Element, (double, theme) => {
    made.push(theme);
    (double as unknown as El).setAttribute("data-made", theme);
    return () => { undone += 1; };
  });
  page.root.setAttribute("data-theme", "dark");
  press(page, "light");
  assert.equal(page.copies()[0]!.children[0]!.getAttribute("data-made"), "light");
  assert.deepEqual([made, undone], [["light"], 0]);
  page.movements[0]!.onfinish!();
  assert.equal(undone, 1);
});

test("what would play again on the copy stands at its end; what has none is stopped", () => {
  const page = browser("vivid");
  const done: string[] = [];
  page.entrances.push({ finish: () => { done.push("finished"); }, cancel: () => { done.push("cancelled"); } },
    { finish: () => { throw new Error("endless"); }, cancel: () => { done.push("cancelled"); } });
  page.entrances.push({ id: "theme", finish: () => { done.push("the paint itself"); }, cancel: () => {} });
  press(page, "light");
  page.frame();
  assert.deepEqual([...new Set(done)], ["finished", "cancelled"]);
  page.movements[0]!.onfinish!();
});

test("to light the live page stays dark under the pour; to dark it is dark at once under the whole copy", () => {
  for (const [to, from, direction] of [["light", "dark", "normal"], ["dark", "light", "reverse"]] as const) {
    const page = browser("vivid");
    page.root.setAttribute("data-theme", from);
    press(page, to);
    const [movement] = page.movements;
    assert.equal(movement!.options.direction, direction);
    assert.equal(page.kept.get(THEME_KEY), to);
    assert.equal(page.copies().length, 1);
    page.frame();
    assert.equal(page.root.getAttribute("data-theme"), "dark", `${to}: the live page under the copy`);
    movement!.onfinish!();
    assert.deepEqual(look(page), [to, to]);
    assert.equal(page.root.hasAttribute("data-turn"), false);
    assert.equal(page.copies().length, 0);
    assert.equal(page.heard.size, 0);
  }
});

test("scrolling during the change keeps the paint on the window", () => {
  const page = browser("vivid");
  press(page, "light");
  const [movement] = page.movements;
  const before = String(movement!.frames[3]!.clipPath);
  page.scrolled.y = 300;
  page.heard.get("scroll")!({ target: (globalThis as { document: unknown }).document });
  assert.notEqual(String(movement!.frames[3]!.clipPath), before);
  movement!.onfinish!();
});

test("pressed again halfway it turns round, and ends where it began", () => {
  for (const [from, to] of [["dark", "light"], ["light", "dark"]] as const) {
    const page = browser("vivid");
    page.root.setAttribute("data-theme", from);
    press(page, to as Theme);
    turnTheme(from);
    turnTheme(from);
    const [movement] = page.movements;
    assert.equal(movement!.reversed, 1);
    assert.equal(page.movements.length, 1);
    assert.equal(page.kept.get(THEME_KEY), from);
    movement!.onfinish!();
    assert.deepEqual(look(page), [from, from]);
    assert.equal(page.copies().length, 0);
  }
});

test("the press is answered before the page is copied; pressed back by then, nothing is poured", () => {
  const page = browser("vivid");
  page.root.setAttribute("data-theme", "dark");
  turnTheme("light");
  assert.deepEqual([page.copies().length, page.kept.get(THEME_KEY)], [0, "light"]);
  page.frame();
  assert.equal(page.copies().length, 0);
  turnTheme("dark");
  page.frame();
  assert.deepEqual([page.copies().length, page.movements.length, ...look(page)], [0, 0, "dark", "dark"]);
  press(page, "light");
  assert.equal(page.copies().length, 1);
  page.movements[0]!.onfinish!();
});

test("minimal fades the colours and lays no copy, off changes at once", () => {
  for (const [level, faded] of [["minimal", "motion-recolor"], ["off", null]] as const) {
    const page = browser(level);
    turnTheme("light");
    assert.deepEqual(look(page), ["light", "light"]);
    assert.equal(page.root.getAttribute("class"), faded);
    assert.equal(page.copies().length + page.movements.length, 0);
  }
});

test("the copy's styles: in the page's coordinates, every light rule holds in it, and it takes no press", () => {
  const css = readFileSync(new URL("./styles.css", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.ok(!css.includes("view-transition-old(root)") && !css.includes("view-transition-new(root)"));
  // a rule for the light look that names the root alone would be missing in the copy
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)];
  for (const [, selector] of rules) {
    if (selector!.includes('[data-theme="light"]')) assert.ok(selector!.includes(".turn-page"), selector);
  }
  const turn = rules.filter(([, selector]) => selector!.includes("data-turn"));
  assert.deepEqual(turn.map(([, , body]) => body!.trim()), ["transition: none !important;"]);
  const copy = rules.find(([, selector]) => selector!.trim() === ".turn-page")![2]!;
  assert.match(copy, /position: absolute;/);
  assert.match(copy, /pointer-events: none;/);
});
