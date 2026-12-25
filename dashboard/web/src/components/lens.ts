// What a held finger shows (D-458): a magnifier just past the finger with what is under it, the tooltip past
// that, both behaving as one drop of paint. One frame loop, running only while something moves; only
// transforms change. The mouse has the drop's movement and no magnifier.
import { type Body, BURST, dropStep, follow, LENS, shapeOf, stackAt } from "./drop.ts";

/** How much the window above the finger enlarges: not at all, so that more fits into it. */
const ZOOM = 1;
/** What is this far off the screen is not painted in the magnifier's picture. */
const MARGIN = 250;
const DEPTH = 6;
/** A finger this near to where the bubble stands leaves it there: a held finger is never quite still. */
const STILL_PX = 7;

interface Point {
  readonly x: number;
  readonly y: number;
}

// ---- the magnifier's picture of the page --------------------------------------

/** What the copy does not carry by itself: styles set through the CSSOM, what was typed and drawn. */
function copyState(from: Element, to: Element): void {
  const style = (from as HTMLElement).style?.cssText;
  if (style) (to as HTMLElement).style.cssText = style;
  if (from.localName === "textarea" || (from.localName === "input" && from.getAttribute("type") !== "file")) {
    (to as HTMLTextAreaElement).value = (from as HTMLTextAreaElement).value;
  }
  if (from.localName === "canvas") {
    (to as HTMLCanvasElement).getContext("2d")?.drawImage(from as HTMLCanvasElement, 0, 0);
  }
}

function copy(element: Element, depth: number): Element {
  const clone = element.cloneNode(false) as Element;
  copyState(element, clone);
  const box = depth < DEPTH && element.children.length > 0 ? element.getBoundingClientRect() : null;
  if (box !== null && box.height > 0 && (box.bottom < -MARGIN || box.top > window.innerHeight + MARGIN)) {
    // far off: kept for the room it takes, never painted
    (clone as HTMLElement).style.visibility = "hidden";
    depth = DEPTH;
  }
  for (const node of element.childNodes) {
    if (node.nodeType === 3) clone.append(node.cloneNode());
    else if (!(node instanceof Element)) continue;
    // left empty but there, so that rules by neighbours still hold; none of them is shown
    else if (node.matches(".tooltip-bubble, [popover]")) clone.append(node.cloneNode(false));
    else clone.append(copy(node, depth + 1));
  }
  return clone;
}

interface Picture {
  readonly world: HTMLElement;
  readonly left: number;
  readonly top: number;
}

const GONE = ["id", "name", "data-tooltip-open", "data-stop", "autofocus", "aria-describedby"];

/** The page as it stands, to be moved about behind the glass. Fixed and stuck bars are put where they are on
 * the screen. */
function picture(shell: Element): Picture {
  const world = document.createElement("div");
  world.className = "tip-lens-world";
  world.style.width = `${document.documentElement.clientWidth}px`;
  const clone = copy(shell, 0) as HTMLElement;
  for (const part of [clone, ...clone.querySelectorAll(GONE.map((name) => `[${name}]`).join(", "))]) {
    for (const name of GONE) part.removeAttribute(name);
  }
  const start = shell.getBoundingClientRect();
  for (const bar of [".topbar", ".nav"]) {
    const [real, copied] = [shell.querySelector(bar), clone.querySelector<HTMLElement>(bar)];
    if (real === null || copied === null) continue;
    const position = getComputedStyle(real).position;
    const box = real.getBoundingClientRect();
    // a stuck one keeps its room at the top and is moved down to where it is seen; a fixed one has none
    if (position === "sticky") {
      Object.assign(copied.style, { position: "relative", top: `${Math.max(0, box.top - start.top)}px`, zIndex: "1" });
    } else if (position === "fixed") {
      Object.assign(copied.style, { position: "absolute", left: `${box.left - start.left}px`,
        top: `${box.top - start.top}px`, right: "auto", bottom: "auto", width: `${box.width}px`,
        height: `${box.height}px`, zIndex: "1" });
    }
  }
  world.append(clone);
  // where it starts on the page: something may stand above it
  const box = shell.getBoundingClientRect();
  return { world, left: box.left + window.scrollX, top: box.top + window.scrollY };
}

interface Lens {
  readonly glass: HTMLElement;
  shown: Picture;
  watch: MutationObserver | null;
}

/** Nothing in it can be reached: it is inert and read to nobody. */
function openLens(): Lens | null {
  const shell = document.querySelector(".shell");
  if (shell === null) return null;
  const glass = document.createElement("div");
  glass.className = "tip-lens";
  glass.setAttribute("aria-hidden", "true");
  glass.inert = true;
  glass.popover = "manual";
  const lens: Lens = { glass, shown: picture(shell), watch: null };
  glass.append(lens.shown.world);
  document.body.append(glass);
  glass.showPopover?.();
  if (typeof MutationObserver === "undefined") return lens;
  let again = false;
  // a redraw is taken up, at most once a frame; a tooltip's own words are not part of the picture
  lens.watch = new MutationObserver((changes) => {
    if (again || changes.every((change) => (change.target as Element).closest?.(".tooltip-bubble") != null)) return;
    again = true;
    requestAnimationFrame(() => {
      again = false;
      if (!glass.isConnected) return;
      lens.shown = picture(shell);
      glass.replaceChildren(lens.shown.world);
    });
  });
  lens.watch.observe(shell, { childList: true, characterData: true, subtree: true });
  return lens;
}

// ---- one drop -------------------------------------------------------------------

interface Drop {
  readonly bubble: HTMLElement;
  /** A finger's: it follows the finger and has the glass. Else it stays where it was placed and only swings. */
  readonly touch: boolean;
  readonly lens: Lens | null;
  readonly body: Body;
  /** Where the bubble is placed by: the body, but not moved by tiny movements. */
  rest: Point;
  to: Point;
  readonly size: { readonly width: number; readonly height: number };
  side: "above" | "below" | null;
  /** Held still: its marked words are to be reached. */
  stays: boolean;
  /** The finger is on the bubble itself: the glass is put away. */
  covered: boolean;
  energy: number;
  since: number;
  axis: readonly [number, number];
  frame: number;
  last: number;
}

let drop: Drop | null = null;

function screenOf(): { width: number; ceiling: number; floor: number } {
  const bar = document.querySelector(".topbar");
  const nav = document.querySelector(".nav");
  const fixed = nav !== null && getComputedStyle(nav).position === "fixed" ? nav.getBoundingClientRect().top : 0;
  return { width: document.documentElement.clientWidth,
    ceiling: (bar === null ? 0 : bar.getBoundingClientRect().bottom) + 8,
    floor: (fixed > window.innerHeight / 2 ? fixed : window.innerHeight) - 8 };
}

/** One frame. Whether anything is still moving. */
function draw(state: Drop, time: number): boolean {
  const seconds = state.last === 0 ? 0.016 : (time - state.last) / 1000;
  state.last = time;
  // little stirring is the hand's own unrest and does not show
  const energy = Math.max(0, state.energy * Math.exp(-(performance.now() - state.since) / 300) - BURST / 5) * 1.25;
  const goal = state.touch ? state.to : { x: 0, y: 0 };
  dropStep(state.body, goal.x, goal.y, seconds);
  const before = state.rest;
  if (state.touch) state.rest = follow(state.rest, state.body, STILL_PX);
  const quiet = state.touch && energy === 0 && state.rest === before;
  const shape = quiet ? "none" : shapeOf(state.body, energy, state.axis, time, 0.1);
  const { bubble } = state;
  if (state.stays && !state.touch) return false;
  if (state.touch) {
    const stack = stackAt(state.body, state.size, screenOf(), state.side);
    state.side = stack.side;
    if (!state.stays) {
      const place = stackAt(state.rest, state.size, screenOf(), stack.side).bubble;
      bubble.setAttribute("data-hint", stack.side);
      bubble.style.translate = `${place.left.toFixed(1)}px ${place.top.toFixed(1)}px`;
      bubble.style.transform = shape;
    }
    if (state.lens !== null) {
      const { glass, shown: { world, left, top } } = state.lens;
      glass.style.visibility = state.covered ? "hidden" : "";
      const { width } = stack.lens;
      glass.style.width = `${width}px`;
      // whole pixels, so that the words in it are as sharp as on the page
      glass.style.translate = `${Math.round(stack.lens.x - width / 2)}px ${Math.round(stack.lens.y - LENS.height / 2)}px`;
      glass.style.transform = shapeOf(state.body, energy, state.axis, time, 0.1);
      // the finger's own point in the middle of the glass, wherever the glass hangs
      world.style.transform = `translate(${Math.round(width / 2 - ZOOM * (state.to.x + window.scrollX - left))}px, `
        + `${Math.round(LENS.height / 2 - ZOOM * (state.to.y + window.scrollY - top))}px) scale(${ZOOM})`;
    }
  } else {
    bubble.style.translate = `${state.body.x.toFixed(1)}px ${state.body.y.toFixed(1)}px`;
    // one hung beside its element keeps the style sheet's centring in front
    const centred = bubble.hasAttribute("data-float") ? "" : "translateX(calc(-50% + var(--tip-shift, 0px))) ";
    bubble.style.transform = shape === "none" ? "" : centred + shape;
  }
  return Math.hypot(state.body.vx, state.body.vy) > 6
    || Math.hypot(goal.x - state.body.x, goal.y - state.body.y) > 0.5 || energy > 0.05;
}

/** Runs while something moves. */
function wake(): void {
  const state = drop;
  if (state === null || state.frame !== 0 || typeof requestAnimationFrame !== "function") return;
  state.last = 0;
  const tick = (time: number): void => {
    if (drop !== state || !state.bubble.isConnected) return;
    state.frame = draw(state, time) ? requestAnimationFrame(tick) : 0;
    if (state.frame === 0 && !state.touch) reset(state.bubble);
  };
  state.frame = requestAnimationFrame(tick);
}

const still = (at: Point): Body => ({ x: at.x, y: at.y, vx: 0, vy: 0 });

function reset(bubble: HTMLElement): void {
  bubble.style.translate = "";
  bubble.style.transform = "";
}

/** A finger holds this bubble: it stands past the magnifier and goes where the finger goes. The drop and the
 * glass of the bubble before are kept. */
export function holdDrop(bubble: HTMLElement, finger: Point, glass: boolean): void {
  const known = drop?.touch === true ? drop : null;
  if (known === null) endDrop();
  else {
    cancelAnimationFrame(known.frame);
    if (known.bubble !== bubble) reset(known.bubble);
  }
  bubble.setAttribute("data-float", "true");
  bubble.setAttribute("data-held", "true");
  bubble.setAttribute("popover", "manual");
  bubble.style.setProperty("top", "0px");
  bubble.style.setProperty("left", "0px");
  // the newest on top of the glass
  if (bubble.matches(":popover-open") === true) bubble.hidePopover();
  const lens = known?.lens ?? (glass ? openLens() : null);
  bubble.showPopover?.();
  drop = { bubble, touch: true, lens, body: still(finger), rest: finger, to: finger,
    size: { width: bubble.offsetWidth, height: bubble.offsetHeight }, side: known?.side ?? null,
    stays: false, covered: false, energy: known?.energy ?? 0, since: performance.now(), axis: known?.axis ?? [1, 0], frame: 0, last: 0 };
  draw(drop, performance.now());
  wake();
}

/** A mouse's bubble: `from` is where it starts, seen from its place. */
export function swingDrop(bubble: HTMLElement, from: Point = { x: 0, y: 0 }): void {
  endDrop();
  drop = { bubble, touch: false, lens: null, body: still(from), rest: from, to: from, size: { width: 0, height: 0 }, side: null,
    stays: false, covered: false, energy: 0, since: 0, axis: [1, 0], frame: 0, last: 0 };
  wake();
}

/** The pointer moved: where it is now and how shaken it all is. */
export function stirDrop(at: Point, energy: number, axis: readonly [number, number]): void {
  if (drop === null) return;
  drop.to = at;
  drop.energy = energy;
  drop.since = performance.now();
  drop.axis = axis;
  wake();
}

export function stayDrop(on: boolean, covered = on): void {
  if (drop === null) return;
  drop.stays = on;
  drop.covered = covered;
}

/** The finger left a bubble that stays up: the glass goes, the bubble rests where it is. */
export function restDrop(): void {
  if (drop === null) return;
  cancelAnimationFrame(drop.frame);
  drop.lens?.watch?.disconnect();
  drop.lens?.glass.remove();
  drop = null;
}

/** The magnifier itself, while it is there. */
export function glassOf(): HTMLElement | null {
  return drop?.lens?.glass ?? null;
}

/** The magnifier's place and size, to pop with the bubble. */
export function glassBox(): DOMRect | null {
  const glass = drop?.lens?.glass;
  return glass === undefined || glass.style.visibility === "hidden" ? null : glass.getBoundingClientRect();
}

export function endDrop(): void {
  if (drop === null) return;
  cancelAnimationFrame(drop.frame);
  drop.lens?.watch?.disconnect();
  drop.lens?.glass.remove();
  reset(drop.bubble);
  drop = null;
}
