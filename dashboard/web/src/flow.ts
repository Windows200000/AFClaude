// Colour that flows (D-459, guideline "Colour is the first language"): a button's fill is a liquid on its
// `::before` (styles.css, section "flow"). It oozes in from a corner, the one nearest to the finger (ooze.ts),
// and leaves forward. One movement (D-498): it starts with the touch and simply goes on; the click changes
// nothing in it, and a press that becomes a scroll or a hold recedes. Where a choice moves from one button to
// another, it is one liquid: out of the old on the side facing the new, into the new from the side facing the
// old. The state counts at once: only the paint is late.
//
// How a button takes part: every `button` and `summary` washes by itself. One that stays filled while on has
// the class "flow" (or is one of FILLED) and says so with aria-pressed, aria-checked, aria-current or
// data-on="true"; `--flow-fill` (any background) is its fill and `--flow-ink` its text on it. One that is
// always filled, in the colour of its state (class "toned"), says the state with data-tone, and the one a press
// leads to with data-next. A group of which only one is ever chosen says so with data-one (or is a
// radiogroup), so that the choice can start leaving with the touch. Nothing else to call: the attributes are
// watched.
import { motionLevel } from "./motion.ts";
import { cornerFor, duration, empty, flowWay, full, gone, liquid, overMiddle, shapes, sideFacing, STEP_MS,
  type Liquid, type Origin, type Paint, type Spot } from "./ooze.ts";

/** A finger still down this long is holding, not pressing. */
const HOLD_MS = 420;
/** A click may take this long to change the state before it counts as one that changes nothing. */
const CHANGE_MS = 500;
/** The calm version: a short fade. */
const FADE_MS = 160;
/** A wash's back edge waits this share of the time before it follows. */
const TRAIL = 0.26;
const WASH_LONGEST = 1200;
/** The new choice starts this long after the old one begins to leave. */
export const FOLLOW_MS = 60;

const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));

// ---- on the page -------------------------------------------------------------

/** What shows its state by being filled. */
const FILLED = ".flow, .option, .nav-link:not(.sw), .verbose-toggle, .filetest-button";
const PRESSED = "button, summary, a[href], [role='button'], .flow";
const ON = ["aria-pressed", "aria-checked", "aria-current", "data-on"];
const STATES = [...ON, "data-tone", "data-pressing"];
/** A group of which one is chosen; the last two only say what belongs together. */
const ONE = "[data-one], [role='radiogroup']";
const GROUP = `${ONE}, [role='group'], [role='tablist'], nav`;

export const isOn = (value: string | null): boolean => value !== null && value !== "false";

const onNow = (element: Element): boolean => element.matches(FILLED)
  && ON.some((name) => isOn(element.getAttribute(name)));

const groupOf = (element: Element): Element | null => element.closest(GROUP) ?? element.parentElement;

/** Where a movement leads: filled, back to nothing, or out at the far side. */
type Goal = "full" | "empty" | "gone";

/** The two colours of a toned button's change: the paint's, and the one it runs over. */
interface Tones {
  readonly over: string;
  readonly under: string;
}

interface Flowing {
  readonly of: Liquid;
  readonly way: readonly Paint[];
  /** The calm version's opacity, step by step. */
  readonly levels: readonly number[];
  readonly goal: Goal;
  readonly delay: number;
  readonly tones?: Tones | undefined;
  readonly animations: Animation[];
}

const flowing = new WeakMap<Element, Flowing>();
let seed = 1;

/** The movement of `element` that is still to be seen, and the step it is at. */
function under(element: Element): { readonly running: Flowing; readonly at: number } | null {
  const running = flowing.get(element);
  const first = running?.animations[0];
  if (running === undefined || first === undefined || first.playState === "idle") return null;
  const done = first.playState === "finished";
  // one that has ended stays in sight only where it was made to
  if (done && !["forwards", "both"].includes(first.effect?.getTiming().fill ?? "")) return null;
  const last = running.way.length - 1;
  const at = done ? last : clamp(Math.round((Number(first.currentTime ?? 0) - running.delay) / STEP_MS), 0, last);
  return { running, at };
}

interface Ask {
  /** The pseudo-element with the liquid; null: the element itself. */
  readonly part: string | null;
  readonly goal: Goal;
  /** Where the paint is if nothing moves it. */
  readonly rest: Goal;
  /** Stays as it ends until something else moves it. */
  readonly stays?: boolean;
  /** The words' colour with none of the paint and with all of it. */
  readonly inks?: readonly [string, string] | undefined;
  readonly tones?: Tones | undefined;
  /** The side a choice flows from; without one, the corner nearest the finger. */
  readonly from?: Origin | undefined;
  readonly delay?: number | undefined;
}

const STILL = { full, empty, gone };

/** The words change colour as the paint passes under them. */
function inkFrames(running: Pick<Flowing, "of" | "way" | "levels">, calm: boolean, inks: readonly [string, string]):
Keyframe[] {
  return running.way.map((paint, at) => ({
    color: inks[(calm ? running.levels[at]! > 0.5 : overMiddle(running.of, paint)) ? 1 : 0] }));
}

/** Moves the paint of `element` to `goal`, from wherever it is. */
function play(element: Element, { part, goal, rest, stays, inks, tones, from: side, delay = 0 }: Ask): void {
  const now = under(element);
  for (const animation of flowing.get(element)?.animations ?? []) animation.cancel();
  const calm = motionLevel() === "minimal";
  const box = element.getBoundingClientRect();
  // a toned button's paint keeps inside its see-through borders
  const inset = element.matches(".toned") ? (box.height - element.clientHeight) / 2 : 0;
  const size = { w: box.width, h: box.height - 2 * inset };
  seed += 1;
  // a liquid under way keeps its shape and where it came from: paint never jumps across a button
  const at = touched === null ? null : { x: touched.x - box.left, y: touched.y - box.top - inset };
  // (one that is all but gone out is as good as none)
  const fresh = now === null || now.running.goal === "gone" && now.at > now.running.way.length / 2
    && !overMiddle(now.running.of, now.running.way[now.at]!);
  const of = fresh ? liquid(size, side ?? cornerFor(size, at), seed + Math.floor(performance.now())) : now.running.of;
  // one that goes out starts anew behind the button, never from the far side
  const from = fresh ? STILL[now === null ? rest : "empty"](of) : now.running.way[now.at]!;
  const level = fresh ? (now === null && rest === "full" ? 1 : 0) : now.running.levels[now.at]!;
  const trail = goal === "gone" && rest !== "full" ? TRAIL : 0;
  const ms = calm ? FADE_MS : Math.min(WASH_LONGEST, duration(size) * (trail === 0 ? 1 : 1.3));
  const way = flowWay(of, from, STILL[goal](of), ms, seed, trail);
  const to = goal === "full" ? 1 : 0;
  const levels = way.map((_, step) => {
    const x = step / (way.length - 1);
    const eased = 1 - (1 - x) ** 2;
    // the calm wash comes and goes
    return trail === 0 ? level + (to - level) * eased : Math.max(level * (1 - x), Math.sin(Math.PI * x));
  });
  const wait = calm ? 0 : delay;
  const options: KeyframeAnimationOptions = { duration: (way.length - 1) * STEP_MS, id: "flow", delay: wait,
    fill: stays === true ? "both" : "backwards" };
  const paint = tones === undefined ? {} : { backgroundColor: tones.over };
  const frames: Keyframe[] = calm ? levels.map((opacity) => ({ clipPath: "none", opacity, ...paint }))
    : shapes(of, way).map((clipPath) => ({ clipPath, opacity: 1, ...paint }));
  const animations = [element.animate(frames, { ...options, ...(part === null ? {} : { pseudoElement: part }) })];
  const running: Flowing = { of, way, levels, goal, delay: wait, tones, animations };
  if (inks !== undefined && inks[0] !== inks[1]) animations.push(element.animate(inkFrames(running, calm, inks), options));
  if (tones !== undefined) {
    animations.push(element.animate(way.map(() => ({ backgroundColor: tones.under })), options));
  }
  flowing.set(element, running);
}

/** Plays the change of `element` to on or off, from wherever its paint is; `part` is the pseudo-element with the
 * liquid. `inks`: the text's colour before and after. `choice`: it flows from or to another button. */
export function pour(element: Element, on: boolean, part: string | null, inks?: readonly [string, string],
  choice?: { readonly from: Origin; readonly delay: number }): void {
  if (motionLevel() === "off" || typeof element.animate !== "function") return;
  play(element, { part, goal: on ? "full" : "gone", rest: on ? "empty" : "full", from: choice?.from,
    delay: choice?.delay,
    // none of the paint, then all of it
    inks: inks === undefined ? undefined : on ? inks : [inks[1], inks[0]] });
}

/** A press on a button that keeps no state: the colour oozes over it and on, out at the far side. */
export function wash(element: Element, stays = false): void {
  if (motionLevel() === "off" || typeof element.animate !== "function") return;
  play(element, { part: "::before", goal: "gone", rest: "empty", stays });
}

/** The words' colour if `name` had the value `value`: the attribute is put there for a look. */
function peek(element: Element, name: string, value: string | null, watch: MutationObserver | null,
  read: (style: CSSStyleDeclaration) => string = (style) => style.color): string {
  const now = element.getAttribute(name);
  const set = (next: string | null): void => next === null ? element.removeAttribute(name)
    : element.setAttribute(name, next);
  set(value);
  const seen = read(getComputedStyle(element));
  set(now);
  watch?.takeRecords();
  return seen;
}

/** A toned button's colour and words' colour in the state `value`: from its variables, which no running
 * movement changes. */
function toneOf(element: Element, value: string | null, watch: MutationObserver | null):
{ readonly ink: string; readonly tone: string } {
  const read = (name: string): string => peek(element, "data-tone", value, watch,
    (style) => style.getPropertyValue(name).trim());
  return { ink: read("--tone-ink"), tone: read("--tone") };
}

/** A toned button from the state `from` to the state `to`, as they look. */
function retone(element: Element, from: ReturnType<typeof toneOf>, to: ReturnType<typeof toneOf>, stays: boolean): void {
  const running = under(element)?.running;
  // back to what is still showing round the paint: that paint recedes
  if (running?.tones !== undefined && to.tone === running.tones.under) {
    play(element, { part: "::before", goal: "empty", rest: "empty", stays, tones: running.tones,
      inks: [to.ink, from.ink] });
    return;
  }
  play(element, { part: "::before", goal: "full", rest: "empty", stays, tones: { over: to.tone, under: from.tone },
    inks: [from.ink, to.ink] });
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
  const turned: { readonly element: Element; readonly name: string; readonly old: string | null;
    readonly on: boolean }[] = [];
  for (const [element, record] of first) {
    const name = record.attributeName!;
    if (name === "data-pressing") {
      // the held-back tap was dropped, or has just been passed on (then the click came first)
      if (press?.element === element && !element.hasAttribute(name)) letGo();
      continue;
    }
    const old = record.oldValue;
    const value = element.getAttribute(name);
    if (name === "data-tone" ? old === value : isOn(old) === isOn(value) || !element.matches(FILLED)) continue;
    turned.push({ element, name, old, on: name !== "data-tone" && isOn(value) });
  }
  // the change the press was waiting for: what the finger started simply goes on
  const foreseen = new Set<Element>();
  const waiting = press;
  const hit = turned.find((one) => one.element === waiting?.element);
  if (waiting !== null && hit !== undefined) {
    const value = hit.element.getAttribute(hit.name);
    clearTimeout(waiting.timer);
    press = null;
    if (waiting.to === value || hit.name !== "data-tone" && waiting.to !== null && isOn(waiting.to) === isOn(value)) {
      for (const element of [waiting.element, waiting.partner]) {
        if (element === undefined) continue;
        release(element);
        foreseen.add(element);
      }
    }
  }
  for (const { element, name, old, on } of turned) {
    if (foreseen.has(element)) continue;
    if (name === "data-tone") {
      retone(element, toneOf(element, old, watch), toneOf(element, element.getAttribute(name), watch), false);
      continue;
    }
    // the choice moving from one button of a group to another
    const group = groupOf(element);
    const others = turned.filter((one) => one.on !== on && one.name !== "data-tone" && groupOf(one.element) === group);
    const same = turned.filter((one) => one.on === on && one.name !== "data-tone" && groupOf(one.element) === group);
    const choice = others.length === 1 && same.length === 1
      ? { from: sideOf(on ? others[0]!.element : element, on ? element : others[0]!.element),
        delay: on ? FOLLOW_MS : 0 }
      : undefined;
    pour(element, on, "::before", [peek(element, name, old, watch), getComputedStyle(element).color], choice);
  }
}

const sideOf = (old: Element, next: Element): Origin => {
  const box = (element: Element) => {
    const { left, top, width, height } = element.getBoundingClientRect();
    return { left, top, w: width, h: height };
  };
  return sideFacing(box(old), box(next));
};

// ---- the press -----------------------------------------------------------------

/** The last touch of the screen or the mouse, in the window; null after a key. */
let touched: Spot | null = null;

interface Press {
  readonly element: Element;
  /** Where its paint goes back to if the press comes to nothing. */
  readonly rest: Goal;
  /** The value of the state the movement under way leads to; null where the button keeps none. */
  readonly to: string | null;
  /** The chosen button the choice is leaving. */
  readonly partner?: Element | undefined;
  down: boolean;
  timer?: ReturnType<typeof setTimeout> | undefined;
}

/** The press under way. */
let press: Press | null = null;
let watching: MutationObserver | null = null;

const pressable = (target: unknown): Element | null => {
  const element = target instanceof Element ? target.closest(PRESSED) : null;
  return element === null || element.matches(":disabled, [aria-disabled='true'], .sw") ? null : element;
};

/** Once it has counted, the movement no longer holds on to its end. */
function release(element: Element): void {
  for (const animation of flowing.get(element)?.animations ?? []) animation.effect?.updateTiming({ fill: "backwards" });
}

/** Takes the paint of `element` back to where it rests. */
function recede(element: Element, rest: Goal, stays: boolean): void {
  const running = under(element)?.running;
  if (running === undefined) return;
  const ink = running.tones === undefined ? undefined : getComputedStyle(element).color;
  play(element, { part: "::before", goal: running.tones === undefined ? rest : "empty", rest, stays,
    tones: running.tones, inks: ink === undefined ? undefined : [ink, ink] });
}

/** The press came to nothing (a scroll, a hold, a press that changes nothing): the paint recedes. */
function letGo(): void {
  if (press === null) return;
  const { element, partner, rest, down } = press;
  clearTimeout(press.timer);
  press = null;
  // stays while the finger is on it: the style sheet's own look for a press must not come back
  recede(element, rest, down);
  if (partner !== undefined) recede(partner, "full", false);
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

/** Starts what a press on `element` will most likely do, and says what to expect of it. */
function start(element: Element): Press | null {
  if (element.matches(".toned")) {
    const next = element.getAttribute("data-next");
    if (next === null) return null;
    retone(element, toneOf(element, element.getAttribute("data-tone"), watching), toneOf(element, next, watching), true);
    return { element, rest: "empty", to: next, down: true };
  }
  const name = ON.find((held) => element.hasAttribute(held))
    ?? (element.matches(".nav-link:not(.sw)") ? "aria-current" : null);
  if (name === null) {
    wash(element, true);
    return { element, rest: "empty", to: null, down: true };
  }
  const on = onNow(element);
  const group = element.closest(ONE) ?? (element.matches(".nav-link") ? element.closest("nav") : null);
  // what is chosen already stays chosen
  if (on && (group !== null || element.getAttribute("role") === "radio" || name === "aria-current")) return null;
  const to = on ? "false" : name === "aria-current" ? "page" : "true";
  const filled = element.matches(FILLED);
  const inks = filled ? [getComputedStyle(element).color, peek(element, name, to, watching)] as const : undefined;
  const partner = on || group === null ? undefined
    : [...group.querySelectorAll(FILLED)].find((other) => other !== element && onNow(other));
  const from = partner === undefined ? undefined : sideOf(partner, element);
  if (partner !== undefined) {
    const held = ON.find((attribute) => isOn(partner.getAttribute(attribute)))!;
    const ink = getComputedStyle(partner).color;
    const off = peek(partner, held, held === "aria-current" ? null : "false", watching);
    play(partner, { part: "::before", goal: "gone", rest: "full", stays: true, inks: [off, ink], from });
  }
  play(element, { part: "::before", goal: on ? "gone" : "full", rest: on ? "full" : "empty", stays: true,
    inks: inks === undefined ? undefined : on ? [inks[1], inks[0]] : inks, from,
    delay: partner === undefined ? 0 : FOLLOW_MS });
  return { element, rest: on ? "full" : "empty", to, partner, down: true };
}

function onDown(event: PointerEvent): void {
  touched = { x: event.clientX, y: event.clientY };
  const element = pressable(event.target);
  if (press !== null) {
    if (press.element !== element) press.down = false;
    letGo();
  }
  if (element === null || motionLevel() === "off" || typeof element.animate !== "function") return;
  press = start(element);
  if (press !== null) press.timer = setTimeout(letGo, HOLD_MS);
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
  if (own === null) {
    // a press by key: what has a state shows its change by itself
    if (!element.matches(".toned") && !ON.some((name) => element.hasAttribute(name))) wash(element);
    return;
  }
  clearTimeout(own.timer);
  // a wash is on its way already; what has a state waits for the change, without which the paint goes back
  if (own.to === null) {
    release(element);
    press = null;
  } else {
    own.down = false;
    own.timer = setTimeout(letGo, CHANGE_MS);
  }
}

/** Called by the two browser entry points, after installMotion. */
export function installFlow(): void {
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("pointerup", onUp, true);
  document.addEventListener("pointercancel", onCancel, true);
  document.addEventListener("keydown", onKey, true);
  // not while capturing: a tap that tipControl.ts holds back or swallows stops there, and only the press that
  // really happens counts
  document.addEventListener("click", onClick);
  const watch = new MutationObserver((records) => changed(records, watch));
  watch.observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: STATES });
  watching = watch;
}
