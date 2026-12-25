// Colour that flows (D-459, guideline "Colour is the first language"): a button's fill is a liquid on its
// `::before` (styles.css, section "flow"). It runs in with an uneven front from where the button was touched
// and drains out as a movement of its own, a second press turns it round where it is. The state counts at
// once: only the paint is late. A button without a state washes in and drains on a press.
//
// How a button takes part: every `button` and `summary` washes by itself. One that stays filled while on has
// the class "flow" (or is one of FILLED) and says so with aria-pressed, aria-checked, aria-current or
// data-on="true"; `--flow-fill` (any background) is its fill and `--flow-ink` its text on it. Nothing else to
// call: the attributes are watched.
import { motionLevel } from "./motion.ts";

export const FLOW_MS = 230;
const MINIMAL_MS = 160;
/** A wash is both movements one after the other. */
const WASH_MS = 320;

export interface Spot {
  readonly x: number;
  readonly y: number;
}

export interface Size {
  readonly w: number;
  readonly h: number;
}

const ROWS = 21;
const STEPS = [0, 0.2, 0.4, 0.6, 0.8, 1];
const OVER = 6;

const px = (value: number): string => `${value.toFixed(1)}px`;
const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));
/** The unevenness of the front at one place (0 to 1 along it) and moment: two slow waves, so it is round
 * like a liquid and not jagged; `seed` makes every flow its own. */
const wobble = (seed: number, place: number, share: number): number =>
  Math.sin(seed + place * 6 + share * 4) * 0.68 + Math.sin(seed * 3 + place * 11 - share * 7) * 0.32;

/** The liquid running in from `from`: two ragged fronts that part from there, the row that was touched first.
 * Always the same number of points, so the browser can move one shape into the next. */
export function floodShapes(size: Size, from: Spot, seed: number): string[] {
  const { w, h } = size;
  const x0 = clamp(from.x, 0, w);
  const y0 = clamp(from.y, 0, h);
  const amp = clamp(h * 0.34, 4, 14);
  return STEPS.map((share) => {
    const front = (side: 1 | -1, row: number): string => {
      const y = -1 + (h + 2) * row / (ROWS - 1);
      const lag = Math.min(0.45, Math.abs(y - y0) / Math.max(h, 1) * 0.45);
      const gone = clamp((share - lag * 0.6) / (1 - lag), 0, 1);
      const reach = (side === 1 ? w - x0 : x0) + OVER + amp;
      // nothing at the start, straight again at the end
      const uneven = wobble(seed + side, row / (ROWS - 1), share) * amp * Math.sin(Math.PI * Math.min(gone, 1));
      return `${px(x0 + side * (gone * reach + uneven * (gone > 0 ? 1 : 0)))} ${px(y)}`;
    };
    const rows = [...Array(ROWS).keys()];
    return `polygon(${[...rows.map((row) => front(1, row)), ...rows.reverse().map((row) => front(-1, row))]
      .join(", ")})`;
  });
}

/** The liquid draining: its surface sinks, waving, first where the button was touched. From full to gone. */
export function drainShapes(size: Size, from: Spot, seed: number): string[] {
  const { w, h } = size;
  const amp = clamp(h * 0.22, 3, 9);
  const tilt = h * 0.8;
  const x0 = clamp(from.x, 0, w);
  return STEPS.map((share) => {
    const surface = [...Array(ROWS).keys()].map((at) => {
      const x = -OVER + (w + 2 * OVER) * at / (ROWS - 1);
      const near = Math.abs(x - x0) / Math.max(w, 1);
      const depth = share === 0 ? -OVER
        : share * (h + tilt + amp) - tilt * Math.min(1, near) + wobble(seed, at / (ROWS - 1), share) * amp * (1 - share);
      return `${px(x)} ${px(clamp(depth, -OVER, h + OVER))}`;
    });
    return `polygon(${[...surface, `${px(w + OVER)} ${px(h + OVER)}`, `${px(-OVER)} ${px(h + OVER)}`].join(", ")})`;
  });
}

// ---- on the page -------------------------------------------------------------

/** What shows its state by being filled. */
const FILLED = ".flow, .option, .nav-link:not(.sw), .verbose-toggle, .filetest-button";
const PRESSED = "button, summary, a[href], [role='button'], .flow";
const STATES = ["aria-pressed", "aria-checked", "aria-current", "data-on", "data-level"];

export const isOn = (value: string | null): boolean => value !== null && value !== "false";

/** The last touch of the screen or the mouse, in the window; null after a key. */
let touched: Spot | null = null;

/** Where in `element` it was touched; a press by key, or one far away, starts at the nearest side. */
function spotIn(box: DOMRect): Spot {
  if (touched === null) return { x: 0, y: box.height / 2 };
  return { x: clamp(touched.x - box.left, 0, box.width), y: clamp(touched.y - box.top, 0, box.height) };
}

interface Flowing {
  readonly animations: readonly Animation[];
  on: boolean;
}

const flowing = new WeakMap<Element, Flowing>();

const pseudo = (element: Element, frames: Keyframe[], duration: number, part: string | null): Animation =>
  element.animate(frames, { duration, easing: "cubic-bezier(0.3, 0.1, 0.3, 1)", fill: "backwards", id: "flow",
    ...(part === null ? {} : { pseudoElement: part }) });

function fillFrames(size: Size, from: Spot, on: boolean): Keyframe[] {
  const seed = Math.random() * 6;
  return (on ? floodShapes(size, from, seed) : drainShapes(size, from, seed)).map((clipPath) => ({ clipPath }));
}

/** Plays the change of `element` to on or off; `part` is the pseudo-element with the liquid (null: the element
 * itself). `inks`: the text's colour before and after. */
export function pour(element: Element, on: boolean, part: string | null, inks?: readonly [string, string],
  from?: Spot): void {
  const level = motionLevel();
  if (level === "off" || typeof element.animate !== "function") return;
  const running = flowing.get(element);
  if (running !== undefined && running.animations.some((animation) => animation.playState === "running")) {
    // a second press: back the way it came, from where it is
    if (running.on !== on) {
      for (const animation of running.animations) animation.reverse();
      running.on = on;
    }
    return;
  }
  const box = element.getBoundingClientRect();
  const size = { w: box.width, h: box.height };
  if (level === "minimal") {
    const fade = [{ clipPath: "none", opacity: on ? 0 : 1 }, { clipPath: "none", opacity: on ? 1 : 0 }];
    flowing.set(element, { animations: [pseudo(element, fade, MINIMAL_MS, part)], on });
    return;
  }
  const animations = [pseudo(element, fillFrames(size, from ?? spotIn(box), on), FLOW_MS, part)];
  // the words change colour as the liquid passes them
  if (inks !== undefined && inks[0] !== inks[1]) {
    animations.push(pseudo(element, [{ color: inks[0] }, { color: inks[0], offset: 0.25 },
      { color: inks[1], offset: 0.6 }, { color: inks[1] }], FLOW_MS, null));
  }
  flowing.set(element, { animations, on });
}

/** A press on a button that keeps no state: the colour washes in and drains. */
export function wash(element: Element): void {
  const level = motionLevel();
  if (level === "off" || typeof element.animate !== "function") return;
  const box = element.getBoundingClientRect();
  const size = { w: box.width, h: box.height };
  const from = spotIn(box);
  if (level === "minimal") {
    pseudo(element, [{ clipPath: "none", opacity: 0 }, { clipPath: "none", opacity: 1 },
      { clipPath: "none", opacity: 0 }], MINIMAL_MS * 2, "::before");
    return;
  }
  const into = fillFrames(size, from, true);
  const out = fillFrames(size, from, false);
  const half = 0.47;
  pseudo(element, [
    ...into.map((frame, at) => ({ ...frame, offset: at / (into.length - 1) * half })),
    // the surface takes over from the fronts while the button is full
    ...out.map((frame, at) => ({ ...frame, offset: 1 - half + at / (out.length - 1) * half })),
  ], WASH_MS, "::before");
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
    if (record.target instanceof Element && !first.has(record.target)) first.set(record.target, record);
  }
  if (motionLevel() === "off") return;
  for (const [element, record] of first) {
    const name = record.attributeName!;
    const old = record.oldValue;
    const value = element.getAttribute(name);
    // a switch with more than two looks: the old colour stays underneath while the new one floods over it
    if (name === "data-level") {
      if (old === null || old === value) continue;
      element.setAttribute("data-from", old);
      const liquid = element.querySelector(".sw-liquid");
      if (liquid !== null) slid(element, liquid);
      continue;
    }
    if (isOn(old) === isOn(value) || !element.matches(FILLED)) continue;
    const before = inkBefore(element, name, old, watch);
    pour(element, isOn(value), "::before", [before, getComputedStyle(element).color]);
  }
}

/** A sliding switch moved: the colour follows the knob from the side it left, and the knob is a drop. */
function slid(element: Element, liquid: Element): void {
  const box = liquid.getBoundingClientRect();
  const knob = element.querySelector(".sw-knob");
  const to = knob?.getBoundingClientRect();
  const fromLeft = to === undefined || to.left + to.width / 2 > box.left + box.width / 2;
  flowing.delete(liquid);
  pour(liquid, true, null, undefined, { x: fromLeft ? 0 : box.width, y: box.height / 2 });
  if (knob !== null && motionLevel() === "vivid") {
    knob.animate([{ transform: "scale(1)" }, { transform: "scale(1.55, 0.72)", offset: 0.4 },
      { transform: "scale(0.9, 1.1)", offset: 0.78 }, { transform: "scale(1)" }], { duration: 300, id: "flow" });
  }
}

function onDown(event: PointerEvent): void {
  touched = { x: event.clientX, y: event.clientY };
}

function onKey(): void {
  touched = null;
}

function onClick(event: Event): void {
  if (!(event.target instanceof Element)) return;
  const element = event.target.closest(PRESSED);
  if (element === null || element.matches(":disabled, [aria-disabled='true'], .sw")) return;
  // what has a state shows its change instead
  if (element.hasAttribute("aria-pressed") || element.hasAttribute("aria-checked")) return;
  wash(element);
}

/** Called by the two browser entry points, after installMotion. */
export function installFlow(): void {
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("keydown", onKey, true);
  // not while capturing: a tap that tipControl.ts holds back or swallows stops there, and only the press that
  // really happens washes
  document.addEventListener("click", onClick);
  const watch = new MutationObserver((records) => changed(records, watch));
  watch.observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: STATES });
}
