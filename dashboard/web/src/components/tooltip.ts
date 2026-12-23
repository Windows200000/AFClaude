// Custom tooltip + the "?" verbose toggle (D-230, D-249, docs/phase6a_plan.md §3.8). Built with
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

export interface TooltipProps {
  readonly short: string;
  readonly verbose?: string;
  readonly children: ComponentChildren;
  /** The child is a button or link: the wrapper takes no tab stop, and on a touch screen a tap
   * presses it at once (with the "?" switch on, the first tap explains and the second presses). */
  readonly control?: boolean;
  readonly className?: string;
}

const EDGE = 8;

/** Keeps an open bubble inside the viewport: below its anchor when there is no room above, and
 * pushed sideways at the edges. Set through the CSSOM (`style.setProperty`), which the CSP's
 * style-src 'self' allows; a `style` attribute in the markup it would not. */
function place(anchor: HTMLElement): void {
  const bubble = anchor.querySelector<HTMLElement>(":scope > .tooltip-bubble");
  if (bubble === null) return;
  anchor.removeAttribute("data-tip-side");
  bubble.style.setProperty("--tip-shift", "0px");
  let rect = bubble.getBoundingClientRect();
  const bar = document.querySelector(".topbar");
  const ceiling = bar === null || bar.contains(anchor) ? 0 : bar.getBoundingClientRect().bottom;
  if (rect.top < ceiling + EDGE) {
    anchor.setAttribute("data-tip-side", "below");
    rect = bubble.getBoundingClientRect();
  }
  const width = document.documentElement.clientWidth;
  let shift = 0;
  if (rect.left < EDGE) shift = EDGE - rect.left;
  else if (rect.right > width - EDGE) shift = width - EDGE - rect.right;
  bubble.style.setProperty("--tip-shift", `${Math.round(shift)}px`);
}

/**
 * Instant, custom hover/focus/tap tooltip (D-230): no show delay; the short fade/scale on the
 * way in is CSS only (`prefers-reduced-motion` drops it there, not here, styles.css). The "?"
 * toggle (D-249) swaps in the longer text where one is given. A closed bubble is `display: none`,
 * so it never widens the page.
 */
export function Tooltip(props: TooltipProps) {
  const [open, setOpen] = useState(false);
  const verbose = useVerboseTooltips();
  const text = verbose && props.verbose !== undefined ? props.verbose : props.short;
  const ref = useRef<HTMLSpanElement | null>(null);
  const control = props.control === true;
  const id = useId();
  // a screen reader reads the text along with whatever takes the focus: the button, or the wrapper
  const children = control && isValidElement(props.children)
    ? cloneElement(props.children, { "aria-describedby": id })
    : props.children;

  useLayoutEffect(() => {
    if (open && ref.current !== null) place(ref.current);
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
    if (!open || hasHover()) {
      return undefined;
    }
    const onOutside = (event: Event): void => {
      if (ref.current !== null && event.target instanceof Node && !ref.current.contains(event.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("pointerdown", onOutside);
    return () => document.removeEventListener("pointerdown", onOutside);
  }, [open]);

  return h(
    "span",
    {
      ref,
      className: props.className === undefined ? "tooltip" : `tooltip ${props.className}`,
      "data-tooltip-open": open ? "true" : undefined,
      onMouseEnter: () => { if (hasHover()) setOpen(true); },
      onMouseLeave: () => { if (hasHover()) setOpen(false); },
      // keyboard focus only: a mouse click or a tap is handled above and below
      onFocusIn: (event: FocusEvent) => {
        if (event.target instanceof Element && event.target.matches(":focus-visible")) setOpen(true);
      },
      onFocusOut: () => setOpen(false),
      onClickCapture: (event: MouseEvent) => {
        if (hasHover()) {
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
      tabIndex: control ? undefined : 0,
      "aria-describedby": control ? undefined : id,
    },
    [children, h("span", { id, className: "tooltip-bubble", role: "tooltip" }, text)],
  );
}
