// A part that a press puts away (a dismissed notice, an answered question; D-551): the paint oozes out from the
// side by the pressed button, in that button's colour, fills the whole part and drains away to the far side, while
// what is below moves up with the draining. One movement. A view only marks the part with `data-part`: the action
// runs at once, and only a part that really goes is shown leaving; one that stays (a failure) just stays. Where
// parts lie in one another, the outermost one that goes leaves. The room closes at once; what is around it then
// moves by `translate`, and the paint by a clip path: nothing is laid out again while it runs (D-536). That is
// Vivid; under "minimal" there is no paint (D-628): the part fades, then what is below slides up.
// One press makes one movement, in one place (D-671): the latest press speaks for a part, a press in a popup for
// all of the page; a popup leaves alone, and what goes behind an open one is just gone.
import { motionLevel, MS, yieldTo } from "./motion.ts";
import { empty, flowWay, full, gone, liquid, paintMs, shapes, type Paint, type Spot } from "./ooze.ts";

/** Filling and draining together. */
export const LEAVE_MS = paintMs(800);
/** The share of the time until all is covered and the draining starts. */
export const COVERED = 0.45;
/** A press counts for this long: the answer that takes the part away may take its time. */
const WAIT_MS = 8000;

type Box = { readonly left: number; readonly top: number; readonly width: number; readonly height: number };
/** Where an element around a part stood when the button was pressed. */
type Place = readonly [element: HTMLElement, top: number, after: boolean];

interface Held {
  readonly part: HTMLElement;
  readonly box: Box;
  /** A popup's: what dims the page behind it. */
  readonly dim: string;
  readonly places: readonly Place[];
}

interface Pressed {
  /** The parts around the button, the innermost first. */
  readonly held: readonly Held[];
  /** Where the paint comes from: the pressed button, or the side a swiped part started from. */
  readonly button: Pick<Element, "getBoundingClientRect">;
  readonly label: string;
  /** A swiped part under "minimal" slides on this far as it fades (D-628). */
  readonly slide?: number;
  readonly ink: string;
  readonly scrolled: number;
  /** How far the page was scrolled while the part still stood: not the same as what its going scrolls. */
  scroll: number;
  readonly until: number;
}

const pressed = new Set<Pressed>();
let latest: { readonly box: Box; readonly popup: Element | null; readonly until: number } | null = null;
const moving = new WeakMap<Element, Animation>();
let watch: MutationObserver | null = null;
let said: HTMLElement | null = null;

/** The elements around `part`, at every level up to the page's body: what may move when it goes. Those before it
 * move only where the page was scrolled to its end. */
function around(part: HTMLElement): Place[] {
  const found: Place[] = [];
  for (let at: HTMLElement | null = part; at !== null && at !== document.body; at = at.parentElement) {
    let after = false;
    for (const other of at.parentElement?.children ?? []) {
      if (other === at) after = true;
      // what is held to the window does not move with the page (nor the top bar: translated, it would take the
      // bottom bar inside it along), and what is leaving stays where it is
      else if (!other.hasAttribute("data-leaving") && !/fixed|sticky/.test(getComputedStyle(other).position)) {
        found.push([other as HTMLElement, other.getBoundingClientRect().top, after]);
      }
    }
  }
  return found;
}

/** The place on the edge of `box` nearest to the middle of `button`, as shares of the box: where the paint comes
 * from. */
export function spotByButton(box: Box, button: Box): Spot {
  const share = (at: number): number => Math.max(0, Math.min(1, at));
  const x = share((button.left + button.width / 2 - box.left) / box.width);
  const y = share((button.top + button.height / 2 - box.top) / box.height);
  const off = [x * box.width, (1 - x) * box.width, y * box.height, (1 - y) * box.height];
  const near = off.indexOf(Math.min(...off));
  return near === 0 ? { x: 0, y } : near === 1 ? { x: 1, y } : near === 2 ? { x, y: 0 } : { x, y: 1 };
}

/** The colour a press puts on `button`. */
function inkOf(button: Element): string {
  const style = getComputedStyle(button);
  const ground = style.backgroundColor;
  if (ground !== "transparent" && !/[,/] ?0\)$/.test(ground)) return ground;
  return style.getPropertyValue("--flow-fill").trim() || style.color;
}

function remember(event: Event): void {
  const target = event.target instanceof Element ? event.target : null;
  const button = target?.closest("button") ?? null;
  const popup = button?.closest("dialog") ?? null;
  if (button !== null) latest = { box: button.getBoundingClientRect(), popup, until: performance.now() + WAIT_MS };
  const parts: HTMLElement[] = [];
  for (let at = button?.closest<HTMLElement>("[data-part]"); at; at = at.parentElement?.closest<HTMLElement>("[data-part]")) {
    parts.push(at);
  }
  if (button === null || parts.length === 0 || button.hasAttribute("aria-expanded")) {
    // pressing something else on the page: what goes from now on is not of the earlier press's doing
    if (button !== null || target?.closest("a[href]")) pressed.clear();
    return;
  }
  // an earlier press on what this one is in (a step's "Next") no longer says how it goes
  for (const one of pressed) {
    if (popup !== null || one.button === button || parts.includes(one.held[0]!.part)) pressed.delete(one);
  }
  hold(parts, { button, label: button.getAttribute("aria-label") ?? button.textContent?.trim() ?? "",
    ink: motionLevel() === "vivid" ? inkOf(button) : "" });
}

/** Notes how `parts` stand now, to show them leaving if they go. */
function hold(parts: readonly HTMLElement[], how: Pick<Pressed, "button" | "label" | "ink" | "slide">): void {
  pressed.add({ ...how,
    held: parts.map((part) => ({ part, box: part.getBoundingClientRect(), places: around(part),
      dim: part.localName === "dialog" ? getComputedStyle(part, "::backdrop").backgroundColor : "" })),
    scrolled: window.scrollY, scroll: window.scrollY, until: performance.now() + WAIT_MS });
  watch?.observe(document.body, { childList: true, subtree: true });
}

/** A part about to be put away by a swipe or a key rather than a button: the same movement as for a press
 * (D-551), in `ink`, coming from `from`. */
export function putAway(part: HTMLElement, how: { readonly ink: string; readonly from: Box; readonly label: string;
  readonly slide?: number }): void {
  if (typeof window === "undefined" || watch === null) return;
  // a button's press on it has been noted already: this one speaks for it
  for (const one of pressed) if (one.held[0]!.part === part) pressed.delete(one);
  hold([part], { button: { getBoundingClientRect: () => how.from as DOMRect }, label: how.label,
    ink: motionLevel() === "vivid" ? how.ink : "", ...(how.slide === undefined ? {} : { slide: how.slide }) });
}

function onScroll(): void {
  for (const one of pressed) if (one.held[0]!.part.isConnected) one.scroll = window.scrollY;
}

/** Puts `element`, out of the flow, over `box` of the window; it scrolls with the page from there. */
function setOver(element: HTMLElement, box: Box): void {
  Object.assign(element.style, { position: "absolute", left: "0px", top: "0px", right: "auto", bottom: "auto",
    width: `${box.width}px`, height: `${box.height}px`, margin: "0", boxSizing: "border-box",
    pointerEvents: "none" });
  const at = element.getBoundingClientRect();
  element.style.left = `${box.left - at.left}px`;
  element.style.top = `${box.top - at.top}px`;
}

/** `top`, the element that was taken out with `part` in it, put back as far as needed to show `part` where it
 * stood; around it only hollow copies of what it lay in, so that it keeps its look. */
function ghost(part: HTMLElement, top: Element, home: Element): HTMLElement {
  let outer: HTMLElement = part;
  if (part !== top) {
    for (let at = part.parentElement; at !== null; at = at === top ? null : at.parentElement) {
      const hollow = at.cloneNode(false) as HTMLElement;
      hollow.removeAttribute("id");
      hollow.style.display = "contents";
      hollow.append(outer);
      outer = hollow;
    }
  }
  // nothing on it can be pressed or read
  outer.setAttribute("inert", "");
  outer.setAttribute("aria-hidden", "true");
  outer.setAttribute("data-leaving", "");
  part.setAttribute("data-leaving", "");
  part.removeAttribute("data-part");
  for (const element of part.querySelectorAll("[id], [data-part]")) {
    element.removeAttribute("id");
    element.removeAttribute("data-part");
  }
  // a dialog taken off the page was closed with it. It stays on the top layer, above a popup that the same
  // press opened
  const raised = part.localName === "dialog" && typeof part.showPopover === "function";
  if (raised) part.setAttribute("popover", "manual");
  else if (part.localName === "dialog") part.setAttribute("open", "");
  home.append(outer);
  if (raised) part.showPopover();
  return outer;
}

/** The dimming behind a popup goes with it, not at once. */
function lift(dim: string, home: Element): void {
  const veil = document.createElement("div");
  veil.className = "leave-veil";
  veil.setAttribute("aria-hidden", "true");
  veil.setAttribute("data-leaving", "");
  veil.style.background = dim;
  home.append(veil);
  if (typeof veil.showPopover === "function") {
    veil.setAttribute("popover", "manual");
    veil.showPopover();
  }
  veil.animate([{ opacity: 1 }, { opacity: 0 }],
    { duration: motionLevel() === "minimal" ? MS.quick : LEAVE_MS, fill: "forwards" }).onfinish = () => veil.remove();
}

const recent = (): typeof latest => latest !== null && performance.now() < latest.until ? latest : null;

/** The last press was in a popup that has gone since: what opens now follows on from that popup, not out of a
 * button that is no longer there. */
export const popupLeft = (): boolean => {
  const popup = recent()?.popup ?? null;
  return popup !== null && (!popup.isConnected || popup.hasAttribute("data-leaving"));
};

/** The button last pressed, while what it opens may still come. */
export const pressedBox = (): Box | null => popupLeft() ? null : recent()?.box ?? null;

/** The popup that is open now; one on its way out is not. */
const openPopup = (): Element | null => document.querySelector?.("dialog[open]:not([data-leaving])") ?? null;

/** The part shown leaving from `box`, where it stood. */
function show(one: Pressed, part: HTMLElement, box: Box, dim: string, top: Element, home: Element): void {
  moving.get(part)?.cancel();
  const radius = getComputedStyle(part).borderRadius;
  if (part.localName === "dialog") lift(dim, home);
  const outer = ghost(part, top, home);
  setOver(part, box);
  part.style.zIndex = "5";
  if (motionLevel() === "minimal") {
    const slid = one.slide === undefined ? [{}, {}] : [{ translate: "0 0" }, { translate: `${one.slide}px 0` }];
    part.animate([{ opacity: 1, ...slid[0] }, { opacity: 0, ...slid[1] }], { duration: MS.quick, fill: "forwards" })
      .onfinish = () => outer.remove();
    return;
  }
  const ms = LEAVE_MS;
  const paint = document.createElement("div");
  paint.className = "leave-paint";
  paint.setAttribute("aria-hidden", "true");
  paint.setAttribute("data-leaving", "");
  Object.assign(paint.style, { background: one.ink, borderRadius: radius, zIndex: "6" });
  home.append(paint);
  if (part.localName === "dialog" && typeof paint.showPopover === "function") {
    paint.setAttribute("popover", "manual");
    paint.showPopover();
  }
  setOver(paint, box);
  const done = (): void => {
    paint.remove();
    outer.remove();
  };
  // gone once it is covered
  part.animate([{ opacity: 1 }, { opacity: 1, offset: COVERED }, { opacity: 0, offset: COVERED + 0.01 },
    { opacity: 0 }], { duration: ms, fill: "forwards" });
  const of = liquid({ w: box.width, h: box.height }, spotByButton(box, one.button.getBoundingClientRect()),
    Math.floor(box.height + box.top));
  const seed = Math.floor(box.width);
  const way: Paint[] = [...flowWay(of, empty(of), full(of), ms * COVERED, seed),
    ...flowWay(of, full(of), gone(of), ms * (1 - COVERED), seed + 1).slice(1)];
  // the id: work that can wait does, while paint runs (flow.ts)
  paint.animate(shapes(of, way).map((clipPath) => ({ clipPath })), { duration: ms, fill: "forwards", id: "flow" })
    .onfinish = done;
}

/** What is around stands where it stood until the draining, then comes to its place with it. */
function close(places: readonly Place[], scrolled: number): void {
  const calm = motionLevel() === "minimal";
  // calm: the rest starts once the part has all but faded, so that no text lies on text
  const [wait, ms] = calm ? [MS.quick - 50, MS.quick - 50 + MS.move] : [COVERED * LEAVE_MS, LEAVE_MS];
  const moves: [HTMLElement, number][] = [];
  for (const [element, was] of places) {
    if (!element.isConnected) continue;
    moving.get(element)?.cancel();
    const by = was - scrolled - element.getBoundingClientRect().top;
    if (Math.abs(by) >= 1) moves.push([element, by]);
  }
  for (const [element, by] of moves) {
    moving.set(element, element.animate([{ translate: `0 ${by}px`, easing: "linear" },
      { translate: `0 ${by}px`, offset: wait / ms, easing: calm ? "ease" : "cubic-bezier(0.3, 0.2, 0.3, 1)" },
      { translate: "0 0" }], { duration: ms }));
  }
}

const block = "article, [data-part]";
// never a box to write in: its focus would open the phone's keyboard, which is the reader's tap to do (D-673)
const usable = "button:not(:disabled), a[href], input[type='checkbox'], input[type='radio']";

/** The focus on a block or a heading, for those who go by keys or by ear. */
export function focusBlock(element: HTMLElement): void {
  element.setAttribute("tabindex", "-1");
  element.focus({ preventScroll: true });
}

/** Where the focus goes from a part that is gone: the next block or button after it, else the one before, else
 * the page's heading. */
function focusAfter(places: readonly Place[]): void {
  const inOrder = [...places.filter((place) => place[2]), ...places.filter((place) => !place[2]).reverse()];
  for (const [element] of inOrder) {
    if (!element.isConnected) continue;
    const whole = element.matches(block) ? element : element.querySelector<HTMLElement>(block);
    if (whole !== null) return focusBlock(whole);
    const found = element.matches(usable) ? element : element.querySelector<HTMLElement>(usable);
    if (found !== null) return found.focus({ preventScroll: true });
  }
  const heading = document.querySelector<HTMLElement>("main h1, h1");
  if (heading !== null) focusBlock(heading);
}

function announce(label: string): void {
  if (said === null) return;
  const line = said;
  line.textContent = "";
  // a moment empty, so that the same words are read again
  setTimeout(() => { line.textContent = `${label}: done, that part is gone.`; }, 50);
}

function went(records: readonly MutationRecord[]): void {
  const now = performance.now();
  for (const one of pressed) {
    // a popup leaves as itself, whatever goes with it: the paint runs over all of it (D-662)
    const at = one.held.find((held) => held.part.localName === "dialog" && !held.part.isConnected)
      ?? [...one.held].reverse().find((held) => !held.part.isConnected);
    if (at === undefined) {
      if (now > one.until) pressed.delete(one);
      continue;
    }
    pressed.delete(one);
    if (now > one.until) continue;
    let top: Node | null = null;
    const home = records.find((record) => [...record.removedNodes].some((node) => {
      if (node !== at.part && !node.contains(at.part)) return false;
      top = node;
      return true;
    }))?.target;
    // taken away with the whole page: another page is its first drawing
    if (!(home instanceof Element) || !home.isConnected || top === null) continue;
    const lost = document.activeElement === null || document.activeElement === document.body
      || at.part.contains(document.activeElement);
    const scrolled = one.scroll - one.scrolled;
    const popup = at.part.localName === "dialog";
    // behind an open popup there is nothing to show
    const behind = !popup && openPopup()?.contains(home) === false;
    if (!behind && motionLevel() !== "off" && typeof at.part.animate === "function") {
      show(one, at.part, { left: at.box.left, top: at.box.top - scrolled, width: at.box.width,
        height: at.box.height }, at.dim, top, home);
      // a popup takes no room: nothing on the page moves with it
      if (!popup) close(at.places, scrolled);
    }
    if (lost) focusAfter(at.places);
    announce(one.label);
  }
  if (pressed.size === 0) watch?.disconnect();
}

/** Called by installFlow. */
export function installLeave(): void {
  if (typeof MutationObserver !== "function" || typeof document.addEventListener !== "function") return;
  pressed.clear();
  latest = null;
  watch = new MutationObserver(went);
  if (typeof document.createElement === "function") {
    said = document.createElement("div");
    said.className = "leave-said";
    said.setAttribute("role", "status");
    document.body.append?.(said);
  }
  yieldTo(() => [...pressed].some((one) => one.held.some((held) => !held.part.isConnected)));
  document.addEventListener("click", remember, true);
  document.addEventListener("scroll", onScroll, { capture: true, passive: true });
}
