// The short guide behind the "?" (D-249, D-458): the person does it themselves. A drop of the app's purple
// shows where to hold, then where to slide, then asks to shake; the real tooltips open, with two words of
// their own. It never blocks the page. `Guide` is the steps alone; the rest draws them.
import { motionLevel, splat } from "../motion.ts";
import { paintOf } from "./tipColor.ts";
import type { ClosedBy, OpenedBy } from "./tipControl.ts";

export type Step = "first" | "second" | "shake" | "done";

export const WORDS = { first: "Wow, so helpful!", second: "Interesting..." } as const;

/** What the caption asks for; `touch`: a finger, else a mouse. */
export function caption(step: Step, touch: boolean): string {
  if (step === "first") return touch ? "Tap, then hold" : "Hold your mouse still here";
  if (step === "second") return "Now slowly slide to here";
  return step === "shake" ? "Shake to pop it" : "";
}

export class Guide {
  step: Step = "first";

  /** An explanation opened; `which`: the first or the second element of the guide. Its words, if the guide
   * has its own for it. */
  opened(which: "first" | "second", by: OpenedBy): string | null {
    // a tap or the keyboard is not the gesture asked for
    if (by !== "touch" && by !== "mouse") return null;
    if (which === "first" && this.step === "first") this.step = "second";
    else if (which === "second" && this.step === "second") this.step = "shake";
    if (this.step === "done") return null;
    if (which === "first") return WORDS.first;
    return this.step === "shake" ? WORDS.second : null;
  }

  /** It closed. Let go too early: back to the start, without a word about it. */
  closed(why: ClosedBy, by: OpenedBy): void {
    if (why === "moved" || this.step === "done" || (by !== "touch" && by !== "mouse")) return;
    if (why === "burst" && this.step === "shake") this.step = "done";
    // a mouse leaves the first on its way to the second: that is no letting go
    else if (by === "touch") this.step = "first";
    else if (this.step === "shake") this.step = "second";
  }
}

// ---- on the page ----------------------------------------------------------------

interface Run {
  readonly steps: Guide;
  readonly touch: boolean;
  readonly first: HTMLElement;
  readonly second: HTMLElement;
  readonly from: HTMLElement;
  readonly caption: HTMLElement;
  readonly ring: HTMLElement;
  /** Shows a finger how: it taps, comes down again and stays. */
  finger: HTMLElement | null;
  readonly stop: AbortController;
  shownFor: Step | null;
}

let run: Run | null = null;

export const guiding = (): boolean => run !== null;

/** While it asks for a slide, a finger passing other things keeps what it has. */
export function guideAllows(element: Element): boolean {
  return run === null || run.steps.step === "first" || element === run.first || element === run.second;
}

/** While it asks for a shake, a mouse wiggling off the element does not close it. */
export const guideKeeps = (element: Element): boolean =>
  run !== null && run.steps.step === "shake" && element === run.second;

export function guideOpened(element: Element, by: OpenedBy): string | null {
  if (run === null || (element !== run.first && element !== run.second)) return null;
  const words = run.steps.opened(element === run.first ? "first" : "second", by);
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
  endGuide();
}

export function endGuide(): void {
  if (run === null) return;
  run.stop.abort();
  run.caption.remove();
  run.ring.remove();
  run.finger?.remove();
  run = null;
}

const centre = (box: DOMRect): readonly [number, number] => [box.left + box.width / 2, box.top + box.height / 2];

/** A drop of paint from one place to the next, taking its colour. */
function flow(from: Element, to: Element): void {
  if (motionLevel() !== "vivid" || typeof document.body.animate !== "function") return;
  const [ax, ay] = centre(from.getBoundingClientRect());
  const [bx, by] = centre(to.getBoundingClientRect());
  const drop = document.createElement("div");
  drop.className = "guide-drop";
  drop.setAttribute("aria-hidden", "true");
  document.body.append(drop);
  const at = (x: number, y: number, scale: string): string => `translate(${x}px, ${y}px) scale(${scale})`;
  const angle = Math.atan2(by - ay, bx - ax);
  drop.animate([{ transform: at(ax, ay, "1"), background: paintOf(from).color },
    { transform: `${at((ax + bx) / 2, (ay + by) / 2, "1")} rotate(${angle}rad) scale(1.8, 0.7)`, offset: 0.5 },
    { transform: at(bx, by, "1.4"), background: paintOf(to).color }],
  { duration: 420, easing: "cubic-bezier(0.4, 0, 0.3, 1)" }).onfinish = () => drop.remove();
}

/** The gesture, over and over: a drop touches the element quickly, lifts, comes down again and stays. */
function tapping(target: Element, delay: number): HTMLElement | null {
  if (motionLevel() === "off" || typeof document.body.animate !== "function") return null;
  const drop = document.createElement("div");
  drop.className = "guide-drop";
  drop.setAttribute("aria-hidden", "true");
  drop.style.background = paintOf(target).color;
  document.body.append(drop);
  const up = { transform: "translateY(-22px) scale(1.3)", opacity: 0.5 };
  const touch = { transform: "translateY(0) scale(1.35, 0.7)", opacity: 1 };
  const stays = (scale: number): Keyframe => ({ transform: `translateY(0) scale(${scale})`, opacity: 1 });
  drop.animate([{ ...up, offset: 0 }, { ...touch, offset: 0.12 }, { ...up, offset: 0.22 }, { ...touch, offset: 0.32 },
    { ...stays(1), offset: 0.45 }, { ...stays(1.25), offset: 0.6 }, { ...stays(1), offset: 0.75 },
    { ...stays(1.25), offset: 0.88 }, { ...up, offset: 1 }],
  { duration: 2000, delay, iterations: Infinity, fill: "backwards" });
  return drop;
}

/** Ring and caption where the current step is. */
function show(): void {
  const state = run;
  if (state === null || state.shownFor === state.steps.step) return;
  const before = state.shownFor;
  state.shownFor = state.steps.step;
  const target = state.steps.step === "first" ? state.first : state.second;
  const color = paintOf(target).color;
  state.ring.style.setProperty("--ring", color);
  state.caption.style.setProperty("--ring", color);
  state.ring.hidden = state.steps.step === "shake";
  state.caption.textContent = caption(state.steps.step, state.touch);
  settle(state, target);
  state.finger?.remove();
  state.finger = state.touch && state.steps.step === "first" ? tapping(target, before === null ? 420 : 0) : null;
  if (before === null) flow(state.from, target);
  else if (before === "first" && state.steps.step === "second") flow(state.first, target);
}

/** Ring and caption where their element is now. */
function settle(state: Run, target: Element): void {
  const box = target.getBoundingClientRect();
  if (state.finger !== null) {
    const [x, y] = centre(box);
    state.finger.style.translate = `${x}px ${y}px`;
  }
  Object.assign(state.ring.style, { left: `${box.left - 4}px`, top: `${box.top - 4}px`, width: `${box.width + 8}px`,
    height: `${box.height + 8}px` });
  // under the element, past the finger: what opens stands above
  const size = state.caption.getBoundingClientRect();
  const width = document.documentElement.clientWidth;
  const below = box.bottom + 40;
  const top = below + size.height <= window.innerHeight - 70 ? below : box.top - 40 - size.height;
  state.caption.style.left = `${Math.max(8, Math.min(box.left + box.width / 2 - size.width / 2,
    width - 8 - size.width))}px`;
  state.caption.style.top = `${top}px`;
}

const ROOM = 240;

/** Two things next to each other that are in full view, with no words one might select: tiles and marks, never
 * a button. */
function pick(): readonly [HTMLElement, HTMLElement] | null {
  const bar = document.querySelector(".topbar");
  const nav = document.querySelector(".nav");
  const ceiling = bar?.getBoundingClientRect().bottom ?? 0;
  const fixed = nav !== null && getComputedStyle(nav).position === "fixed";
  const floor = fixed ? nav.getBoundingClientRect().top : window.innerHeight;
  const all = [...document.querySelectorAll<HTMLElement>(".tooltip[data-stop]")]
    .filter((element) => element.querySelector("button, a, textarea, input") === null)
    .filter((element) => element.closest(".topbar, .nav") === null)
    .map((element) => ({ element, box: element.getBoundingClientRect() }))
    .filter(({ box }) => box.width >= 24 && box.height >= 16 && box.height <= 140);
  // with room above, where a finger's magnifier and tooltip stand, so that the caption below stays free
  const seen = all.filter(({ box }) => box.top >= ceiling + ROOM && box.bottom <= floor - 120);
  const low = all.filter(({ box }) => box.top + window.scrollY >= ceiling + ROOM);
  const [list, first] = seen.length >= 2 ? [seen, seen[0]] : [low, low[0]];
  // a page with little on it: its parts explain themselves too
  if (first === undefined || list.length < 2) {
    const parts = [...document.querySelectorAll<HTMLElement>(".topbar, main, .auth, form, section")];
    const one = first?.element ?? parts[parts.length - 1];
    const other = parts.find((part) => part !== one && !part.contains(one ?? null));
    return one === undefined || other === undefined ? null : [one, other];
  }
  const [x, y] = centre(first.box);
  const near = list.slice(1).map((other) => ({ other,
    far: Math.hypot(centre(other.box)[0] - x, centre(other.box)[1] - y) })).sort((a, b) => a.far - b.far);
  const color = paintOf(first.element).color;
  const second = near.find(({ other, far }) => far < 260 && paintOf(other.element).color !== color) ?? near[0];
  if (second === undefined) return null;
  if (seen.length < 2) first.element.scrollIntoView({ block: "center", behavior: motionLevel() === "off" ? "auto" : "smooth" });
  return [first.element, second.other.element];
}

/** Starts the guide from the button pressed. With the keyboard, and where there is nothing to hold, a
 * sentence says it instead. */
export function startGuide(from: HTMLElement, keyboard: boolean): void {
  endGuide();
  if (typeof window === "undefined" || typeof from.getBoundingClientRect !== "function") return;
  const touch = window.matchMedia?.("(hover: hover)").matches !== true;
  const pair = keyboard ? null : pick();
  const line = document.createElement("div");
  line.className = "guide-caption";
  line.setAttribute("role", "status");
  const ring = document.createElement("div");
  ring.className = "guide-ring";
  ring.setAttribute("aria-hidden", "true");
  document.body.append(ring, line);
  const stop = new AbortController();
  if (pair === null) {
    ring.remove();
    line.textContent = keyboard ? "Tab to something to see what it is. The arrow keys go to the next."
      : "Nothing to explain here.";
    const box = from.getBoundingClientRect();
    line.style.top = `${box.bottom + 8}px`;
    line.style.right = "8px";
  }
  const [first, second] = pair ?? [from, from];
  run = { steps: new Guide(), touch, first, second, from, caption: line, ring, finger: null, stop, shownFor: pair ? null : "done" };
  const options = { capture: true, signal: stop.signal };
  document.addEventListener("click", (event) => {
    const target = event.target as Node;
    if (!first.contains(target) && !second.contains(target) && !from.contains(target)) endGuide();
  }, options);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") endGuide();
  }, options);
  // the gentle scroll to the first element takes them along
  document.addEventListener("scroll", () => {
    if (run?.shownFor != null) settle(run, run.shownFor === "first" ? run.first : run.second);
  }, options);
  // the page scrolled by hand
  document.addEventListener("wheel", endGuide, options);
  document.addEventListener("pointercancel", (event) => {
    if (event.pointerType === "touch" && !document.querySelector("[data-held]")) endGuide();
  }, options);
  // once a gentle scroll has settled
  requestAnimationFrame(() => setTimeout(show, 350 * Number(pair !== null && !inView(first))));
}

const inView = (element: Element): boolean => {
  const box = element.getBoundingClientRect();
  return box.top >= 0 && box.bottom <= window.innerHeight;
};
