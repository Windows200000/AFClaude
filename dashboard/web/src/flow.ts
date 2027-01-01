// Colour that flows (D-459, guideline "Colour is the first language"): a button's fill is a liquid on its
// `::before` (styles.css, section "flow"). Each button has a spot of its own on its edge (D-517, ooze.ts): the
// paint oozes out from there and drains back into it. One movement (D-498): it starts with the touch and simply
// goes on; the click changes nothing in it, and a press that becomes a scroll or a hold recedes. Where a choice
// moves from one button to another, it is one liquid: out of the old on the side facing the new, into the new
// from the side facing the old. A button that becomes usable or unusable fills or drains the same way (D-518).
// The state counts at once: only the paint is late. A button that opens something stays filled while that is
// open, and a one-off press splats where it was pressed (splat.ts). Only Vivid has this paint: under "minimal" and
// "off" nothing here moves a thing, and the style sheet says how a button looks (D-628).
//
// How a button takes part: every `button` and `summary` washes by itself. One that stays filled while on has
// the class "flow" (or is one of FILLED) and says so with aria-pressed, aria-checked, aria-current or
// data-on="true"; one that opens something says aria-expanded (a `summary` needs nothing); `--flow-fill` (any background) is its fill and `--flow-ink` its text on it. One that is
// always filled, in the colour of its state (class "toned"), says the state with data-tone, and the one a press
// leads to with data-next. A group of which only one is ever chosen says so with data-one (or is a
// radiogroup), so that the choice can start leaving with the touch. A button's spot hangs on its class and its own
// name: give one whose words change with its state a fixed `data-spot`; `data-side` gives it a whole side. Nothing
// else to call: the attributes are watched.
import { installLeave } from "./leave.ts";
import { motionLevel } from "./motion.ts";
import { duration, empty, flowWay, full, gone, holeShapes, liquid, overMiddle, PAINT_PACE, paintMs, shapes, sideFacing, SPOTS, STEP_MS, washWay,
  type Liquid, type Origin, type Paint, type Side, type Spot } from "./ooze.ts";
import { splat, SPLAT_MS } from "./splat.ts";

/** A finger still down this long is holding, not pressing. */
const HOLD_MS = 420;
/** A click may take this long to change the state before it counts as one that changes nothing. */
const CHANGE_MS = 500;
const WASH_LONGEST = paintMs(1400);
/** The new choice starts this long after the old one begins to leave. */
export const FOLLOW_MS = paintMs(60);

const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));

// ---- on the page -------------------------------------------------------------

/** A block's cover without paint of its own (shapes.ts, D-674): the block's colour is the one that moves. */
const COVER = ".block-link--bare";
/** What shows its state by being filled. */
const FILLED = `.flow, .option, .nav-link:not(.sw), .verbose-toggle, .filetest-button, [aria-expanded]:not(${COVER}), summary`;
const PRESSED = "button, summary, a[href], [role='button'], .flow";
const ON = ["aria-pressed", "aria-checked", "aria-current", "data-on", "aria-expanded"];
const UNUSABLE = ["disabled", "aria-disabled"];
// `open` is a `details`' own: its `summary` is what opens it
const STATES = [...ON, ...UNUSABLE, "data-tone", "data-pressing", "open"];
/** A group of which one is chosen; the last two only say what belongs together. */
const ONE = "[data-one], [role='radiogroup']";
const GROUP = `${ONE}, [role='group'], [role='tablist'], nav`;

export const isOn = (value: string | null): boolean => value !== null && value !== "false";

/** The value of the state `name` of `element`; a `summary`'s "open" is its `details`'. */
const stateOf = (element: Element, name: string): string | null =>
  (name === "open" ? element.parentElement! : element).getAttribute(name);

const onNow = (element: Element): boolean => element.matches(FILLED) && (element.matches("summary")
  ? element.parentElement?.hasAttribute("open") === true : ON.some((name) => isOn(element.getAttribute(name))));

const groupOf = (element: Element): Element | null => element.closest(GROUP) ?? element.parentElement;

// ---- a button's own spot -------------------------------------------------------

/** What `element` is, whatever stands around it: its class and its own name. `data-spot` is for one whose words
 * change with its state, else its name, address or words say it (without the counts). */
function nameOf(element: Element): string {
  const get = (name: string): string | null => element.getAttribute(name);
  const name = get("data-spot") ?? (get("name") === null ? null : `${get("name")!}=${get("value") ?? ""}`)
    ?? get("href") ?? get("aria-label") ?? element.textContent ?? "";
  return `${get("class")?.split(" ")[0] ?? ""} ${name.replace(/\d+/g, "")}`;
}

/** The spot of `element` (D-517), from what it is: the same at every press, after the page is drawn again, after
 * a reload and whatever comes or goes around it. */
export function spotOf(element: Element): Spot {
  let hash = 2166136261;
  for (const letter of nameOf(element)) hash = Math.imul(hash ^ letter.charCodeAt(0), 16777619) >>> 0;
  return SPOTS[(hash >>> 13) % SPOTS.length]!;
}

/** Where the paint of `element` comes from: the side it says with `data-side` (On / Paused, D-641), else its spot. */
const originOf = (element: Element): Origin => element.getAttribute("data-side") as Side | null ?? spotOf(element);

// ---- the movement --------------------------------------------------------------

/** Where a movement leads: filled, back to nothing, out at the far side, or over it and back. */
type Goal = "full" | "empty" | "gone" | "wash";

/** The two colours of a toned button's change: the paint's, and the one it runs over. */
interface Tones {
  readonly over: string;
  readonly under: string;
}

interface Flowing {
  readonly of: Liquid;
  readonly way: readonly Paint[];
  readonly goal: Goal;
  readonly delay: number;
  readonly tones?: Tones | undefined;
  /** The two looks between which a change of usable or not runs. */
  readonly look?: Look | undefined;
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
  /** The side a choice flows from; without one, the button's own spot. */
  readonly from?: Origin | undefined;
  readonly delay?: number | undefined;
  readonly look?: Look | undefined;
}

const STILL = { full, empty, gone, wash: empty };

/** The words change colour as the paint passes under them. */
function inkFrames(running: Pick<Flowing, "of" | "way">, inks: readonly [string, string]): Keyframe[] {
  return running.way.map((paint) => ({ color: inks[overMiddle(running.of, paint) ? 1 : 0] }));
}

/** Moves the paint of `element` to `goal`, from wherever it is. */
function play(element: Element, { part, goal, rest, stays, inks, tones, look, from: side, delay = 0 }: Ask): void {
  let now = under(element);
  // a press's wash is not where a change of usable or not goes on from
  if (look !== undefined && now?.running.look === undefined) now = null;
  for (const animation of flowing.get(element)?.animations ?? []) animation.cancel();
  splats.get(element)?.cancel();
  // switched away from Vivid with paint under way: it is gone, the style sheet's look stands
  if (motionLevel() !== "vivid") return;
  const box = element.getBoundingClientRect();
  // a toned button's paint keeps inside its see-through borders
  const inset = element.matches(".toned") ? (box.height - element.clientHeight) / 2 : 0;
  const size = { w: box.width, h: box.height - 2 * inset };
  seed += 1;
  // a liquid under way keeps its shape and where it came from: paint never jumps across a button
  // (one that is all but gone out is as good as none)
  const fresh = now === null || now.running.goal === "gone" && now.at > now.running.way.length / 2
    && !overMiddle(now.running.of, now.running.way[now.at]!);
  const of = fresh ? liquid(size, side ?? originOf(element), seed + Math.floor(performance.now())) : now!.running.of;
  // one that goes out starts anew behind the button, never from the far side
  const from = fresh ? STILL[now === null ? rest : "empty"](of) : now!.running.way[now!.at]!;
  const ms = Math.min(WASH_LONGEST, duration(size) * (goal === "wash" ? 1.3 : 1));
  const way = goal === "wash" ? washWay(of, from, ms, seed) : flowWay(of, from, STILL[goal](of), ms, seed);
  const options: KeyframeAnimationOptions = { duration: (way.length - 1) * STEP_MS, id: "flow", delay,
    fill: stays === true ? "both" : "backwards" };
  const paint = tones === undefined ? {} : { backgroundColor: tones.over };
  const frames: Keyframe[] = shapes(of, way).map((clipPath) => ({ clipPath, opacity: 1, ...paint }));
  const animations = [element.animate(frames, { ...options, ...(part === null ? {} : { pseudoElement: part }) })];
  const running: Flowing = { of, way, goal, delay, tones, look, animations };
  if (inks !== undefined && inks[0] !== inks[1]) animations.push(element.animate(inkFrames(running, inks), options));
  if (tones !== undefined) {
    const edge = look === undefined ? {} : { borderColor: look.edge };
    animations.push(element.animate(way.map(() => ({ backgroundColor: tones.under, ...edge })), options));
  }
  flowing.set(element, running);
}

/** Plays the change of `element` to on or off, from wherever its paint is; `part` is the pseudo-element with the
 * liquid. `inks`: the text's colour before and after. `choice`: it flows from or to another button. */
export function pour(element: Element, on: boolean, part: string | null, inks?: readonly [string, string],
  choice?: { readonly from: Origin; readonly delay: number }): void {
  if (motionLevel() !== "vivid" || typeof element.animate !== "function") return;
  // switched off it drains back where it came from; a choice leaves for the next one
  play(element, { part, goal: on ? "full" : choice === undefined ? "empty" : "gone", rest: on ? "empty" : "full",
    from: choice?.from,
    delay: choice?.delay,
    // none of the paint, then all of it
    inks: inks === undefined ? undefined : on ? inks : [inks[1], inks[0]] });
}

/** The colour oozes over `element` and back: a button without a ground of its own that becomes usable or not. */
export function wash(element: Element): void {
  play(element, { part: "::before", goal: "wash", rest: "empty" });
}

// ---- a change of status (D-565) ------------------------------------------------

/** How much of the way in has gone when the hole opens: the two overlap, so the paint never stands still. */
const HOLE_FROM = 0.6;
/** How long the hole takes, as a share of the way in. */
const HOLE_TAKES = 0.8;

/** Paint of `color` oozes over `host` from its spot and runs on into its edges, all round: a hole opens in the
 * middle and grows until only the outline is left. Each change is a layer of its own, gone at its end, so that
 * a second one soon after starts over the first and nothing jumps. */
export function pourOut(host: HTMLElement, color: string): void {
  if (motionLevel() !== "vivid" || typeof host.animate !== "function") return;
  const box = host.getBoundingClientRect();
  if (box.width === 0) return;
  const layer = host.ownerDocument.createElement("span");
  layer.className = "flow";
  layer.style.setProperty("--flow-fill", color);
  host.appendChild(layer);
  const size = { w: box.width, h: box.height };
  const options = { id: "flow", pseudoElement: "::before" };
  seed += 1;
  const own = seed + Math.floor(performance.now());
  const of = liquid(size, spotOf(host), own);
  const ms = duration(size);
  const way = shapes(of, flowWay(of, empty(of), full(of), ms, own));
  layer.animate(way.map((clipPath) => ({ clipPath })),
    { ...options, duration: (way.length - 1) * STEP_MS, fill: "forwards" });
  const holes = holeShapes(size, ms * HOLE_TAKES, own + 1);
  const last = layer.animate(holes.map((clipPath) => ({ clipPath })),
    { id: "flow", duration: (holes.length - 1) * STEP_MS, delay: ms * HOLE_FROM, fill: "both" });
  const gone = (): void => layer.remove();
  last.onfinish = gone;
  last.oncancel = gone;
}

// ---- a one-off press ------------------------------------------------------------

const splats = new WeakMap<Element, Animation>();

/** Splats on `element` where it was pressed, `at` in the window; a press by key has no place and takes the
 * button's own spot. */
export function splash(element: Element, at: Spot | null): void {
  if (motionLevel() !== "vivid" || typeof element.animate !== "function") return;
  splats.get(element)?.cancel();
  const box = element.getBoundingClientRect();
  if (box.width === 0) return;
  const own = spotOf(element);
  seed += 1;
  const paths = splat({ w: box.width, h: box.height }, at === null
    ? { x: clamp(own.x * box.width, 12, box.width - 12), y: clamp(own.y * box.height, 10, box.height - 10) }
    : { x: at.x - box.left, y: at.y - box.top }, seed + Math.floor(performance.now()));
  // it lands, spreads a little and soaks in
  // in the button's own colour; its faint press tint would hardly be seen on a phone
  const tint = getComputedStyle(element).getPropertyValue("--flow-fill").trim() === ""
    ? { backgroundColor: "color-mix(in srgb, currentColor 55%, transparent)" } : {};
  const frames = paths.map((clipPath, index) => ({ clipPath, ...tint, opacity: [1, 1, 0.85, 0][index]!,
    offset: [0, 0.15, 0.65, 1][index]! }));
  splats.set(element, element.animate(frames, { duration: SPLAT_MS, id: "flow", pseudoElement: "::before" }));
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

/** A toned button from the state `old` to the state `next`; returns where its paint was before. One with a side
 * of its own (On / Paused, D-641) is painted in the colour of "on": it fills from that side and drains back there.
 * Any other oozes the new colour over the old. */
function retone(element: Element, old: string | null, next: string | null, watch: MutationObserver | null,
  stays: boolean): Goal {
  const from = toneOf(element, old, watch);
  const to = toneOf(element, next, watch);
  const sided = element.getAttribute("data-side") !== null;
  const running = under(element)?.running;
  // back to what is still showing round the paint: that paint recedes
  const back = !sided && running?.tones !== undefined && to.tone === running.tones.under;
  const drains = sided && old === "ok";
  const rest: Goal = drains ? "full" : "empty";
  play(element, { part: "::before", goal: drains || back ? "empty" : "full", rest, stays,
    tones: back ? running.tones : drains ? { over: from.tone, under: to.tone } : { over: to.tone, under: from.tone },
    inks: drains || back ? [to.ink, from.ink] : [from.ink, to.ink] });
  return rest;
}

// ---- usable or not -------------------------------------------------------------

/** A button's two looks: the paint and the words on it, and what it stands on without the paint. */
interface Look {
  readonly over: string;
  readonly under: string;
  readonly inks: readonly [string, string];
  /** The border without the paint: the paint covers it. */
  readonly edge: string;
  /** Whether the usable button is the one with the paint. */
  readonly painted: boolean;
}

const usableBy = (read: (name: string) => string | null): boolean =>
  read("disabled") === null && read("aria-disabled") !== "true";

const clear = (colour: string): boolean => colour === "transparent" || /[,/] ?0\)$/.test(colour);

/** The looks of `element` usable and not, read by putting the other attributes there for a moment; null where both
 * stand on the same. */
function looks(element: HTMLElement, old: ReadonlyMap<string, string | null>, usable: boolean,
  watch: MutationObserver | null): Look | null {
  const eased = element.style.transition;
  // or what is read would still be on its way from the old look
  element.style.transition = "none";
  const read = () => {
    const style = getComputedStyle(element);
    return { ground: style.backgroundColor, ink: style.color, edge: style.borderTopColor };
  };
  const next = read();
  const now = new Map(UNUSABLE.map((name) => [name, element.getAttribute(name)]));
  const put = (values: ReadonlyMap<string, string | null>): void => {
    for (const [name, value] of values) {
      if (value === null) element.removeAttribute(name);
      else element.setAttribute(name, value);
    }
  };
  put(new Map([...now, ...old]));
  const before = read();
  put(now);
  // flush before the easing is back
  void getComputedStyle(element).backgroundColor;
  element.style.transition = eased;
  watch?.takeRecords();
  const [on, off] = usable ? [next, before] : [before, next];
  if (on.ground === off.ground) return null;
  const painted = !clear(on.ground);
  const [over, bare] = painted ? [on, off] : [off, on];
  return { over: over.ground, under: bare.ground, inks: [bare.ink, over.ink], edge: bare.edge, painted };
}

/** A button has become usable or unusable (D-518): its paint fills or drains as with a press; one without a
 * ground of its own is washed over, but for a choice of a group, whose paint says "chosen". Usable counts at once. */
function usability(element: Element, old: ReadonlyMap<string, string | null>, watch: MutationObserver): void {
  const usable = usableBy((name) => element.getAttribute(name));
  if (usable === usableBy((name) => old.has(name) ? old.get(name)! : element.getAttribute(name))) return;
  if (press?.element === element) {
    clearTimeout(press.timer);
    press = null;
  }
  if (typeof element.animate !== "function" || element.getBoundingClientRect().width === 0 || onNow(element)) return;
  // turned round under way it keeps the looks it had: the running colours would only mislead
  let look = under(element)?.running.look;
  if (look === undefined) {
    for (const animation of flowing.get(element)?.animations ?? []) animation.cancel();
    look = looks(element as HTMLElement, old, usable, watch) ?? undefined;
  }
  if (look === undefined) {
    // a choice without a ground of its own that another control frees or bars: paint over and back would read as
    // chosen and dropped again; the style sheet eases its dimming instead
    if (element.matches(FILLED) && element.closest(ONE) !== null) return;
    // a one-off press that puts its own button out of use is answered by the splat, not by paint over and
    // back (D-597); nor is its coming back, unless something was typed meanwhile
    if (element !== mine && quiet.get(element) !== typed) wash(element);
    else if (usable) quiet.delete(element);
    else quiet.set(element, typed);
    return;
  }
  const full = usable === look.painted;
  play(element, { part: "::before", goal: full ? "full" : "empty", rest: full ? "empty" : "full", inks: look.inks,
    tones: look, look });
}

/** The address when the user last did something: what changes after another page has come is its first drawing. */
let seen = "";
const address = (): string => typeof location === "undefined" ? "" : location.href;

function changed(records: readonly MutationRecord[], watch: MutationObserver): void {
  // one change per element: the value from before the first record of it
  const first = new Map<Element, MutationRecord>();
  const unusable = new Map<Element, Map<string, string | null>>();
  for (let record of records) {
    if (!(record.target instanceof Element)) continue;
    if (record.attributeName === "open") {
      const summary = record.target.matches("details") ? record.target.querySelector(":scope > summary") : null;
      if (summary === null) continue;
      record = { target: summary, attributeName: "open", oldValue: record.oldValue } as unknown as MutationRecord;
    }
    if (!(record.target instanceof Element)) continue;
    if (UNUSABLE.includes(record.attributeName!)) {
      const held = unusable.get(record.target) ?? new Map<string, string | null>();
      if (!held.has(record.attributeName!)) held.set(record.attributeName!, record.oldValue);
      unusable.set(record.target, held);
      continue;
    }
    const held = first.get(record.target);
    if (held === undefined || held.attributeName === "data-pressing") first.set(record.target, record);
  }
  if (motionLevel() !== "vivid") return;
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
    const value = stateOf(element, name);
    if (name === "data-tone" ? old === value : isOn(old) === isOn(value) || !element.matches(FILLED)) continue;
    turned.push({ element, name, old, on: name !== "data-tone" && isOn(value) });
  }
  // one whose state turned as it went out of use (Run while it runs) says so with that paint, not twice
  if (address() === seen) {
    for (const [element, old] of unusable) {
      if (element.matches("button") && !turned.some((one) => one.element === element)) usability(element, old, watch);
    }
  }
  // the change the press was waiting for: what the finger started simply goes on
  const foreseen = new Set<Element>();
  const waiting = press;
  const hit = turned.find((one) => one.element === waiting?.element);
  if (waiting !== null && hit !== undefined) {
    const value = stateOf(hit.element, hit.name);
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
      retone(element, old, element.getAttribute(name), watch, false);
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
    // a summary's words do not change with what it opens
    pour(element, on, "::before", name === "open" ? undefined
      : [peek(element, name, old, watch), getComputedStyle(element).color], choice);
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

interface Press {
  readonly element: Element;
  /** Where its paint goes back to if the press comes to nothing. */
  readonly rest: Goal;
  /** The value of the state the movement under way leads to. */
  readonly to: string;
  /** The chosen button the choice is leaving. */
  readonly partner?: Element | undefined;
  down: boolean;
  timer?: ReturnType<typeof setTimeout> | undefined;
}

/** The press under way. */
let press: Press | null = null;
let watching: MutationObserver | null = null;

/** The button last pressed, by finger, mouse or key, and the movement it had then. */
let mine: Element | null = null;
let held: Flowing | undefined;
/** Buttons their own press put out of use, with the count of inputs at that time. */
const quiet = new WeakMap<Element, number>();
let typed = 0;

function pressed(element: Element | null): void {
  mine = element;
  held = element === null ? undefined : under(element)?.running;
}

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
  play(element, { part: "::before", goal: rest, rest, stays,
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
  if (element.matches(COVER)) return null;
  if (element.matches(".toned")) {
    const next = element.getAttribute("data-next");
    if (next === null) return null;
    const rest = retone(element, element.getAttribute("data-tone"), next, watching, true);
    return { element, rest, to: next, down: true };
  }
  const name = element.matches("summary") ? "open" : ON.find((held) => element.hasAttribute(held))
    ?? (element.matches(".nav-link:not(.sw)") ? "aria-current" : null);
  // a one-off press splats once it has really happened (onClick)
  if (name === null) return null;
  const on = onNow(element);
  const group = element.closest(ONE) ?? (element.matches(".nav-link") ? element.closest("nav") : null);
  // what is chosen already stays chosen
  if (on && (group !== null || element.getAttribute("role") === "radio" || name === "aria-current")) return null;
  const to = on ? "false" : name === "aria-current" ? "page" : "true";
  const filled = element.matches(FILLED);
  const inks = filled && name !== "open"
    ? [getComputedStyle(element).color, peek(element, name, to, watching)] as const : undefined;
  const partner = on || group === null ? undefined
    : [...group.querySelectorAll(FILLED)].find((other) => other !== element && onNow(other));
  const from = partner === undefined ? undefined : sideOf(partner, element);
  if (partner !== undefined) {
    const held = ON.find((attribute) => isOn(partner.getAttribute(attribute)))!;
    const ink = getComputedStyle(partner).color;
    const off = peek(partner, held, held === "aria-current" ? null : "false", watching);
    play(partner, { part: "::before", goal: "gone", rest: "full", stays: true, inks: [off, ink], from });
  }
  play(element, { part: "::before", goal: on ? "empty" : "full", rest: on ? "full" : "empty", stays: true,
    inks: inks === undefined ? undefined : on ? [inks[1], inks[0]] : inks, from,
    delay: partner === undefined ? 0 : FOLLOW_MS });
  return { element, rest: on ? "full" : "empty", to, partner, down: true };
}

/** Where the last finger or mouse went down, and on what; null after a key. */
let touched: (Spot & { readonly on: Element }) | null = null;

/** After a click without a state: the splat, unless the press turns out to have filled or drained the button. */
function oneOff(element: Element, at: Spot | null): void {
  const paint = element === mine ? held : under(element)?.running;
  const show = (): void => {
    // it opened something, was switched on, or cannot be used now: that movement is the answer
    if (under(element)?.running !== paint || onNow(element) || element.isConnected === false
      || element !== mine && pressable(element) === null) return;
    splash(element, at);
  };
  // once the page has drawn what the press did; the action itself has started already
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(show);
  else show();
}

function onDown(event: PointerEvent): void {
  seen = address();
  const element = pressable(event.target);
  pressed(element);
  touched = element === null ? null : { x: event.clientX, y: event.clientY, on: element };
  if (press !== null) {
    if (press.element !== element) press.down = false;
    letGo();
  }
  // on the way to "minimal" (its own step of the slider) no paint starts either
  if (element === null || motionLevel() !== "vivid" || element.matches(".motion-choice[value='minimal']")
    || typeof element.animate !== "function") return;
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

/** Typing or a key: what changes now changes on this page. */
function onInput(event: Event): void {
  seen = address();
  if (event.type === "keydown") {
    touched = null;
    const { key } = event as KeyboardEvent;
    if (key === "Enter" || key === " ") pressed(pressable(event.target));
  } else typed += 1;
}

function onClick(event: Event): void {
  // (what the press did may have put the button out of use before the click gets here)
  const element = pressable(event.target)
    ?? (mine !== null && mine.contains?.(event.target as Node) === true ? mine : null);
  if (element === null || motionLevel() !== "vivid") return;
  const own = press?.element === element ? press : null;
  // (a held-back tap is passed on without its place: the finger's counts)
  const at = touched?.on === element ? touched : null;
  if (own === null) {
    // a press by key: what has a state shows its change by itself
    if (!element.matches(".toned, summary") && !ON.some((name) => element.hasAttribute(name))
      && !element.matches(".nav-link:not(.sw)")) oneOff(element, at);
    return;
  }
  clearTimeout(own.timer);
  // what has a state waits for the change, without which the paint goes back
  own.down = false;
  own.timer = setTimeout(letGo, CHANGE_MS);
}

/** Whether paint is under way somewhere. Its frames are worked on the main thread: work that can wait does, or
 * the paint stands still meanwhile. */
export const painting = (): boolean => typeof document !== "undefined" && typeof document.getAnimations === "function"
  && document.getAnimations().some((one) => one.id === "flow" && one.playState === "running");

/** Called by the two browser entry points, after installMotion. */
export function installFlow(): void {
  installLeave();
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("pointerup", onUp, true);
  document.addEventListener("pointercancel", onCancel, true);
  document.addEventListener("keydown", onInput, true);
  document.addEventListener("input", onInput, true);
  // the style sheet's own fills keep the same pace
  document.documentElement?.style.setProperty("--paint-pace", String(PAINT_PACE));
  seen = address();
  // not while capturing: a tap that tipControl.ts holds back or swallows stops there, and only the press that
  // really happens counts
  document.addEventListener("click", onClick);
  const watch = new MutationObserver((records) => changed(records, watch));
  watch.observe(document.body, { subtree: true, attributes: true, attributeOldValue: true, attributeFilter: STATES });
  watching = watch;
}
