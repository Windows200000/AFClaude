// The change of card during set-up (D-669): the old card wipes out to one side, the new one wipes in from
// the other, with a band of paint along the seam, one movement for both. Going back it runs the other way.
// The big splash (pool.ts) is left for the end of set-up and for sign-in. Vivid only: elsewhere the new
// card's plain fade is all there is. Only the look: the new card takes presses at once, the old one is a
// picture that takes none, and a timer removes it whatever the browser does.
import { motionLevel } from "../motion.ts";
import { paintMs } from "../ooze.ts";

export const WIPE_MS = paintMs(800);
/** How far past a card the seam starts and ends: its shadow and the seam's own waves. */
const REACH = 90;
/** Half the width of the band at its widest. */
const BAND = 30;

interface Picture {
  readonly copy: HTMLElement;
  readonly rect: DOMRect;
  readonly key: string;
  readonly color: string;
}

let signingUp = false;
/** The card on show, to take its picture when the next one comes. */
let shown: { readonly node: HTMLElement; readonly key: string; readonly color: string } | null = null;
let left: Picture | null = null;
let back = false;
/** Ends the wipe that is running. */
let running: (() => void) | null = null;

export const inSignUp = (): boolean => signingUp;

/** Set-up begins, or is over: from then on cards change as at sign-in. */
export function signUp(on: boolean): void {
  signingUp = on;
  if (on) return;
  shown = null;
  left = null;
  back = false;
}

/** The next change of card goes back a step. */
export function wipeBack(): void {
  back = true;
}

/** A card is about to render, or is going: if another one comes, keeps a picture of the one on show while
 * it still looks as it did, what was typed included. */
export function keepOld(coming: string | null): void {
  if (!signingUp || left !== null || shown === null || shown.key === coming || motionLevel() !== "vivid") return;
  const { node, key, color } = shown;
  if (node.isConnected !== true || typeof node.cloneNode !== "function") return;
  left = { copy: node.cloneNode(true) as HTMLElement, rect: node.getBoundingClientRect(), key, color };
}

/** The new card is in place. True: it is wiped in, so it has its movement. */
export function wipeIn(card: HTMLElement, key: string, color: string): boolean {
  const old = left;
  const backwards = back;
  left = null;
  back = false;
  shown = signingUp ? { node: card, key, color } : null;
  if (old === null || old.key === key || typeof card.animate !== "function") return false;
  sweep(card, old, backwards, color);
  return true;
}

/** The seam: across at `x`, wavy along the height, and on the move with `t`. */
function edge(x: number, y: number, t: number): number {
  return x + 14 * Math.sin(y * 0.021 + t * 9) + 7 * Math.sin(y * 0.053 - t * 13);
}

function sweep(card: HTMLElement, old: Picture, backwards: boolean, color: string): void {
  running?.();
  const ghost = old.copy;
  // a picture: nothing in it is found, pressed or read, and nothing in it is a second of something
  for (const extra of ghost.querySelectorAll("dialog, [popover], canvas")) extra.remove();
  for (const part of ghost.querySelectorAll("[id], [name], [for], [autofocus]")) {
    for (const name of ["id", "name", "for", "autofocus"]) part.removeAttribute(name);
  }
  ghost.classList.add("card-wipe-ghost");
  ghost.setAttribute("aria-hidden", "true");
  ghost.setAttribute("inert", "");
  Object.assign(ghost.style, { left: `${old.rect.left}px`, top: `${old.rect.top}px`, width: `${old.rect.width}px`,
    height: `${old.rect.height}px` });
  const band = card.ownerDocument.createElement("div");
  band.className = "card-wipe";
  band.setAttribute("aria-hidden", "true");
  band.style.background = `linear-gradient(170deg, ${old.color}, ${color} 60%)`;
  const parent = card.parentNode ?? card.ownerDocument.body;
  parent.append(ghost, band);

  const rect = card.getBoundingClientRect();
  const right = Math.max(rect.right, old.rect.right) + REACH;
  const leftEnd = Math.min(rect.left, old.rect.left) - REACH;
  const from = backwards ? leftEnd : right;
  const to = backwards ? right : leftEnd;
  // beside the cards only, so that it reads as their change and not the window's
  const top = Math.min(rect.top, old.rect.top) - REACH;
  const bottom = Math.max(rect.bottom, old.rect.bottom) + REACH;
  // close enough together that the waves read as round, not as corners
  const ys = Array.from({ length: 121 }, (_, at) => top + (bottom - top) * at / 120);
  const steps = Array.from({ length: 13 }, (_, at) => at / 12);
  const polygon = (points: readonly (readonly [number, number])[]): string =>
    `polygon(${points.map(([x, y]) => `${x.toFixed(1)}px ${y.toFixed(1)}px`).join(", ")})`;
  /** The seam at `t`, eased in and out. */
  const at = (t: number): readonly (readonly [number, number])[] => {
    const eased = t < 0.5 ? 2 * t * t : 1 - (2 - 2 * t) ** 2 / 2;
    const x = from + (to - from) * eased;
    return ys.map((y) => [edge(x, y, t), y] as const);
  };
  /** One card's part of the window: what lies to one side of the seam. */
  const side = (box: DOMRect, rightOfSeam: boolean): Keyframe[] => steps.map((t) => {
    const far = rightOfSeam ? box.width + 2 * REACH + (right - leftEnd) : -2 * REACH - (right - leftEnd);
    const seam = at(t).map(([x, y]) => [x - box.left, y - box.top] as const);
    return { offset: t, clipPath: polygon([[far, top - box.top], ...seam, [far, bottom - box.top]]) };
  });
  const paint: Keyframe[] = steps.map((t) => {
    const half = BAND * Math.sin(Math.PI * t);
    const seam = at(t);
    // thinning to a tip at both ends, like a stroke of paint
    const wide = (y: number): number => half * (1 + 0.35 * Math.sin(y * 0.031 - t * 11))
      * Math.sqrt(Math.max(0, Math.sin(Math.PI * (y - top) / (bottom - top))));
    return { offset: t, clipPath: polygon([...seam.map(([x, y]) => [x + wide(y), y] as const),
      ...seam.map(([x, y]) => [x - wide(y), y] as const).reverse()]) };
  });

  const timing: KeyframeAnimationOptions = { duration: WIPE_MS, fill: "both" };
  const coming = card.animate(side(rect, !backwards), { duration: WIPE_MS, fill: "backwards" });
  ghost.animate(side(old.rect, backwards), timing);
  band.animate(paint, timing);
  const end = (): void => {
    clearTimeout(timer);
    running = null;
    coming.cancel();
    ghost.remove();
    band.remove();
  };
  const timer = setTimeout(end, WIPE_MS + 30);
  running = end;
}
