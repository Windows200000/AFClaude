// Reaching a marked word in a bubble (D-465): its explanation opens in the same bubble, on the far side from the
// finger or pointer, so that nothing already read moves. A word inside it opens the next one, and reaching a
// word higher up takes the deeper ones back. glossary.test.ts keeps those chains short and ending.
import { GLOSSARY, renderText, type KeywordId } from "../glossary.ts";
import { render } from "preact";

interface Point {
  readonly x: number;
  readonly y: number;
}

interface Box {
  readonly left: number;
  readonly right: number;
  readonly top: number;
  readonly bottom: number;
}

/** A finger is wide: a word this near counts. */
const SLACK = 10;
const EDGE = 8;
/** Above the bubble its hint needs room too (styles.css). */
const HINT = 18;
/** A finger or pointer rests this long on a word before it opens: one only passing over it, on the way to
 * another, opens nothing. */
export const DWELL_MS = 150;

let resting: { readonly word: Element; readonly timer: ReturnType<typeof setTimeout> } | null = null;

/** The finger or pointer is on `word` (null: on none). */
export function restOn(bubble: HTMLElement, word: HTMLElement | null, from: () => Point): void {
  if (resting?.word === word) return;
  if (resting !== null) clearTimeout(resting.timer);
  resting = word === null ? null : { word, timer: setTimeout(() => {
    resting = null;
    if (word.isConnected) openWord(bubble, word, from());
  }, DWELL_MS) };
}

export const hasWords = (bubble: Element | null): boolean =>
  (bubble?.querySelector?.(".kw") ?? null) !== null;

/** Whether `at` lies on the way from `from` to the bubble: between it and the bubble's near side, a little wider.
 * A finger going there keeps the bubble, whatever it passes over. */
export function onTheWay(box: Box, from: Point, at: Point): boolean {
  const near = from.y > box.bottom ? box.bottom : from.y < box.top ? box.top : null;
  if (near === null) return false;
  // how far along the way, 0 at the start and 1 at the bubble
  const share = (at.y - from.y) / (near - from.y);
  if (share < -0.1 || share > 1) return false;
  const along = Math.max(0, share);
  return at.x >= from.x + (box.left - from.x) * along - 24 && at.x <= from.x + (box.right - from.x) * along + 24;
}

/** The widest gap a pointer is helped across. */
const BRIDGE = 28;

/** How high the invisible bridge from a bubble to the thing it explains is: just the gap between the two, so that
 * no press meant for the thing lands on it. */
export function bridgeOver(bubble: Box, anchor: Box): number {
  if (anchor.right - anchor.left === 0) return BRIDGE;
  const gap = Math.max(anchor.top - bubble.bottom, bubble.top - anchor.bottom);
  return Math.max(0, Math.min(BRIDGE, gap));
}

/** Fits the bridge (styles.css) to where the bubble stands now. */
export function bridge(bubble: HTMLElement): void {
  const anchor = bubble.parentElement;
  if (anchor === null || typeof bubble.style?.setProperty !== "function") return;
  bubble.style.setProperty("--tip-bridge",
    `${bridgeOver(bubble.getBoundingClientRect(), anchor.getBoundingClientRect())}px`);
}

/** The marked word at, or nearest to, a point of the window. */
export function wordAt(bubble: Element, at: Point): HTMLElement | null {
  let best: HTMLElement | null = null;
  let far = SLACK;
  for (const word of bubble.querySelectorAll<HTMLElement>(".kw[data-kw]")) {
    // a word in two lines has two boxes
    for (const box of word.getClientRects()) {
      const gap = Math.hypot(Math.max(box.left - at.x, 0, at.x - box.right),
        Math.max(box.top - at.y, 0, at.y - box.bottom));
      if (gap < far) {
        far = gap;
        best = word;
      }
    }
  }
  return best;
}

const level = (node: Element): number => Number(node.closest(".kw-more")?.getAttribute("data-level") ?? "0");

/** The open explanations deeper than `from` go, and their words are no longer marked as open. */
function close(bubble: HTMLElement, from: number): void {
  for (const block of bubble.querySelectorAll<HTMLElement>(":scope > .kw-more")) {
    if (Number(block.getAttribute("data-level")) > from) block.remove();
  }
  for (const word of bubble.querySelectorAll(".kw[data-on]")) {
    if (level(word) >= from) word.removeAttribute("data-on");
  }
}

/** All of them, for a bubble that goes. */
export function collapse(bubble: HTMLElement): void {
  restOn(bubble, null, () => ({ x: 0, y: 0 }));
  if (typeof bubble.querySelectorAll !== "function") return;
  close(bubble, 0);
  bubble.style.removeProperty("margin-top");
}

/** Opens a word's explanation. `from`: where the finger or pointer is, which it opens away from. */
export function openWord(bubble: HTMLElement, word: HTMLElement, from: Point | null): void {
  if (word.hasAttribute("data-on")) return;
  const id = word.getAttribute("data-kw") as KeywordId;
  const entry = GLOSSARY[id];
  const at = level(word);
  const before = word.getBoundingClientRect();
  close(bubble, at);
  word.setAttribute("data-on", "true");
  const page = bubble.ownerDocument;
  const block = page.createElement("span");
  block.className = `kw-more kw--${entry.tone}`;
  block.setAttribute("data-level", String(at + 1));
  const name = page.createElement("strong");
  name.textContent = entry.name;
  const purpose = page.createElement("span");
  const how = page.createElement("span");
  purpose.className = "kw-purpose";
  block.append(name, purpose, how);
  render(renderText(entry.purpose), purpose);
  render(renderText(entry.how), how);
  const box = bubble.getBoundingClientRect();
  const above = from === null || (box.top + box.bottom) / 2 < from.y;
  if (above) bubble.prepend(block);
  else bubble.append(block);
  // the word reached stays where it is, and the whole of the bubble stays on the screen
  const margin = parseFloat(bubble.style.marginTop || "0");
  let shift = before.top - word.getBoundingClientRect().top;
  const now = bubble.getBoundingClientRect();
  if (now.top + shift < EDGE + HINT) shift = EDGE + HINT - now.top;
  else if (now.bottom + shift > window.innerHeight - EDGE) {
    shift = Math.max(EDGE + HINT - now.top, window.innerHeight - EDGE - now.bottom);
  }
  if (Math.abs(shift) > 0.5) bubble.style.setProperty("margin-top", `${margin + shift}px`);
  bridge(bubble);
}

/** The keyboard: down opens the next marked word, up takes the last one back. Whether it did something. */
export function keyWords(bubble: HTMLElement, key: string): boolean {
  if (key !== "ArrowDown" && key !== "ArrowUp") return false;
  const words = [...bubble.querySelectorAll<HTMLElement>(".kw[data-kw]")];
  if (words.length === 0) return false;
  if (key === "ArrowUp") {
    const deepest = Math.max(0, ...[...bubble.querySelectorAll(".kw-more")]
      .map((block) => Number(block.getAttribute("data-level"))));
    if (deepest === 0) return false;
    close(bubble, deepest - 1);
    return true;
  }
  // in the order they are read on screen
  words.sort((a, b) => level(a) - level(b));
  const last = words.map((word) => word.hasAttribute("data-on")).lastIndexOf(true);
  const next = words[last + 1];
  if (next === undefined) return true;
  openWord(bubble, next, null);
  return true;
}
