// The change of card during set-up (D-675): purple paint fills the old card from one end, is squeezed or
// stretched into the shape of the next card while all of it is paint, and drains away at the other end, where
// the new card is. Going back it runs the other way. No card is ever scaled: their parts are seen before the
// fill and after the drain only. The big splash (pool.ts) is left for the end of set-up and for sign-in (D-669).
// Vivid only: elsewhere the new card's plain fade is all there is. Only the look: the new card takes presses
// at once, the old one is a picture that takes none, and a timer removes it whatever the browser does.
import { motionLevel } from "../motion.ts";
import { empty, flowWay, full, gone, liquid, paintMs, shapes } from "../ooze.ts";

export const SQUEEZE_MS = paintMs(1200);
/** The shares of the whole at which the old card is full, and the new one begins to drain. */
const FILLED = 0.36;
const DRAINING = 0.64;
/** How much larger the paint's tongues are on a card than on a button (ooze.ts is made for those). */
const LARGER = 3;
/** The card's corners (.bare .auth). */
const RADIUS = 34;

interface Picture {
  readonly copy: HTMLElement;
  readonly rect: DOMRect;
  readonly key: string;
}

let signingUp = false;
/** The card on show, to take its picture when the next one comes. */
let shown: { readonly node: HTMLElement; readonly key: string } | null = null;
let left: Picture | null = null;
let back = false;
/** Ends the change that is running. */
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
export function goBack(): void {
  back = true;
}

/** A card is about to render, or is going: if another one comes, keeps a picture of the one on show while
 * it still looks as it did, what was typed included. */
export function keepOld(coming: string | null): void {
  if (!signingUp || left !== null || shown === null || shown.key === coming || motionLevel() !== "vivid") return;
  const { node, key } = shown;
  if (node.isConnected !== true || typeof node.cloneNode !== "function") return;
  left = { copy: node.cloneNode(true) as HTMLElement, rect: node.getBoundingClientRect(), key };
}

/** The new card is in place. True: it comes out of the paint, so it has its movement. */
export function squeezeIn(card: HTMLElement, key: string): boolean {
  const old = left;
  const backwards = back;
  left = null;
  back = false;
  shown = signingUp ? { node: card, key } : null;
  if (old === null || old.key === key || typeof card.animate !== "function") return false;
  squeeze(card, old, backwards);
  return true;
}

interface Box {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

/** A clip path round a box with the card's corners, its sides bulging out by `across` and its top and bottom
 * by `down` (in, below nothing). Always as many points, so that the browser moves one into the next. */
function outline({ left: x, top: y, width: w, height: h }: Box, across: number, down: number): string {
  const r = Math.min(RADIUS, w / 2, h / 2);
  const points: string[] = [];
  const add = (px: number, py: number): void => {
    points.push(`${px.toFixed(1)}px ${py.toFixed(1)}px`);
  };
  // the four sides from the top on, each with the corner after it: where it begins, its way and its way out
  const sides = [[x + r, y, 1, 0, w, down], [x + w, y + r, 0, 1, h, across],
    [x + w - r, y + h, -1, 0, w, down], [x, y + h - r, 0, -1, h, across]] as const;
  for (const [px, py, dx, dy, length, bulge] of sides) {
    const straight = length - 2 * r;
    for (let at = 0; at < 14; at += 1) {
      const s = at / 14;
      // level where it meets the corners, so that nothing is pointed
      const out = bulge * Math.sin(Math.PI * s) ** 2;
      add(px + dx * straight * s + dy * out, py + dy * straight * s - dx * out);
    }
    const cx = px + dx * straight - dy * r;
    const cy = py + dy * straight + dx * r;
    for (let at = 0; at < 6; at += 1) {
      const turn = Math.PI / 2 * at / 6;
      add(cx + r * (dy * Math.cos(turn) + dx * Math.sin(turn)), cy + r * (-dx * Math.cos(turn) + dy * Math.sin(turn)));
    }
  }
  return `polygon(${points.join(", ")})`;
}

/** The paint at `t` of its way from the old card's shape to the new one's: a little past it and back. A card
 * that grows is pulled long, so that its sides draw in; one that shrinks, or stays, is pressed flat, so that
 * they give way. */
function shape(from: Box, to: Box, t: number): string {
  const past = 1 + 2.7 * (t - 1) ** 3 + 1.7 * (t - 1) ** 2;
  const press = Math.sin(Math.PI * t);
  const pulled = to.height - from.height > 30;
  const mix = (a: number, b: number): number => a + (b - a) * past;
  const width = mix(from.width, to.width) * (1 - (pulled ? 0.09 : 0.03) * press);
  const height = mix(from.height, to.height) * (1 - (pulled ? 0 : 0.09) * press);
  return outline({ left: mix(from.left + from.width / 2, to.left + to.width / 2) - width / 2,
    top: mix(from.top + from.height / 2, to.top + to.height / 2) - height / 2, width, height },
  (pulled ? -10 : 14) * press, (pulled ? 18 : -9) * press);
}

/** The oozing edge over a card (ooze.ts): filling it from the side the paint comes from, or leaving it through
 * the other one. */
function ooze(box: Box, side: "left" | "right", drain: boolean, ms: number): string[] {
  const of = liquid({ w: box.width / LARGER, h: box.height / LARGER }, side, drain ? 29 : 11);
  const way = flowWay(of, drain ? full(of) : empty(of), drain ? gone(of) : full(of), ms, drain ? 31 : 13);
  return shapes(of, way, (x, y) => [box.left + x * LARGER, box.top + y * LARGER]);
}

function squeeze(card: HTMLElement, old: Picture, backwards: boolean): void {
  running?.();
  const ghost = old.copy;
  // a picture: nothing in it is found, pressed or read, and nothing in it is a second of something
  for (const extra of ghost.querySelectorAll("dialog, [popover], canvas")) extra.remove();
  for (const part of ghost.querySelectorAll("[id], [name], [for], [autofocus]")) {
    for (const name of ["id", "name", "for", "autofocus"]) part.removeAttribute(name);
  }
  ghost.classList.add("card-squeeze-ghost");
  ghost.setAttribute("aria-hidden", "true");
  ghost.setAttribute("inert", "");
  Object.assign(ghost.style, { left: `${old.rect.left}px`, top: `${old.rect.top}px`, width: `${old.rect.width}px`,
    height: `${old.rect.height}px` });
  // the outline, which is squeezed; what is in it is the paint, which fills and drains
  const form = card.ownerDocument.createElement("div");
  form.className = "card-squeeze";
  form.setAttribute("aria-hidden", "true");
  const paint = card.ownerDocument.createElement("div");
  form.append(paint);
  const parent = card.parentNode ?? card.ownerDocument.body;
  parent.append(ghost, form);

  const rect = card.getBoundingClientRect();
  const side = backwards ? "right" : "left";
  const before = outline(old.rect, 0, 0);
  const after = outline(rect, 0, 0);
  const steps = Array.from({ length: 13 }, (_, at) => at / 12);
  const outlines: Keyframe[] = [{ offset: 0, clipPath: before },
    ...steps.map((t) => ({ offset: FILLED + (DRAINING - FILLED) * t, clipPath: shape(old.rect, rect, t) })),
    { offset: 1, clipPath: after }];
  const fill = ooze(old.rect, side, false, SQUEEZE_MS * FILLED);
  const drain = ooze(rect, side, true, SQUEEZE_MS * (1 - DRAINING));
  // in between, everything within the outline is paint
  const all = "polygon(-100vw -100vh, 200vw -100vh, 200vw 200vh, -100vw 200vh)";
  const paints: Keyframe[] = [
    ...fill.map((clipPath, at) => ({ offset: FILLED * at / (fill.length - 1), clipPath })),
    { offset: FILLED + 0.001, clipPath: all }, { offset: DRAINING - 0.001, clipPath: all },
    ...drain.map((clipPath, at) => ({ offset: DRAINING + (1 - DRAINING) * at / (drain.length - 1), clipPath })),
  ];
  /** There until `at`, then not, or the other way round. */
  const turns = (at: number, first: number): Keyframe[] => [{ offset: 0, opacity: first },
    { offset: at, opacity: first }, { offset: at + 0.001, opacity: 1 - first }, { offset: 1, opacity: 1 - first }];

  const timing: KeyframeAnimationOptions = { duration: SQUEEZE_MS, fill: "both" };
  // the new card is there once the paint begins to leave it, and takes presses all along
  const coming = card.animate(turns(DRAINING - 0.001, 0), { duration: SQUEEZE_MS, fill: "backwards" });
  ghost.animate(turns(FILLED, 1), timing);
  form.animate(outlines, timing);
  paint.animate(paints, timing);
  const end = (): void => {
    clearTimeout(timer);
    running = null;
    coming.cancel();
    ghost.remove();
    form.remove();
  };
  const timer = setTimeout(end, SQUEEZE_MS + 30);
  running = end;
}
