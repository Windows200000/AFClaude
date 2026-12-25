// Finger or mouse. Never decided by `hover`: some phones (those with a pen, some browsers) say they can hover
// although fingers are used. What was really used counts; before anything was, what the device has.
// On <html>: data-input ("touch" or "mouse", the last one used) for what a kind of pointer does, data-finger
// (the device is used by finger) for how large things to press are: it only ever appears, so that using a
// mouse never shrinks the page under it.
import { IMITATED_MS } from "./tipControl.ts";

export type Input = "touch" | "mouse";

let last: Input | null = null;
let touchedAt = 0;
let fingered = false;
let keyed: boolean | null = null;
const listeners = new Set<(input: Input) => void>();

const media = (query: string): boolean =>
  typeof window !== "undefined" && window.matchMedia?.(query).matches === true;
const touchPoints = (): number => typeof navigator === "undefined" ? 0 : navigator.maxTouchPoints ?? 0;

const kindOf = (pointerType: string | undefined): Input | null =>
  pointerType === "touch" || pointerType === "pen" ? "touch" : pointerType === "mouse" ? "mouse" : null;

/** The input in use: of the event given, else of the last pointer seen, else a finger wherever there is one. */
export function inputKind(pointerType?: string): Input {
  return kindOf(pointerType) ?? last
    ?? (typeof window === "undefined" || touchPoints() > 0 || media("(pointer: coarse)") ? "touch" : "mouse");
}

/** Used by finger: a touch screen first, a phone by its size, or one that a finger has touched. A laptop with a
 * touch screen is none of these until it is touched. */
export function hasFinger(): boolean {
  if (fingered || media("(pointer: coarse)")) return true;
  return touchPoints() > 0 && typeof screen !== "undefined" && Math.min(screen.width, screen.height) < 600;
}

/** Whether the last thing done was a key: a click without a pointer is then the keyboard's. A tap whose press
 * was held back and repeated (tipControl.ts) has no pointer either, and is none. */
export const byKey = (): boolean => keyed !== false;

/** The <html> of the page watched. */
let root: Element | null = null;

function mark(): void {
  root?.setAttribute?.("data-input", inputKind());
  if (hasFinger()) root?.setAttribute?.("data-finger", "true");
}

/** A pointer was used (`time` in ms). A mouse event right after a touch is the browser imitating one. */
export function saw(pointerType: string, time: number = Date.now()): void {
  const kind = kindOf(pointerType);
  if (kind === null || (kind === "mouse" && time - touchedAt < IMITATED_MS)) return;
  keyed = false;
  const before = fingered;
  if (kind === "touch") {
    touchedAt = time;
    if (pointerType === "touch") fingered = true;
  }
  const changed = kind !== last;
  last = kind;
  if (changed || before !== fingered) mark();
  if (!changed) return;
  for (const tell of listeners) tell(kind);
}

export function onInput(tell: (input: Input) => void): () => void {
  listeners.add(tell);
  return () => listeners.delete(tell);
}

const watched = new WeakSet<object>();

export function watchInput(page: Document): void {
  if (watched.has(page)) return;
  watched.add(page);
  for (const type of ["pointerdown", "pointermove", "pointerup"]) {
    page.addEventListener(type, (event) => saw((event as PointerEvent).pointerType), { capture: true, passive: true });
  }
  page.addEventListener("keydown", () => { keyed = true; }, { capture: true, passive: true });
  root = page.documentElement ?? null;
  mark();
}

/** For tests: as if nothing had been used yet. */
export function forgetInput(): void {
  last = null;
  touchedAt = 0;
  fingered = false;
  keyed = null;
  root = null;
}
