// Custom tooltip + the "?" button (D-230, D-249, D-458, docs/phase6a_plan.md §3.8). Built with
// Preact's `h()` directly (no JSX/.tsx): keeps the toolchain to tsc + esbuild, nothing else.
import { cloneElement, createContext, h, isValidElement, render, type ComponentChildren, type VNode } from "preact";
import { useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { plain, renderText, type Text } from "../glossary.ts";
import { motionLevel, tipFlowOut, tipPop, tipRecolor } from "../motion.ts";
import { areaOf, NOTHING } from "./areas.ts";
import { inputKind, watchInput } from "./input.ts";
import { bridge, collapse, hasWords, keyWords, onTheWay, openWord, restOn, wordAt } from "./keywords.ts";
import { endGuide, guideAllows, guideClosed, guideKeeps, guideOpened, guideReading, guiding, onGuideEnd, startGuide } from "./guide.ts";
import { endDrop, glassBox, holdDrop, restDrop, stayDrop, stirDrop, swingDrop } from "./lens.ts";
import { HINT_HEIGHT, hintPlace, inkFor, paintOf } from "./tipColor.ts";
import { type Box, flowBack, stopPour } from "./liquid.ts";
import { LONG_PRESS_MS, LongPress, type ClosedBy, type OpenedBy, type Point, REST_MS, TipController,
  type TipHandle } from "./tipControl.ts";

// Whether the "?" is pressed, in memory only (design §9.8), shared by every "?" on the page.
let guideAsked = false;
const guideListeners = new Set<() => void>();

function askGuide(value: boolean): void {
  guideAsked = value;
  for (const listener of guideListeners) {
    listener();
  }
}

onGuideEnd(() => askGuide(false));

function useGuideAsked(): boolean {
  const [value, setValue] = useState(guideAsked);
  useEffect(() => {
    const listener = (): void => setValue(guideAsked);
    guideListeners.add(listener);
    listener();
    return () => {
      guideListeners.delete(listener);
    };
  }, []);
  return value;
}

export function VerboseToggle() {
  const asked = useGuideAsked();
  return h(
    Tooltip,
    {
      control: true,
      text: "Shows you how to get an explanation of anything here, in a few seconds. Press again to end it.",
      children: h(
        "button",
        {
          type: "button",
          className: asked ? "verbose-toggle verbose-toggle--on" : "verbose-toggle",
          "aria-pressed": asked ? "true" : "false",
          "aria-label": "How to get explanations",
          onClick: (event: MouseEvent) => {
            askGuide(!guideAsked);
            if (guideAsked) startGuide(event.currentTarget as HTMLElement, event.detail === 0);
            else endGuide();
          },
        },
        "?",
      ),
    },
  );
}

/** A click or a focus by something that can rest on a thing without pressing it. */
const rests = (pointerType?: string): boolean => inputKind(pointerType) === "mouse";

export { LONG_PRESS_MS, LongPress, REST_MS };

// ---- the page's one set of listeners ------------------------------------------

const handles = new WeakMap<object, TipHandle>();
const elements = new WeakMap<TipHandle, Element>();

function anchorOf(node: unknown): TipHandle | null {
  for (let at = node as { parentNode?: unknown } | null | undefined; at !== null && at !== undefined;
    at = at.parentNode as { parentNode?: unknown } | null) {
    const found = handles.get(at);
    if (found !== undefined) return found;
  }
  return areaHandle(node);
}

// ---- parts of the page (areas.ts) ------------------------------------------------

const areas = new WeakMap<Element, TipHandle>();
/** Bare background, one for the page. */
const nothing = new WeakMap<Document, TipHandle>();

function areaHandle(node: unknown): TipHandle | null {
  const page = (node as Node | null | undefined)?.ownerDocument;
  if (page === null || page === undefined || page.body === null || typeof page.createElement !== "function") {
    return null;
  }
  const area = areaOf(node);
  const known = area === null ? nothing.get(page) : areas.get(area.element);
  if (known !== undefined) return known;
  const element = area?.element ?? page.body;
  const handle = standing(page, element, area?.text ?? NOTHING, area === null);
  elements.set(handle, element);
  if (area === null) nothing.set(page, handle);
  else areas.set(element, handle);
  return handle;
}

/** A tooltip for a part that is no component: its bubble is made when it shows and removed after. */
function standing(page: Document, element: Element, text: Text, bare: boolean): TipHandle {
  let handle: TipHandle;
  let shown: HTMLElement | null = null;
  let by: OpenedBy = "mouse";
  const away = (): void => {
    const bubble = shown?.firstElementChild as HTMLElement | null | undefined;
    if (bubble?.matches(":popover-open") === true) bubble.hidePopover();
    shown?.remove();
    shown = null;
  };
  handle = {
    control: false,
    content: false,
    area: true,
    focusable: false,
    contains: (node) => shown?.contains(node as Node) !== true && areaOf(node)?.element === (bare ? undefined : element),
    inBubble: (node) => shown?.contains(node as Node) === true,
    show(how, at) {
      away();
      by = how;
      const words = guideOpened(element, how);
      shown = page.createElement("span");
      // no words of its own to stand beside: it stands at the pointer
      shown.style?.setProperty("position", "fixed");
      shown.style?.setProperty("left", `${at?.x ?? 0}px`);
      shown.style?.setProperty("top", `${at?.y ?? 0}px`);
      handles.set(shown, handle);
      shown.className = bare ? "tooltip--content tip-area tip-area--bare" : "tooltip--content tip-area";
      shown.setAttribute("data-tooltip-open", "true");
      const bubble = page.createElement("span");
      bubble.className = "tooltip-bubble";
      bubble.setAttribute("role", "tooltip");
      if (words !== null || typeof text === "string") bubble.textContent = words ?? plain(text);
      else render(renderText(text), bubble);
      shown.append(bubble);
      (element.closest?.("dialog") ?? page.body).append(shown);
      const held = how === "touch" && at !== null;
      // a part is large: its words stand at the pointer, not around the whole of it
      if (!held) placeFloat(shown, bubble, at);
      // one entry's colour is its project's; a larger part has none of its own
      const paint = element.matches?.("article, .item, .thread, .project") === true ? element as HTMLElement : shown;
      if (held) {
        page.documentElement.style.setProperty("--held", paintOf(paint).color);
        holdDrop(bubble, at, motionLevel() !== "off");
      }
      dress(paint as HTMLElement, bubble, how);
    },
    stir: (at, energy, axis) => {
      const bubble = shown?.firstElementChild ?? null;
      if (hasWords(bubble)) stayDrop(true, inside(bubble!.getBoundingClientRect(), at));
      stirDrop(at, energy, axis);
    },
    hide(why) {
      const bubble = shown?.firstElementChild as HTMLElement | null | undefined;
      if (bubble !== null && bubble !== undefined && typeof bubble.getBoundingClientRect === "function") {
        leave(bubble, why);
      }
      away();
      guideClosed(element, why, by);
    },
  };
  return handle;
}

// ---- the bubble that is up, and its marked words (keywords.ts) --------------------

/** The one showing, and where the finger or pointer last was on the thing it explains. */
let shownBubble: HTMLElement | null = null;
let from: Point = { x: 0, y: 0 };
/** The coloured part the one showing came out of, and goes back into. */
let source: Box | null = null;

/** What is under a sliding finger: a marked word opens, and the way to the bubble counts as the bubble. */
function under(page: Document, x: number, y: number): unknown {
  const bubble = shownBubble;
  const found: unknown = page.elementFromPoint?.(x, y) ?? null;
  if (bubble === null || guiding() || !hasWords(bubble)) return found;
  const word = wordAt(bubble, { x, y });
  const box = bubble.getBoundingClientRect();
  restOn(bubble, word, () => from);
  if (word !== null || inside(box, { x, y })) return bubble;
  if (anchorOf(found) === anchorOf(bubble)) from = { x, y };
  else if (onTheWay(box, from, { x, y })) return bubble;
  return found;
}

/** A marked word pressed (at once) or pointed at (after a rest) opens; nothing else happens. */
function reach(event: Event, rest = false): boolean {
  const word = (event.target as Element | null)?.closest?.<HTMLElement>(".kw[data-kw]") ?? null;
  const bubble = word?.closest<HTMLElement>(".tooltip-bubble") ?? null;
  if (word === null || bubble === null) return false;
  const box = bubble.getBoundingClientRect();
  // a pointer is on the bubble itself: it opens away from the thing explained
  const away = bubble.hasAttribute("data-held") ? from : { x: (event as PointerEvent).clientX,
    y: bubble.closest("[data-tip-side='below']") === null ? box.bottom + 1 : box.top - 1 };
  if (rest) restOn(bubble, word, () => away);
  else openWord(bubble, word, away);
  return true;
}

/** The bubble goes: it pops, or leaves its drop to the next. */
function leave(bubble: HTMLElement, why: ClosedBy): void {
  if (bubble.style?.getPropertyValue === undefined) return;
  if (shownBubble === bubble) shownBubble = null;
  const box = bubble.getBoundingClientRect();
  const color = bubble.style.getPropertyValue("--tip");
  // only one that makes way for another is travelled from
  trail = why === "moved" ? { box, color, time: Date.now() } : null;
  // shaken, it bursts; let go of, it flows back into its element (D-501); making way, its paint goes on
  if (why === "burst") {
    stopPour();
    bubble.setAttribute("data-pop", "true");
    tipPop(box, color, true, glassBox());
  } else if (why !== "moved") {
    if (motionLevel() === "vivid" && source !== null) flowBack(bubble, source);
    else stopPour();
  }
  // the next one takes the drop and its glass over
  if (why !== "moved") endDrop();
}

const controllers = new WeakMap<Document, TipController>();

/** Listens to the whole page, once: every tooltip only says which element is its own. */
function controllerOf(page: Document): TipController {
  const known = controllers.get(page);
  if (known !== undefined) return known;
  const controller = new TipController({
    anchorOf,
    hit: (x, y) => under(page, x, y),
    stays: () => {
      if (guiding() || shownBubble === null || !hasWords(shownBubble)) return false;
      shownBubble.setAttribute("data-stays", "true");
      restDrop();
      return true;
    },
    selecting: () => (typeof window === "undefined" ? "" : window.getSelection?.()?.toString() ?? "") !== "",
    guard: (on) => page.documentElement?.toggleAttribute("data-taphold", on),
    allows: (handle) => guideAllows(elements.get(handle)!),
    keeps: (handle) => guideKeeps(elements.get(handle)!),
    reading: (handle) => guideReading(elements.get(handle)!),
    now: () => Date.now(),
    focusesItself: typeof window !== "undefined" && "GestureEvent" in window,
  });
  controllers.set(page, controller);
  watchInput(page);
  const listen = <E extends Event>(type: string, run: (event: E) => void, passive = true): void =>
    page.addEventListener(type, run as (event: Event) => void, { capture: true, passive });
  listen<PointerEvent>("pointerover", (event) => {
    if (event.pointerType === "mouse" && !reach(event, true)) {
      if (shownBubble !== null) restOn(shownBubble, null, () => from);
      from = { x: event.clientX, y: event.clientY };
    }
    controller.pointerOver(event);
  });
  listen<PointerEvent>("pointerout", (event) => {
    if (event.pointerType === "mouse" && event.relatedTarget === null) controller.pointerLeft();
  });
  listen<PointerEvent>("pointermove", (event) => controller.pointerMove({
    target: event.target, pointerType: event.pointerType, clientX: event.clientX, clientY: event.clientY,
    // the places in between, on the clock the controller reads
    passed: event.getCoalescedEvents?.().map((one) => ({ x: one.clientX, y: one.clientY,
      time: Date.now() + one.timeStamp - event.timeStamp })),
  }));
  listen<PointerEvent>("pointerdown", (event) => {
    if (shownBubble?.contains(event.target as Node) !== true) from = { x: event.clientX, y: event.clientY };
    controller.pointerDown(event);
  });
  listen<PointerEvent>("pointerup", (event) => controller.pointerUp(event));
  listen("pointercancel", () => controller.pointerCancel());
  listen("touchcancel", () => controller.touchCancel());
  if (typeof window !== "undefined") window.visualViewport?.addEventListener("resize", () => controller.resized());
  listen<TouchEvent>("touchmove", (event) => {
    const touch = event.touches?.[0];
    if (touch !== undefined) controller.touchMove(touch.clientX, touch.clientY);
  });
  // not passive: from the second touch of a tap and hold on, the browser neither selects nor shows its menu
  listen("touchstart", (event) => {
    if (controller.again && event.cancelable) event.preventDefault();
  }, false);
  // not passive: a held finger that slides on must neither scroll the page nor end in a press
  for (const type of ["touchmove", "touchend"]) {
    listen(type, (event) => {
      if ((type === "touchend" ? controller.hush : controller.owns) && event.cancelable) event.preventDefault();
      if (type === "touchend") controller.lift();
    }, false);
  }
  // the "?" itself is pressed at once, so that a second press ends its guide
  // a press always presses: explanations come by holding, never instead of the button's own action
  listen<PointerEvent>("click", (event) => {
    if (reach(event)) {
      event.preventDefault();
      event.stopPropagation();
    } else controller.click(event, rests(event.pointerType));
  }, false);
  listen("focusin", (event) => controller.focusIn(event.target,
    (event.target as Element | null)?.matches?.(":focus-visible") === true, rests()));
  listen("focusout", (event) => controller.focusOut(event.target));
  listen<KeyboardEvent>("keydown", (event) => {
    controller.key(event.key);
    // while a bubble with marked words is up, up and down go through them
    if (shownBubble !== null && keyWords(shownBubble, event.key)) event.preventDefault();
    else walk(page, event);
  }, false);
  listen("input", (event) => controller.input(event.target));
  // scrolling under a resting mouse; a finger's scroll starts with a press, which closes by itself
  listen("wheel", () => controller.close());
  listen("contextmenu", (event) => controller.contextMenu(event), false);
  listen("dragstart", (event) => controller.contextMenu(event), false);
  listen("selectstart", (event) => controller.contextMenu(event), false);
  return controller;
}

/** Whether this is inside something that explains itself. */
const Explained = createContext(false);

// ---- one tab stop per section (roving) ----------------------------------------

/** What holds a set of explanations that the keyboard walks with the arrow keys. */
const GROUPS = "article, .item, .thread, .project, .tiles, .phases, .lineup, .notices, .inbox, .past, .topbar, "
  + ".nav, dialog, section, main";

/** Of each group's stops the one that takes Tab: the one last stood on, else the first. */
export function tabStops<T>(stops: readonly T[], groupOf: (stop: T) => unknown, kept: (stop: T) => boolean):
  Set<T> {
  const chosen = new Map<unknown, T>();
  for (const stop of stops) {
    const group = groupOf(stop);
    if (!chosen.has(group) || kept(stop)) chosen.set(group, stop);
  }
  return new Set(chosen.values());
}

const groupOf = (stop: Element): Element | null => stop.closest(GROUPS);
let roving = false;

/** Once after a redraw, however many tooltips it held. */
function rove(page: Document): void {
  if (roving || typeof page.querySelectorAll !== "function") return;
  roving = true;
  queueMicrotask(() => {
    roving = false;
    const stops = [...page.querySelectorAll<HTMLElement>("[data-stop]")];
    if (stops.length === 0 || typeof stops[0]?.closest !== "function") return;
    const chosen = tabStops(stops, groupOf, (stop) => stop.hasAttribute("data-kept"));
    for (const stop of stops) stop.tabIndex = chosen.has(stop) ? 0 : -1;
  });
}

const STEPS: Readonly<Record<string, number>> = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 };

/** The arrow keys on a stop go to its neighbour in the group, which takes Tab from then on. */
function walk(page: Document, event: KeyboardEvent): void {
  const target = event.target as HTMLElement | null;
  const step = STEPS[event.key];
  if (step === undefined || target?.hasAttribute?.("data-stop") !== true) return;
  const group = groupOf(target);
  const stops = [...page.querySelectorAll<HTMLElement>("[data-stop]")].filter((stop) => groupOf(stop) === group);
  const next = stops[(stops.indexOf(target) + step + stops.length) % stops.length];
  if (next === undefined || next === target) return;
  event.preventDefault();
  for (const stop of stops) {
    stop.toggleAttribute("data-kept", stop === next);
    stop.tabIndex = stop === next ? 0 : -1;
  }
  next.focus();
}

/** Where the last one stood, so that the next can flow over from there. */
let trail: { readonly box: DOMRect; readonly color: string; readonly time: number } | null = null;
const FLOW_OVER_MS = 200;

const inside = (box: DOMRect, at: Point): boolean =>
  at.x >= box.left && at.x <= box.right && at.y >= box.top && at.y <= box.bottom;

const bubbleOf = (anchor: HTMLElement): HTMLElement | null =>
  anchor.querySelector?.<HTMLElement>(":scope > .tooltip-bubble") ?? null;

/** Gives the bubble its colour, places the hint and lets the paint flow. */
function dress(anchor: HTMLElement, bubble: HTMLElement, by: OpenedBy): void {
  if (typeof getComputedStyle !== "function" || typeof anchor.closest !== "function") return;
  const { color, from } = paintOf(anchor);
  source = from;
  bubble.removeAttribute("data-gone");
  const root = getComputedStyle(document.documentElement);
  bubble.style.setProperty("--tip", color);
  bubble.style.setProperty("--tip-ink", inkFor(color, root.getPropertyValue("--bg").trim(),
    root.getPropertyValue("--fg").trim()));
  bubble.setAttribute("data-by", by);
  bubble.removeAttribute("data-pop");
  bubble.removeAttribute("data-stays");
  collapse(bubble);
  bridge(bubble);
  shownBubble = bubble;
  const bar = anchor.closest("dialog") === null ? document.querySelector(".topbar") : null;
  const ceiling = bar === null || bar.contains(anchor) ? 0 : bar.getBoundingClientRect().bottom;
  const box = bubble.getBoundingClientRect();
  const hint = hintPlace(box, ceiling, document.documentElement.clientWidth);
  // a held one's hint is on the far side from the magnifier (lens.ts), and it is never at an edge
  if (!bubble.hasAttribute("data-held")) bubble.setAttribute("data-hint", hint.side);
  bubble.style.setProperty("--hint-shift", `${bubble.hasAttribute("data-held") ? 0 : hint.shift}px`);
  const last = trail !== null && Date.now() - trail.time < FLOW_OVER_MS ? trail : null;
  if (last !== null) tipRecolor(bubble, color, last.color);
  // a held one is already where the finger has it
  comeOut(bubble, from, last?.box ?? null);
}

/** A first one flows out of its element. One that takes over from another keeps its full size while the finger or
 * pointer moves (D-542): a held one is carried on by the drop (lens.ts), a mouse's swings over from where the
 * last stood. */
export function comeOut(bubble: HTMLElement, from: Box, last: DOMRect | null): void {
  const level = motionLevel();
  if (!bubble.hasAttribute("data-held") && level !== "off") {
    if (last === null || level !== "vivid") swingDrop(bubble);
    else {
      const box = bubble.getBoundingClientRect();
      swingDrop(bubble, { x: last.left + last.width / 2 - box.left - box.width / 2,
        y: last.top + last.height / 2 - box.top - box.height / 2 });
    }
  }
  // what is still pouring belongs to the one before
  if (last !== null && level === "vivid") stopPour();
  else tipFlowOut(bubble, from);
}

export interface TooltipProps {
  /** The element that is explained, by default a span around the children. */
  readonly as?: string;
  /** What is read and not pressed (a message, a whole conversation): hover explains only after a rest, a tap
   * does nothing, selecting stays the browser's, and the explanation is drawn over everything. */
  readonly content?: boolean;
  /** A content explanation that takes a tab stop. */
  readonly focusable?: boolean;
  /** Further attributes of that element. */
  readonly attrs?: Readonly<Record<string, unknown>> | undefined;
  /** The bubble's words, the ones explained further marked (glossary.ts). */
  readonly text: Text;
  readonly children: ComponentChildren;
  /** The child is a button or link: the wrapper takes no tab stop, and on a touch screen a tap
   * presses it at once (with the "?" switch on, the first tap explains and the second presses). */
  readonly control?: boolean;
  readonly className?: string;
}

const EDGE = 8;

export interface Rect {
  readonly top: number;
  readonly bottom: number;
  readonly left: number;
  readonly right: number;
}

/** Above or below, by where the bubble has room: inside `room` (below the top bar, above the phone's bottom
 * menu) and over nothing in `keep`. Above wins when both do. `scroll` is how far the page would have to move
 * for that side when neither has room. */
export function pickSide(above: Rect, below: Rect, anchor: Rect, room: { readonly top: number;
  readonly bottom: number }, keep: readonly Rect[]): { readonly side: "above" | "below"; readonly scroll: number } {
  const clear = (bubble: Rect): boolean => keep.every((other) => bubble.right <= other.left
    || bubble.left >= other.right || bubble.bottom <= other.top || bubble.top >= other.bottom);
  const fits = (bubble: Rect): boolean => bubble.top >= room.top && bubble.bottom <= room.bottom && clear(bubble);
  if (fits(above)) return { side: "above", scroll: 0 };
  if (fits(below)) return { side: "below", scroll: 0 };
  // neither: the page can move up to make room below, as long as the anchor stays in sight
  const up = below.bottom - room.bottom;
  if (clear(below) && anchor.top - up >= room.top) return { side: "below", scroll: Math.ceil(up) };
  if (clear(above)) return { side: "above", scroll: Math.floor(above.top - room.top) };
  return { side: anchor.top - room.top >= room.bottom - anchor.bottom ? "above" : "below", scroll: 0 };
}

/** The top of the phone's bottom menu; elsewhere the bottom of the window. */
function floorOf(): number {
  const menu = document.querySelector(".nav");
  if (menu !== null && getComputedStyle(menu).position === "fixed") {
    const rect = menu.getBoundingClientRect();
    if (rect.top > window.innerHeight / 2) return rect.top;
  }
  return window.innerHeight;
}

/** Keeps an open bubble readable: on the side that has room (a tile's never over the usage tiles) and
 * pushed sideways at the edges. Set through the CSSOM (`style.setProperty`), which the CSP's
 * style-src 'self' allows; a `style` attribute in the markup it would not. */
function place(anchor: HTMLElement): void {
  const bubble = anchor.querySelector<HTMLElement>(":scope > .tooltip-bubble");
  if (bubble === null) return;
  const width = document.documentElement.clientWidth;
  const measure = (side: "above" | "below"): { readonly rect: Rect; readonly shift: number } => {
    if (side === "below") anchor.setAttribute("data-tip-side", "below");
    else anchor.removeAttribute("data-tip-side");
    bubble.style.setProperty("--tip-shift", "0px");
    const rect = bubble.getBoundingClientRect();
    let shift = 0;
    if (rect.left < EDGE) shift = EDGE - rect.left;
    else if (rect.right > width - EDGE) shift = width - EDGE - rect.right;
    return { shift, rect: { top: rect.top, bottom: rect.bottom, left: rect.left + shift, right: rect.right + shift } };
  };
  const show = (side: "above" | "below"): void => {
    bubble.style.setProperty("--tip-shift", `${Math.round(measure(side).shift)}px`);
  };
  const bar = document.querySelector(".topbar");
  const ceiling = bar === null || bar.contains(anchor) ? 0 : bar.getBoundingClientRect().bottom;
  // the menu's own explanations are laid out by styles.css
  if (anchor.closest(".nav") !== null) {
    show(measure("above").rect.top < ceiling + EDGE ? "below" : "above");
    return;
  }
  const tile = anchor.classList.contains("tile");
  const keep = tile ? [...document.querySelectorAll(".tile--usage")].map((other) => other.getBoundingClientRect()) : [];
  const inBar = bar !== null && bar.contains(anchor);
  // above, the hint needs its room too
  const high = measure("above").rect;
  const picked = pickSide({ ...high, top: high.top - HINT_HEIGHT }, measure("below").rect,
    anchor.getBoundingClientRect(),
    { top: ceiling + EDGE, bottom: (inBar ? window.innerHeight : floorOf()) - EDGE }, keep);
  show(picked.side);
  // only on a touch screen: under a mouse the page would move away from the pointer
  if (tile && picked.scroll !== 0 && !rests()) window.scrollBy(0, picked.scroll);
}

/** For an explanation that must not be cut off (a text, or one in a list that scrolls or in a dialog): in the
 * browser's top layer, above what is explained, else below it, and for something taller than the screen next to
 * where the pointer is. A finger gets it below, where the browser's own selection menu is not. */
function placeFloat(anchor: HTMLElement, bubble: HTMLElement, at: { readonly x: number; readonly y: number }
  | null): void {
  bubble.setAttribute("data-float", "true");
  bubble.setAttribute("popover", "manual");
  if (bubble.matches(":popover-open") === false) bubble.showPopover?.();
  const rect = anchor.getBoundingClientRect();
  const size = bubble.getBoundingClientRect();
  const bar = anchor.closest("dialog") === null ? document.querySelector(".topbar") : null;
  const ceiling = (bar === null || bar.contains(anchor) ? 0 : bar.getBoundingClientRect().bottom) + EDGE;
  const floor = (bar?.contains(anchor) === true ? window.innerHeight : floorOf()) - EDGE;
  const above = rect.top - 6 - size.height;
  // below, the hint stands between the two
  const below = rect.bottom + 6 + HINT_HEIGHT;
  const fitsAbove = above - HINT_HEIGHT >= ceiling;
  const fitsBelow = below + size.height <= floor;
  let top: number;
  if (fitsBelow && (!rests() || !fitsAbove)) top = below;
  else if (fitsAbove) top = above;
  else {
    const y = at?.y ?? Math.max(rect.top, ceiling);
    top = y - 24 - size.height >= ceiling ? y - 24 - size.height : Math.min(y + 24, floor - size.height);
  }
  const width = document.documentElement.clientWidth;
  const middle = at !== null && rect.width > size.width ? at.x : rect.left + rect.width / 2;
  bubble.style.setProperty("top", `${Math.round(Math.max(ceiling, top))}px`);
  bubble.style.setProperty("left",
    `${Math.round(Math.max(EDGE, Math.min(middle - size.width / 2, width - EDGE - size.width)))}px`);
}

/** A button's words in a span of their own: a browser starts no selection on a `<button>` itself (Chromium:
 * HTMLButtonElement::CanStartSelection is false), only on what is in one, and a long press has to select the
 * words. The span is stretched over the whole button by styles.css. */
function pressText(child: VNode<{ readonly children?: ComponentChildren }>): ComponentChildren[] {
  const words = child.props.children;
  return child.type === "button" && (typeof words === "string" || typeof words === "number")
    ? [h("span", { className: "press-text" }, words)] : [];
}

/**
 * Instant, custom hover/focus/tap/long-press tooltip (D-230, D-458). This component is the element and its
 * text; when it opens and closes is tipControl.ts, its colour tipColor.ts, its movement motion.ts. The "?"
 * toggle (D-249) swaps in the longer text where one is given. A closed bubble is `display: none`,
 * so it never widens the page.
 */
export function Tooltip(props: TooltipProps) {
  const [open, setOpen] = useState(false);
  const text = renderText(props.text);
  const ref = useRef<HTMLElement | null>(null);
  const control = props.control === true;
  const content = props.content === true;
  const id = useId();
  const within = useContext(Explained);
  /** Takes the keyboard's focus itself, not only through a control inside it. */
  const stop = content ? props.focusable === true : !control;
  // plain text inside something explained is read as it is: a description on each would only be noise
  const described = !control && !(content && !stop && within);
  /** How it was opened, and where the pointer was. */
  const opened = useRef<{ by: OpenedBy; at: Point | null; words: string | null }>(
    { by: "mouse", at: null, words: null });
  const traits = useRef({ control, content, focusable: props.focusable === true });
  traits.current = { control, content, focusable: props.focusable === true };
  // a screen reader reads the text along with whatever takes the focus: the button, or the wrapper
  const children = control && isValidElement(props.children)
    ? cloneElement(props.children, { "aria-describedby": id }, ...pressText(props.children))
    : props.children;

  useLayoutEffect(() => {
    const anchor = ref.current;
    if (anchor === null || typeof document === "undefined") return undefined;
    const controller = controllerOf(document);
    const handle: TipHandle = {
      get control() { return traits.current.control; },
      get content() { return traits.current.content; },
      get focusable() { return traits.current.focusable; },
      contains: (node) => anchor.contains(node as Node),
      inBubble: (node) => bubbleOf(anchor)?.contains(node as Node) === true,
      show: (by, at) => {
        opened.current = { by, at, words: guideOpened(anchor, by) };
        setOpen(true);
      },
      stir: (at, energy, axis) => {
        const bubble = bubbleOf(anchor);
        // a bubble with something of its own to point at holds still under the finger
        if (hasWords(bubble)) stayDrop(true, inside(bubble!.getBoundingClientRect(), at));
        stirDrop(at, energy, axis);
      },
      hide: (why) => {
        const bubble = bubbleOf(anchor);
        if (typeof bubble?.getBoundingClientRect === "function") leave(bubble!, why);
        setOpen(false);
        guideClosed(anchor, why, opened.current.by);
      },
    };
    handles.set(anchor, handle);
    elements.set(handle, anchor);
    if (stop) rove(document);
    return () => {
      if (stop) rove(document);
      handles.delete(anchor);
      controller.forget(handle);
    };
  }, []);

  useLayoutEffect(() => {
    const anchor = ref.current;
    if (!open || anchor === null) return undefined;
    const { by, at } = opened.current;
    // a finger's stands past its magnifier, wherever the thing itself is
    const held = by === "touch" && at !== null && typeof anchor.closest === "function";
    const float = !held && (content || (anchor.closest?.("dialog, .queued-list, .attach-menu") ?? null) !== null);
    const bubble = bubbleOf(anchor);
    const move = (): void => {
      if (float && bubble !== null) placeFloat(anchor, bubble, opened.current.at);
    };
    if (float) {
      move();
      document.addEventListener("scroll", move, true);
    } else if (!held && typeof anchor.closest === "function") place(anchor);
    if (bubble !== null) {
      if (held && at !== null) {
        // the colour first: the magnifier's rim takes it
        document.documentElement.style.setProperty("--held", paintOf(anchor).color);
        holdDrop(bubble, at, motionLevel() !== "off");
      }
      dress(anchor, bubble, by);
    }
    return () => {
      if (float) document.removeEventListener("scroll", move, true);
      if (bubble?.matches(":popover-open") === true) bubble.hidePopover();
      bubble?.removeAttribute("data-held");
      bubble?.removeAttribute("data-stays");
      if (bubble !== null) collapse(bubble);
      if (shownBubble === bubble) shownBubble = null;
    };
    // elements are new at every redraw: only other words place it anew
  }, [open, typeof text === "string" ? text : JSON.stringify(props.text)]);

  return h(
    props.as ?? "span",
    {
      ...props.attrs,
      ref,
      // a text is no inline box like the anchor of a button: its own class keeps it laid out as it is
      className: [content ? "tooltip--content" : "tooltip", props.className ?? ""]
        .filter((name) => name !== "").join(" "),
      "data-tooltip-open": open ? "true" : undefined,
      tabIndex: stop ? 0 : undefined,
      "data-stop": stop ? true : undefined,
      "aria-describedby": described ? id : undefined,
    },
    h(Explained.Provider, { value: true },
      [children, h("span", { id, className: "tooltip-bubble", role: "tooltip" },
        open && opened.current.words !== null ? opened.current.words : text)]),
  );
}
