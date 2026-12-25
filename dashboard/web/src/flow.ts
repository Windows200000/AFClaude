// Colour that flows (D-459, guideline "Colour is the first language"): a button's fill is a liquid on its
// `::before` (styles.css, section "flow"). It comes in from a corner, the one nearest to the finger, behind a
// wavy, slanted front, and drains back into a corner. It starts with the touch itself, as the look of the
// press, and runs on into the fill once the press counts; a press that becomes a scroll or a hold drains back.
// The state counts at once: only the paint is late.
//
// How a button takes part: every `button` and `summary` washes by itself. One that stays filled while on has
// the class "flow" (or is one of FILLED) and says so with aria-pressed, aria-checked, aria-current or
// data-on="true"; `--flow-fill` (any background) is its fill and `--flow-ink` its text on it. Nothing else to
// call: the attributes are watched.
import { motionLevel } from "./motion.ts";

export interface Spot {
  readonly x: number;
  readonly y: number;
}

export interface Size {
  readonly w: number;
  readonly h: number;
}

/** A corner: 1 for the right and for the bottom. */
export interface Corner {
  readonly right: 0 | 1;
  readonly bottom: 0 | 1;
}

/** How far in the paint is (0 none, 1 all), and how fast, per second. */
export interface Level {
  readonly k: number;
  readonly v: number;
}

const ROWS = 17;
const OVER = 6;
const STEP_MS = 1000 / 120;
/** How far a press alone takes the paint, towards where the press would take it. */
const PRESSED_PART = 0.4;
/** The press starts with a push, so the corner is wet at the very first frame after the touch. */
const PUSH = 4;
/** A finger still down this long is holding, not pressing. */
const HOLD_MS = 420;
const SLOW = 11;
const FAST = 15;

const px = (value: number): string => `${value.toFixed(1)}px`;
const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));

/** The corner nearest to `spot`; a press by key has none and starts at the bottom left. */
export function cornerFor(size: Size, spot: Spot | null): Corner {
  if (spot === null) return { right: 0, bottom: 1 };
  return { right: spot.x > size.w / 2 ? 1 : 0, bottom: spot.y > size.h / 2 ? 1 : 0 };
}

/** The paint in from `corner` as far as `k`: a slanted front, ahead along the corner's edge, with two slow
 * waves on it that run with `time` (seconds). Always the same number of points. */
export function paintShape(size: Size, corner: Corner, k: number, time: number): string {
  const { w, h } = size;
  const slant = Math.min(h * 1.25, w * 0.7);
  // as long as on an ordinary button, or it would tear on a tall sheet
  const bend = Math.min(1, 60 / Math.max(1, h));
  const amp = clamp(h * 0.16, 3, 9) * Math.sin(Math.PI * clamp(k, 0, 1));
  const x = (value: number): string => px(corner.right === 1 ? w - value : value);
  const y = (value: number): string => px(corner.bottom === 1 ? h - value : value);
  const front = [...Array(ROWS).keys()].map((row) => {
    const down = -1 + (h + 2) * row / (ROWS - 1);
    const wave = (Math.sin(down * bend * 0.17 + time * 13) * 0.7 + Math.sin(down * bend * 0.39 - time * 19) * 0.3) * amp;
    const along = -OVER + clamp(k, 0, 1) * (w + slant + 2 * OVER) - slant * clamp(down / h, 0, 1) + wave;
    return `${x(clamp(along, -OVER, w + OVER))} ${y(down)}`;
  });
  return `polygon(${[`${x(-OVER)} ${y(-1)}`, ...front, `${x(-OVER)} ${y(h + 1)}`].join(", ")})`;
}

/** A critically damped spring from `from` to `target`, `ms` after it started: where it is and how fast. */
export function springAt(from: Level, target: number, omega: number, ms: number): Level {
  const t = ms / 1000;
  const a = from.k - target;
  const b = from.v + omega * a;
  const fade = Math.exp(-omega * t);
  return { k: target + (a + b * t) * fade, v: (b - omega * (a + b * t)) * fade };
}

/** The spring's way, one level per step, until it rests. */
export function spring(from: Level, target: number, omega: number): Level[] {
  const way = [from];
  for (let at = 1; at < 90; at += 1) {
    const next = springAt(from, target, omega, at * STEP_MS);
    way.push(next);
    if (Math.abs(next.k - target) < 0.012 && Math.abs(next.v) < 0.25) break;
  }
  way.push({ k: target, v: 0 });
  return way;
}

/** All the way in and out again: what a button without a state does when pressed. */
export function washWay(from: Level): Level[] {
  const into = spring(from, 1, FAST + 2);
  const full = into.findIndex((level) => level.k > 0.95);
  const front = into.slice(0, full < 0 ? into.length : full + 1);
  return [...front, ...spring({ k: 1, v: 0 }, 0, SLOW).slice(1)];
}

// ---- on the page -------------------------------------------------------------

/** What shows its state by being filled. */
const FILLED = ".flow, .option, .nav-link:not(.sw), .verbose-toggle, .filetest-button";
const PRESSED = "button, summary, a[href], [role='button'], .flow";
const STATES = ["aria-pressed", "aria-checked", "aria-current", "data-on", "data-pressing"];

export const isOn = (value: string | null): boolean => value !== null && value !== "false";

const onNow = (element: Element): boolean => element.matches(FILLED)
  && ["aria-pressed", "aria-checked", "aria-current", "data-on"].some((name) => isOn(element.getAttribute(name)));

interface Flowing {
  readonly way: readonly Level[];
  readonly animations: readonly Animation[];
  readonly corner: Corner;
  /** Where it is going: 0, 1 or the part a press takes it. */
  readonly target: number;
}

const flowing = new WeakMap<Element, Flowing>();

/** The paint of `element` now; `rest` where nothing moves it. */
function levelOf(element: Element, rest: number): Level {
  const running = flowing.get(element);
  const first = running?.animations[0];
  if (first === undefined || first.playState === "idle") return { k: rest, v: 0 };
  const at = clamp(Math.round(Number(first.currentTime ?? 0) / STEP_MS), 0, running!.way.length - 1);
  return first.playState === "finished" ? { k: running!.way.at(-1)!.k, v: 0 } : running!.way[at]!;
}

interface Play {
  readonly corner: Corner;
  /** Stays as it ends until something else moves it. */
  readonly stays?: boolean;
  /** The words' colour with none of the paint and with all of it. */
  readonly inks?: readonly [string, string] | undefined;
}

/** Runs the paint of `element`'s `part` (null: the element itself) along `way`. */
function play(element: Element, part: string | null, way: readonly Level[], { corner, stays, inks }: Play): void {
  const running = flowing.get(element);
  for (const animation of running?.animations ?? []) animation.cancel();
  const box = element.getBoundingClientRect();
  const size = { w: box.width, h: box.height };
  const start = performance.now() / 1000;
  const options: KeyframeAnimationOptions = { duration: (way.length - 1) * STEP_MS, id: "flow",
    ...(stays === true ? { fill: "forwards" as const } : {}) };
  const minimal = motionLevel() === "minimal";
  const frames = way.map(({ k }, at): Keyframe => minimal ? { clipPath: "none", opacity: clamp(k, 0, 1) }
    : { clipPath: paintShape(size, corner, k, start + at * STEP_MS / 1000), opacity: 1 });
  const animations = [element.animate(frames, { ...options, ...(part === null ? {} : { pseudoElement: part }) })];
  // the words change colour as the liquid passes them
  if (inks !== undefined && inks[0] !== inks[1]) {
    animations.push(element.animate(way.map(({ k }) => ({ color: inks[k > 0.55 ? 1 : 0] })), options));
  }
  flowing.set(element, { way, animations, corner, target: way.at(-1)!.k });
}

/** The corner of a movement under way stays its own: paint never jumps across a button. */
function cornerOf(element: Element, level: Level): Corner {
  const running = flowing.get(element);
  if (running !== undefined && level.k > 0.02 && level.k < 0.98) return running.corner;
  const box = element.getBoundingClientRect();
  return cornerFor({ w: box.width, h: box.height },
    touched === null ? null : { x: touched.x - box.left, y: touched.y - box.top });
}

/** Plays the change of `element` to on or off, from wherever its paint is; `part` is the pseudo-element with the
 * liquid. `inks`: the text's colour before and after. */
export function pour(element: Element, on: boolean, part: string | null, inks?: readonly [string, string]): void {
  if (motionLevel() === "off" || typeof element.animate !== "function") return;
  const level = levelOf(element, on ? 0 : 1);
  play(element, part, spring(level, on ? 1 : 0, FAST), { corner: cornerOf(element, level),
    // none, then all
    inks: inks === undefined ? undefined : on ? inks : [inks[1], inks[0]] });
}

/** A press on a button that keeps no state: the colour fills it and drains. */
export function wash(element: Element): void {
  if (motionLevel() === "off" || typeof element.animate !== "function") return;
  const level = levelOf(element, 0);
  play(element, "::before", washWay(level), { corner: cornerOf(element, level) });
}

/** The colour of the words as they would be with the old value: the attribute is put back for a look. */
function inkBefore(element: Element, name: string, old: string | null, watch: MutationObserver): string {
  const now = element.getAttribute(name);
  const set = (value: string | null): void => value === null ? element.removeAttribute(name)
    : element.setAttribute(name, value);
  set(old);
  const ink = getComputedStyle(element).color;
  set(now);
  watch.takeRecords();
  return ink;
}

function changed(records: readonly MutationRecord[], watch: MutationObserver): void {
  // one change per element: the value from before the first record of it
  const first = new Map<Element, MutationRecord>();
  for (const record of records) {
    if (!(record.target instanceof Element)) continue;
    const held = first.get(record.target);
    if (held === undefined || held.attributeName === "data-pressing") first.set(record.target, record);
  }
  if (motionLevel() === "off") return;
  for (const [element, record] of first) {
    const name = record.attributeName!;
    if (name === "data-pressing") {
      // the held-back tap was dropped, or has just been passed on (then the click came first)
      if (press?.element === element && !element.hasAttribute(name)) letGo();
      continue;
    }
    const old = record.oldValue;
    const value = element.getAttribute(name);
    if (isOn(old) === isOn(value) || !element.matches(FILLED)) continue;
    // the change the press was waiting for
    if (press?.element === element) {
      clearTimeout(press.timer);
      press = null;
    }
    const before = inkBefore(element, name, old, watch);
    pour(element, isOn(value), "::before", [before, getComputedStyle(element).color]);
  }
}

// ---- the press -----------------------------------------------------------------

/** The last touch of the screen or the mouse, in the window; null after a key. */
let touched: Spot | null = null;

/** The press under way: the button, where it rests and whether the finger is still on it. */
let press: { readonly element: Element; readonly rest: number; down: boolean;
  timer?: ReturnType<typeof setTimeout> | undefined } | null = null;

const pressable = (target: unknown): Element | null => {
  const element = target instanceof Element ? target.closest(PRESSED) : null;
  return element === null || element.matches(":disabled, [aria-disabled='true'], .sw") ? null : element;
};

/** The press came to nothing (a scroll, a hold, a press that changes nothing): the paint goes back. */
function letGo(): void {
  if (press === null) return;
  const { element, rest, down } = press;
  clearTimeout(press.timer);
  const level = levelOf(element, rest);
  // stays while the finger is on it: the style sheet's own look for a press must not come back
  play(element, "::before", spring(level, rest, SLOW), { corner: cornerOf(element, level), stays: down });
  if (!down) press = null;
}

/** Waits a moment for the click that a press should end in. */
function expect(ms: number): void {
  if (press === null) return;
  clearTimeout(press.timer);
  press.timer = setTimeout(() => {
    // tipControl.ts is holding the tap back: it says when it has decided
    if (press !== null && !press.element.hasAttribute("data-pressing")) letGo();
  }, ms);
}

function onDown(event: PointerEvent): void {
  touched = { x: event.clientX, y: event.clientY };
  const element = pressable(event.target);
  if (press !== null && press.element !== element) {
    press.down = false;
    letGo();
  }
  if (element === null || motionLevel() === "off" || typeof element.animate !== "function") return;
  const rest = onNow(element) ? 1 : 0;
  clearTimeout(press?.timer);
  press = { element, rest, down: true };
  const level = levelOf(element, rest);
  const target = rest === 1 ? 1 - PRESSED_PART : PRESSED_PART;
  const push = target > level.k ? Math.max(level.v, PUSH) : Math.min(level.v, -PUSH);
  play(element, "::before", spring({ k: level.k, v: push }, target, SLOW), { corner: cornerOf(element, level),
    stays: true });
  press.timer = setTimeout(letGo, HOLD_MS);
}

function onUp(): void {
  if (press === null) return;
  press.down = false;
  expect(120);
}

function onCancel(): void {
  if (press === null) return;
  press.down = false;
  letGo();
}

function onKey(): void {
  touched = null;
}

function onClick(event: Event): void {
  const element = pressable(event.target);
  if (element === null) return;
  const own = press?.element === element ? press : null;
  if (own !== null) {
    clearTimeout(own.timer);
    press = null;
  }
  // what has a state shows its change instead; where none comes, the paint goes back
  if (element.matches(FILLED) && STATES.some((name) => name !== "data-pressing" && element.hasAttribute(name))
    || element.hasAttribute("aria-pressed") || element.hasAttribute("aria-checked")) {
    if (own === null) return;
    press = own;
    own.timer = setTimeout(letGo, 120);
    return;
  }
  wash(element);
}

/** Called by the two browser entry points, after installMotion. */
export function installFlow(): void {
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("pointerup", onUp, true);
  document.addEventListener("pointercancel", onCancel, true);
  document.addEventListener("keydown", onKey, true);
  // not while capturing: a tap that tipControl.ts holds back or swallows stops there, and only the press that
  // really happens washes
  document.addEventListener("click", onClick);
  const watch = new MutationObserver((records) => changed(records, watch));
  watch.observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: STATES });
}
