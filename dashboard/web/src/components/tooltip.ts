// Custom tooltip + the "?" verbose toggle (D-230, D-249, D-458, docs/phase6a_plan.md §3.8). Built with
// Preact's `h()` directly (no JSX/.tsx): keeps the toolchain to tsc + esbuild, nothing else.
import { cloneElement, h, isValidElement, type ComponentChildren } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";

// One in-memory toggle for verbose tooltips (D-249): no web storage (design §9.8), so it resets
// on reload; 7b turns it into a per-user setting instead. A module-level value plus a tiny
// listener set keeps every open Tooltip in sync without a state-management package.
let verboseTooltips = false;
const verboseListeners = new Set<() => void>();

export function isVerboseTooltips(): boolean {
  return verboseTooltips;
}

export function setVerboseTooltips(value: boolean): void {
  verboseTooltips = value;
  for (const listener of verboseListeners) {
    listener();
  }
}

function useVerboseTooltips(): boolean {
  const [value, setValue] = useState(verboseTooltips);
  useEffect(() => {
    const listener = (): void => setValue(verboseTooltips);
    verboseListeners.add(listener);
    listener();
    return () => {
      verboseListeners.delete(listener);
    };
  }, []);
  return value;
}

export function VerboseToggle() {
  const verbose = useVerboseTooltips();
  return h(
    Tooltip,
    {
      control: true,
      short: verbose ? "Longer explanations are on." : "Longer explanations are off.",
      verbose: "On: every explanation says more about how things work. On a phone, the first tap on a button then "
        + "explains it and the second one presses it.",
      children: h(
        "button",
        {
          type: "button",
          className: verbose ? "verbose-toggle verbose-toggle--on" : "verbose-toggle",
          "aria-pressed": verbose ? "true" : "false",
          "aria-label": "Longer explanations",
          onClick: () => setVerboseTooltips(!verboseTooltips),
        },
        "?",
      ),
    },
  );
}

function hasHover(): boolean {
  // no `window` under node:test (no DOM at all): treat that, and a browser with no hover
  // pointer, as "tap to show" rather than "hover to show".
  return typeof window !== "undefined" && window.matchMedia !== undefined
    && window.matchMedia("(hover: hover)").matches;
}

export const LONG_PRESS_MS = 450;
/** A finger that moved this far is scrolling, not holding. */
const MOVE_PX = 10;

/** A finger or pen held still (D-458): `onLong` after a moment. The click such a press may end in is not one. */
export class LongPress {
  private readonly onLong: () => void;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private fired = false;
  private x = 0;
  private y = 0;

  constructor(onLong: () => void) {
    this.onLong = onLong;
  }

  /** A press is being held, or was held long enough. */
  get active(): boolean {
    return this.timer !== null || this.fired;
  }

  down(x: number, y: number, pointer: string): void {
    this.reset();
    if (pointer === "mouse") return;
    this.x = x;
    this.y = y;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.fired = true;
      this.onLong();
    }, LONG_PRESS_MS);
  }

  move(x: number, y: number): void {
    if (Math.hypot(x - this.x, y - this.y) > MOVE_PX) this.end();
  }

  /** Lifted, or the browser took the touch over to scroll. */
  end(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  reset(): void {
    this.end();
    this.fired = false;
  }

  /** Whether the press before this click was a long one; asked once. */
  takeClick(): boolean {
    const long = this.fired;
    this.fired = false;
    return long;
  }
}

/** How long the pointer rests on a text before it is explained: passing over it or starting to select must
 * not bring anything up. */
export const REST_MS = 600;

/** Only one explanation is open at a time. */
let closeOpen: (() => void) | null = null;

/** Whether an event happened in this explanation itself and not in one inside it: the innermost one wins. */
function isOwn(anchor: HTMLElement | null, event: Event): boolean {
  const target = event.target as { closest?: (selector: string) => unknown } | null;
  return anchor === null || target?.closest === undefined || target.closest(".tooltip, .tooltip--content") === anchor;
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
  readonly short: string;
  /** What the "?" switch shows instead. */
  readonly verbose: string;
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
  const picked = pickSide(measure("above").rect, measure("below").rect, anchor.getBoundingClientRect(),
    { top: ceiling + EDGE, bottom: (inBar ? window.innerHeight : floorOf()) - EDGE }, keep);
  show(picked.side);
  // only on a touch screen: under a mouse the page would move away from the pointer
  if (tile && picked.scroll !== 0 && !hasHover()) window.scrollBy(0, picked.scroll);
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
  const below = rect.bottom + 6;
  const fitsAbove = above >= ceiling;
  const fitsBelow = below + size.height <= floor;
  let top: number;
  if (fitsBelow && (!hasHover() || !fitsAbove)) top = below;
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

/**
 * Instant, custom hover/focus/tap/long-press tooltip (D-230, D-458): no show delay; the short fade/scale on the
 * way in is CSS only (`prefers-reduced-motion` drops it there, not here, styles.css). The "?"
 * toggle (D-249) swaps in the longer text where one is given. A closed bubble is `display: none`,
 * so it never widens the page.
 */
export function Tooltip(props: TooltipProps) {
  const [open, setOpen] = useState(false);
  const verbose = useVerboseTooltips();
  const text = verbose ? props.verbose : props.short;
  const ref = useRef<HTMLElement | null>(null);
  const control = props.control === true;
  const content = props.content === true;
  const id = useId();
  const [press] = useState(() => new LongPress(() => setOpen(true)));
  /** The wait before a resting pointer is answered; `held`: a mouse button went down on the text. */
  const rest = useRef<{ timer: ReturnType<typeof setTimeout> | null; held: boolean;
    at: { x: number; y: number } | null }>({ timer: null, held: false, at: null });
  const calm = (): void => {
    if (rest.current.timer !== null) clearTimeout(rest.current.timer);
    rest.current.timer = null;
  };
  const resting = (event: MouseEvent): void => {
    rest.current.at = { x: event.clientX, y: event.clientY };
    if (rest.current.held || open) return;
    calm();
    rest.current.timer = setTimeout(() => {
      rest.current.timer = null;
      // what is being read or copied is not covered
      if (typeof window === "undefined" || (window.getSelection?.()?.toString() ?? "") === "") setOpen(true);
    }, REST_MS);
  };
  useEffect(() => () => {
    press.reset();
    calm();
  }, [press]);
  // a screen reader reads the text along with whatever takes the focus: the button, or the wrapper
  const children = control && isValidElement(props.children)
    ? cloneElement(props.children, { "aria-describedby": id })
    : props.children;

  useLayoutEffect(() => {
    const anchor = ref.current;
    if (!open || anchor === null) return undefined;
    const close = (): void => setOpen(false);
    if (closeOpen !== null && closeOpen !== close) closeOpen();
    closeOpen = close;
    const float = content || (anchor.closest?.("dialog, .queued-list, .attach-menu") ?? null) !== null;
    const bubble = float ? anchor.querySelector<HTMLElement>(":scope > .tooltip-bubble") : null;
    const move = (): void => {
      if (bubble !== null) placeFloat(anchor, bubble, rest.current.at);
    };
    if (float) {
      move();
      document.addEventListener("scroll", move, true);
    } else place(anchor);
    return () => {
      if (closeOpen === close) closeOpen = null;
      if (float) document.removeEventListener("scroll", move, true);
      if (bubble?.matches(":popover-open") === true) bubble.hidePopover();
    };
  }, [open, text]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onOutside = (event: Event): void => {
      if (ref.current !== null && event.target instanceof Node && !ref.current.contains(event.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("pointerdown", onOutside);
    return () => document.removeEventListener("pointerdown", onOutside);
  }, [open]);

  const hover = content ? {
    // mouseover, not mouseenter: moving on to an explanation inside this one has to be noticed
    onMouseOver: (event: MouseEvent) => {
      if (!hasHover()) return;
      if (isOwn(ref.current, event)) resting(event);
      else {
        calm();
        setOpen(false);
      }
    },
    onMouseMove: (event: MouseEvent) => {
      if (hasHover() && isOwn(ref.current, event)) resting(event);
    },
    onMouseLeave: () => {
      calm();
      rest.current.held = false;
      if (hasHover()) setOpen(false);
    },
    // selecting with the mouse
    onMouseDown: (event: MouseEvent) => {
      if (!hasHover() || !isOwn(ref.current, event)) return;
      calm();
      rest.current.held = true;
      setOpen(false);
    },
  } : {
    onMouseEnter: () => { if (hasHover()) setOpen(true); },
    onMouseLeave: () => { if (hasHover()) setOpen(false); },
  };

  return h(
    props.as ?? "span",
    {
      ...props.attrs,
      ref,
      // a text is no inline box like the anchor of a button: its own class keeps it laid out as it is
      className: [content ? "tooltip--content" : "tooltip", props.className ?? ""]
        .filter((name) => name !== "").join(" "),
      "data-tooltip-open": open ? "true" : undefined,
      ...hover,
      // keyboard focus only: a mouse click or a tap is handled above and below. A tapped text box counts as
      // ":focus-visible" too, so there the tap decides, as for a button.
      onFocusIn: (event: FocusEvent) => {
        if (!isOwn(ref.current, event)) {
          if (content) setOpen(false);
          return;
        }
        // a text takes the keyboard's explanation only where it has the tab stop, or for a field inside it
        if (content && props.focusable !== true
          && !["INPUT", "SELECT", "TEXTAREA"].includes((event.target as { tagName?: string }).tagName ?? "")) return;
        if (event.target instanceof Element && event.target.matches(":focus-visible")
          && (hasHover() || event.target.tagName !== "TEXTAREA")) setOpen(true);
      },
      onFocusOut: () => setOpen(false),
      onPointerDown: (event: PointerEvent) => {
        // in a text box a held finger pastes and selects: that stays the browser's
        if ((event.target as { localName?: string }).localName === "textarea") return;
        if (!isOwn(ref.current, event)) return;
        rest.current.at = { x: event.clientX, y: event.clientY };
        press.down(event.clientX, event.clientY, event.pointerType);
      },
      onPointerMove: (event: PointerEvent) => press.move(event.clientX, event.clientY),
      onPointerUp: () => press.end(),
      // a browser that starts selecting takes the touch over: an explanation already up stays
      onPointerCancel: () => press.reset(),
      onKeyDownCapture: () => press.reset(),
      // the browser's own menu for a held link or button would cover the explanation; for a text it is wanted
      onContextMenu: (event: Event) => {
        if (press.active && !content) event.preventDefault();
      },
      // typing in an explained box: the explanation is out of the way
      onInputCapture: () => setOpen(false),
      onClickCapture: (event: MouseEvent) => {
        if (press.takeClick()) {
          event.preventDefault();
          event.stopPropagation();
        } else if (!isOwn(ref.current, event)) {
          return;
        } else if (content) {
          if (!hasHover()) setOpen(false);
        } else if (hasHover()) {
          if (control) setOpen(false);
        } else if (!control) {
          setOpen((value) => !value);
        } else if (verboseTooltips && !open) {
          event.preventDefault();
          event.stopPropagation();
          setOpen(true);
        } else {
          setOpen(false);
        }
      },
      tabIndex: content ? (props.focusable === true ? 0 : undefined) : control ? undefined : 0,
      "aria-describedby": control ? undefined : id,
    },
    [children, h("span", { id, className: "tooltip-bubble", role: "tooltip" }, text)],
  );
}
