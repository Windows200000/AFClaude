// The short guide behind the "?" (D-249, D-458): the person does it themselves. A drop of paint
// (guideShow.ts) shows where to hold, then where to slide, then how to shake; the real tooltips open, with two words of
// their own, and each waits until a fast reader has read them. Behind "?" it never blocks the page and has Skip; the
// one at the end of set-up (startSetupGuide) can't be skipped (D-624) and starts over when it is let go before the
// end. So that nobody is stuck there, its caption also holds a button that does one step per press, for a
// keyboard, a screen reader or a switch: hidden until it has the focus.
// Its caption stands at the top of the screen, over every other layer, the whole time (D-516).
// `Guide` is the steps alone; the rest draws them.
import { motionLevel, splat } from "../motion.ts";
import { showScene, type Scene, type Show } from "./guideShow.ts";
import { byKey, inputKind, onInput } from "./input.ts";
import { paintOf } from "./tipColor.ts";
import type { ClosedBy, OpenedBy } from "./tipControl.ts";

export type Step = "first" | "second" | "shake" | "done";

export interface Words {
  readonly first: string;
  readonly second: string;
}

export const WORDS: Words = { first: "Wow, so helpful!", second: "Interesting..." };
export const SETUP_WORDS: Words = { first: "Tooltips can help you when you're lost", second: "Let's get back to the app" };

/** Just long enough for a fast reader. */
export const readMs = (text: string): number => Math.max(700, 60 * text.length);

/** What the caption asks for; `touch`: a finger, else a mouse. `reading`: the words up are still being read. */
export function caption(step: Step, touch: boolean, reading = false): string {
  if (reading) return touch ? "Keep holding" : "Stay a moment";
  if (step === "first") return touch ? "Tap, then hold" : "Hold your mouse still here";
  if (step === "second") return "Now slowly slide to here";
  return step === "shake" ? "Shake to pop it" : "";
}

export class Guide {
  step: Step = "first";
  private readonly words: Words;
  /** The one of set-up: whatever is let go unfinished starts over. */
  private readonly strict: boolean;
  private readonly now: () => number;
  private readyAt = 0;

  constructor(words: Words = WORDS, strict = false, now: () => number = () => Date.now()) {
    this.words = words;
    this.strict = strict;
    this.now = now;
  }

  /** The words up now are still being read: the next step does not count yet. */
  get reading(): boolean {
    return this.step !== "done" && this.step !== "first" && this.now() < this.readyAt;
  }

  /** How long until it counts. */
  get left(): number {
    return Math.max(0, this.readyAt - this.now());
  }

  /** An explanation opened; `which`: the first or the second element of the guide. Its words, if the guide
   * has its own for it. */
  opened(which: "first" | "second", by: OpenedBy): string | null {
    // a tap or the keyboard is not the gesture asked for
    if (by !== "touch" && by !== "mouse") return null;
    if (which === "first" && this.step === "first") {
      this.step = "second";
      this.readyAt = this.now() + readMs(this.words.first);
    } else if (which === "second" && this.step === "second" && !this.reading) {
      this.step = "shake";
      this.readyAt = this.now() + readMs(this.words.second);
    }
    if (this.step === "done") return null;
    if (which === "first") return this.words.first;
    return this.step === "shake" ? this.words.second : null;
  }

  /** The button's way through (set-up's, for a keyboard or a screen reader): one step, with its words, and
   * null while the last ones are still being read. */
  keyed(): string | null {
    if (this.step === "done" || this.reading) return null;
    const words = this.step === "first" ? this.words.first : this.words.second;
    if (this.step === "shake") {
      this.step = "done";
      return words;
    }
    this.readyAt = this.now() + readMs(words);
    this.step = this.step === "first" ? "second" : "shake";
    return words;
  }

  /** It closed. Let go too early: back to the start, without a word about it. */
  closed(why: ClosedBy, by: OpenedBy): void {
    if (why === "moved" || this.step === "done" || (by !== "touch" && by !== "mouse")) return;
    if (why === "burst" && this.step === "shake" && !this.reading) this.step = "done";
    // a mouse leaves the first on its way to the second: that is no letting go
    else if (by === "touch" || (this.strict && this.step === "shake")) this.step = "first";
    else if (this.step === "shake") this.step = "second";
  }
}

// ---- on the page ----------------------------------------------------------------

interface Run {
  readonly steps: Guide;
  /** A finger is in use, else a mouse: it changes over when the other one is used. */
  touch: boolean;
  readonly first: HTMLElement;
  readonly second: HTMLElement;
  readonly from: HTMLElement;
  readonly caption: HTMLElement;
  /** The caption's words, beside its Skip. */
  readonly words: HTMLElement;
  readonly ring: HTMLElement;
  /** The gesture shown, over and over. */
  show: Show | null;
  /** Where its element stood when it was set up. */
  shownAt: DOMRect | null;
  /** Set-up's button for a keyboard or a screen reader; null behind "?". */
  stepper: HTMLButtonElement | null;
  /** Started with a key: the button shows, and the caption asks for it. */
  keys: boolean;
  /** The words the button just showed, over the caption's own until a gesture opens something. */
  said: string | null;
  /** The paint has left the "?". */
  flowed: boolean;
  readonly unwatch: () => void;
  readonly stop: AbortController;
  /** The step drawn, with "?" behind it while its words are being read. */
  shownFor: string | null;
  /** Waits for the reading to be over. */
  timer: ReturnType<typeof setTimeout> | null;
  /** Set-up's: told once, when it is finished or given up with Escape. */
  readonly done: (() => void) | null;
}

let run: Run | null = null;

export const guiding = (): boolean => run !== null;

const ended = new Set<() => void>();
/** Told each time a guide ends, however it ends: the "?" lets go. */
export const onGuideEnd = (listener: () => void): void => {
  ended.add(listener);
};

/** While it asks for a slide, a finger passing other things keeps what it has; so does one that goes to the
 * second thing before the first words can have been read. */
export function guideAllows(element: Element): boolean {
  if (run === null || run.steps.step === "first" || element === run.first) return true;
  return element === run.second && !(run.steps.step === "second" && run.steps.reading);
}

/** Its words are still being read: no shake takes them away. */
export const guideReading = (element: Element): boolean =>
  run !== null && (element === run.first || element === run.second) && run.steps.reading;

/** While it asks for a shake, a mouse wiggling off the element does not close it. */
export const guideKeeps = (element: Element): boolean =>
  run !== null && run.steps.step === "shake" && element === run.second;

export function guideOpened(element: Element, by: OpenedBy): string | null {
  // "done" from the start: the page has nothing to do this on
  if (run === null || run.shownFor === "done" || (element !== run.first && element !== run.second)) return null;
  const words = run.steps.opened(element === run.first ? "first" : "second", by);
  if (words !== null) run.said = null;
  show();
  return words;
}

export function guideClosed(element: Element, why: ClosedBy, by: OpenedBy): void {
  if (run === null || (element !== run.first && element !== run.second)) return;
  run.steps.closed(why, by);
  if (run.steps.step !== "done") {
    show();
    return;
  }
  // the end: a little more paint than usual
  const box = element.getBoundingClientRect();
  splat(box.left + box.width / 2, box.top + box.height / 2, paintOf(element).color, 0.8);
  finish();
}

/** Over, and set-up is told. */
function finish(): void {
  const done = run?.done;
  endGuide();
  done?.();
}

export function endGuide(): void {
  if (run === null) return;
  run.stop.abort();
  run.unwatch();
  if (run.timer !== null) clearTimeout(run.timer);
  run.caption.remove();
  run.ring.remove();
  run.show?.stop();
  run = null;
  for (const listener of ended) listener();
}

const centre = (box: DOMRect): readonly [number, number] => [box.left + box.width / 2, box.top + box.height / 2];

/** Ring and caption as the current step wants them. */
function show(): void {
  const state = run;
  // nothing to do on this page: the sentence stays as it is
  if (state === null || state.shownFor === "done") return;
  if (state.timer !== null) clearTimeout(state.timer);
  state.timer = null;
  const reading = state.steps.reading;
  const key = reading ? `${state.steps.step}?` : state.steps.step;
  if (reading) state.timer = setTimeout(show, state.steps.left);
  const next = state.steps.step === "first" ? "Show this hint"
    : state.steps.step === "second" ? "Show the next hint" : "Close the hint";
  if (state.stepper !== null) {
    state.stepper.textContent = next;
    state.stepper.setAttribute("aria-disabled", reading ? "true" : "false");
  }
  if (state.shownFor === key) return;
  state.shownFor = key;
  const target = state.steps.step === "first" ? state.first : state.second;
  const color = paintOf(target).color;
  state.ring.style.setProperty("--ring", color);
  state.caption.style.setProperty("--ring", color);
  // while the words are read nothing else asks to be looked at
  state.ring.hidden = reading || state.steps.step === "shake";
  state.words.textContent = state.said
    ?? (state.keys ? `Press Enter on "${next}".` : caption(state.steps.step, state.touch, reading));
  state.show?.stop();
  state.show = null;
  settle(state, target);
  if (reading) return;
  state.show = showScene({ scene: SCENES[state.steps.step as Exclude<Step, "done">], touch: state.touch,
    first: state.first, second: state.second, color, from: state.flowed ? null : state.from,
    fromColor: paintOf(state.from).color });
  state.shownAt = target.getBoundingClientRect();
  state.flowed = true;
}

const SCENES: Readonly<Record<Exclude<Step, "done">, Scene>> = { first: "hold", second: "slide", shake: "shake" };

const elementOf = (state: Run): Element => state.steps.step === "first" ? state.first : state.second;

/** The ring where its element is now, and what is shown goes along. */
function settle(state: Run, target: Element): void {
  const box = target.getBoundingClientRect();
  if (state.show !== null && state.shownAt !== null) state.show.move(box.top - state.shownAt.top, box.left - state.shownAt.left);
  Object.assign(state.ring.style, { left: `${box.left - 4}px`, top: `${box.top - 4}px`, width: `${box.width + 8}px`,
    height: `${box.height + 8}px` });
}

/** Over every other layer: what enters the browser's top layer last is on top, so it enters again. */
function raise(line: HTMLElement): void {
  if (typeof line.showPopover !== "function" || !line.isConnected) return;
  // taking it out takes the focus away: its button keeps it
  const focused = line.contains(document.activeElement ?? null) ? document.activeElement as HTMLElement | null : null;
  if (line.matches(":popover-open")) line.hidePopover();
  line.showPopover();
  focused?.focus();
}

const ROOM = 240;

/** Not things of the page to explain: the frame around it, the "?" on the screens without one, and the preview's
 * own line. */
const OUTSIDE = ".topbar, .nav, .bare-help, .preview-banner";

/** Two things next to each other that are in full view, with no words one might select: tiles and marks, and
 * things to press only where the next of the others is more than a screen away. Only things with a hint of
 * their own, so that doing a step is always heard, and never the button that started it (`from`). Null:
 * the page has fewer than two. */
function pick(buttons: boolean, from: HTMLElement): readonly [HTMLElement, HTMLElement] | null {
  const bar = document.querySelector(".topbar");
  const nav = document.querySelector(".nav");
  const ceiling = bar?.getBoundingClientRect().bottom ?? 0;
  const fixed = nav !== null && getComputedStyle(nav).position === "fixed";
  const floor = fixed ? nav.getBoundingClientRect().top : window.innerHeight;
  const boxes = (pressed: boolean) => [...document.querySelectorAll<HTMLElement>(pressed ? ".tooltip" : ".tooltip[data-stop]")]
    .filter((element) => pressed || element.querySelector("button, a, textarea, input") === null)
    .filter((element) => element.closest(OUTSIDE) === null && !element.contains(from) && !from.contains(element))
    // nothing that is folded away: it has a box, but a finger could not get there
    .filter((element) => element.checkVisibility?.() !== false)
    // holding a handle that drags would drag it
    .filter((element) => element.querySelector("[aria-roledescription]") === null)
    .map((element) => ({ element, box: element.getBoundingClientRect() }))
    .filter(({ box }) => box.width >= 24 && box.height >= 16 && box.height <= 140)
  // with room above, where a finger's magnifier and tooltip stand, so that the caption below stays free
  const inSight = (list: typeof all) =>
    list.filter(({ box }) => box.top >= ceiling + ROOM && box.bottom <= floor - 120);
  const all = boxes(buttons);
  const still = inSight(all);
  const low = all.filter(({ box }) => box.top + window.scrollY >= ceiling + ROOM);
  const far = low.length < 2 || low[0]!.box.top > 2 * window.innerHeight;
  const seen = still.length >= 2 || !far ? still : inSight(boxes(true));
  // with room above where the page has two such; else any two, and the hint then stands below the finger
  for (const list of [seen, low, all]) {
    const pair = twoOf(list);
    if (pair === null) continue;
    if (list !== seen) pair[0].scrollIntoView({ block: "center", behavior: motionLevel() === "off" ? "auto" : "smooth" });
    return pair;
  }
  return null;
}

/** The first of the list and what is nearest to it, preferably of another colour. */
function twoOf(list: readonly { readonly element: HTMLElement; readonly box: DOMRect }[]):
  readonly [HTMLElement, HTMLElement] | null {
  const first = list[0];
  if (first === undefined) return null;
  const [x, y] = centre(first.box);
  const near = list.slice(1).map((other) => ({ other,
    far: Math.hypot(centre(other.box)[0] - x, centre(other.box)[1] - y) })).sort((a, b) => a.far - b.far);
  const color = paintOf(first.element).color;
  const second = near.find(({ other, far }) => far < 260 && paintOf(other.element).color !== color) ?? near[0];
  // the two must both be on the screen: nobody can slide to what isn't
  if (second === undefined || second.far > window.innerHeight / 2 - 60) return null;
  return [first.element, second.other.element];
}

/** Starts the guide from the button pressed. With the keyboard, and where there is nothing to hold, a
 * sentence says it instead. */
export function startGuide(from: HTMLElement, keyboard: boolean): void {
  start(from, keyboard, null);
}

/** The guide at the end of set-up: nothing else can be pressed until it is finished, with no way past it (D-624),
 * and then `done` is called. `keyboard`: started by a key, so its button shows at once and has the focus. Where the
 * screen has nothing to do it on, `done` is called at once. */
export function startSetupGuide(from: HTMLElement, done: () => void, keyboard = false): void {
  start(from, keyboard, done);
}

function start(from: HTMLElement, keyboard: boolean, done: (() => void) | null): void {
  endGuide();
  if (typeof window === "undefined" || typeof from.getBoundingClientRect !== "function") return;
  // the press on "?" was the last thing used
  const touch = inputKind() === "touch";
  // a tap whose press was repeated looks like a key's
  keyboard = keyboard && byKey();
  // a screen may hold little but buttons (sign-in does)
  const pair = keyboard && done === null ? null : pick(false, from) ?? pick(true, from);
  const line = document.createElement("div");
  line.className = "guide-caption";
  line.setAttribute("role", "status");
  line.popover = "manual";
  const words = document.createElement("span");
  const ring = document.createElement("div");
  ring.className = "guide-ring";
  ring.setAttribute("aria-hidden", "true");
  document.body.append(ring, line);
  raise(line);
  let stepper: HTMLButtonElement | null = null;
  const stop = new AbortController();
  if (pair === null) {
    ring.remove();
    words.textContent = keyboard ? "Tab to something to see what it is. The arrow keys go to the next."
      : "Nothing to explain here.";
    line.append(words);
  } else if (done !== null) {
    words.textContent = caption("first", touch);
    stepper = document.createElement("button");
    stepper.type = "button";
    stepper.className = keyboard ? "guide-step guide-step--shown" : "guide-step";
    stepper.textContent = "Show this hint";
    stepper.addEventListener("click", () => {
      if (run === null) return;
      const words = run.steps.keyed();
      if (words === null) return;
      run.said = words;
      if (run.steps.step === "done") finish();
      else show();
    });
    line.append(words, stepper);
  } else {
    words.textContent = caption("first", touch);
    // the way past it, always there; skipped counts as done
    const skip = document.createElement("button");
    skip.type = "button";
    skip.className = "guide-skip";
    skip.textContent = "Skip";
    skip.addEventListener("click", finish);
    line.append(words, skip);
  }
  const [first, second] = pair ?? [from, from];
  const strict = done !== null && pair !== null;
  run = { steps: new Guide(strict ? SETUP_WORDS : WORDS, strict), touch, first, second, from, caption: line, words, ring,
    stepper, keys: keyboard, said: null,
    show: null, shownAt: null, flowed: false, stop, shownFor: pair ? null : "done", timer: null,
    done: strict ? done : null, unwatch: onInput((input) => {
      if (run === null || run.shownFor === "done" || (!run.keys && run.touch === (input === "touch"))) return;
      run.touch = input === "touch";
      run.keys = false;
      run.said = null;
      // drawn again for the other one, where it is
      if (run.shownFor !== null) {
        run.shownFor = null;
        show();
      }
    }) };
  const options = { capture: true, signal: stop.signal };
  document.addEventListener("click", (event) => {
    // its Skip is the guide's own
    if (line.contains(event.target as Node)) return;
    if (strict) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    const target = event.target as Node;
    if (!first.contains(target) && !second.contains(target) && !from.contains(target)) endGuide();
  }, options);
  // another page: the "?" guide was about this one (set-up's goes with its own page)
  if (!strict) {
    for (const type of ["popstate", "hashchange"]) window.addEventListener(type, endGuide, options);
  }
  if (!strict) {
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") finish();
    }, options);
  }
  // a bubble, a magnifier or a dialog that opens comes to lie over the caption: it goes up again
  document.addEventListener("toggle", (event) => {
    if (event.target !== line && (event as ToggleEvent).newState === "open") raise(line);
  }, options);
  // the gentle scroll to the first element takes them along. Set-up's cannot be scrolled away from
  let back: ReturnType<typeof setTimeout> | undefined;
  document.addEventListener("scroll", () => {
    if (run?.shownFor != null) settle(run, elementOf(run));
    if (!strict) return;
    clearTimeout(back);
    back = setTimeout(() => {
      if (run === null || stop.signal.aborted) return;
      const target = elementOf(run);
      const box = target.getBoundingClientRect();
      if (box.top < line.getBoundingClientRect().bottom + 8 || box.bottom > window.innerHeight) {
        target.scrollIntoView({ block: "center", behavior: motionLevel() === "off" ? "auto" : "smooth" });
      }
    }, 600);
  }, { ...options, passive: true });
  // one's own finger on the first: the drop shown makes room for it
  document.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "mouse" && run?.steps.step === "first" && first.contains(event.target as Node)) run.show?.dim(true);
  }, options);
  for (const type of ["pointerup", "pointercancel"]) {
    document.addEventListener(type, () => run?.show?.dim(false), options);
  }
  // the reader scrolls the page
  if (!strict) document.addEventListener("wheel", endGuide, options);
  document.addEventListener("pointercancel", (event) => {
    if (!strict && event.pointerType === "touch" && !document.querySelector("[data-held]")) endGuide();
  }, options);
  // once a gentle scroll has settled
  requestAnimationFrame(() => setTimeout(show, 350 * Number(pair !== null && !inView(first))));
  if (keyboard) stepper?.focus();
  if (done !== null && !strict) done();
}

const inView = (element: Element): boolean => {
  const box = element.getBoundingClientRect();
  return box.top >= 0 && box.bottom <= window.innerHeight;
};
