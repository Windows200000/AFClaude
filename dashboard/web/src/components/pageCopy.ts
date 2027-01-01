// A second copy of the page in another look, laid over the live one in the page's own coordinates (themeTurn.ts,
// D-677). It is only to be seen: inert, read to nobody, without ids and names. It scrolls with the page, its
// bars are fixed like the real ones, and nothing about it is measured from the window, so nothing can move
// when a phone's browser bars come or go. While it lies there it follows the live page.
// What a script works out from the look (a canvas, a colour set on an element, words about it) a clone only
// has in the live page's look: such a part says how its double is in the copy's (useOwnLook).
import { useLayoutEffect } from "preact/hooks";
import type { Theme } from "../theme.ts";

export interface PageCopy {
  readonly sheet: HTMLElement;
  /** Takes over what changed on the live page since the last call; once a frame. */
  follow(): void;
  remove(): void;
}

const GONE = ["id", "name", "autofocus", "popover"];
/** About how many places of the window say where the copy has to lie. */
const MARKS = 15;

/** Makes the double of a part as it is in `look`; returns what undoes that once the double goes. */
export type OwnLook = (double: HTMLElement, look: Theme) => (() => void) | void;

export const ownLooks = new WeakMap<Element, OwnLook>();

export function useOwnLook(part: { readonly current: Element | null }, make: OwnLook): void {
  useLayoutEffect(() => {
    if (part.current !== null) ownLooks.set(part.current, make);
  });
}

/** What a clone does not carry by itself: what was typed, ticked, chosen and drawn. */
function copyState(from: Element, to: Element): void {
  const tag = from.localName;
  // through the style object: the page's policy refuses a style attribute written by script
  if (from.hasAttribute("style")) (to as HTMLElement).style.cssText = (from as HTMLElement).style.cssText;
  if (tag === "textarea" || tag === "select" || (tag === "input" && from.getAttribute("type") !== "file")) {
    (to as HTMLInputElement).value = (from as HTMLInputElement).value;
    if (tag === "input") (to as HTMLInputElement).checked = (from as HTMLInputElement).checked;
  }
  if (tag === "canvas" && (from as HTMLCanvasElement).width > 0 && (from as HTMLCanvasElement).height > 0) {
    (to as HTMLCanvasElement).getContext("2d")?.drawImage(from as HTMLCanvasElement, 0, 0);
  }
  if (tag === "img") (to as HTMLImageElement).decoding = "sync";
}

/** What lies in the browser's top layer (an open popover or modal dialog) stays within the copy, so that the
 * copy's outline cuts it too: it is put where it is seen. */
function pin(from: Element, to: HTMLElement): void {
  const box = from.getBoundingClientRect();
  Object.assign(to.style, { position: "fixed", inset: "auto", left: `${box.left}px`, top: `${box.top}px`,
    width: `${box.width}px`, height: `${box.height}px`, maxWidth: "none", maxHeight: "none", margin: "0",
    transform: "none", translate: "none", zIndex: "101" });
}

const isOpen = (element: Element, state: ":popover-open" | ":modal"): boolean => {
  try {
    return element.matches(state);
  } catch {
    return false; // a browser that does not know the state has nothing in it
  }
};

export function layCopy(theme: Theme, scrolled: () => void): PageCopy {
  const sheet = document.createElement("div");
  sheet.className = "turn-page";
  sheet.setAttribute("data-theme", theme);
  sheet.setAttribute("aria-hidden", "true");
  sheet.inert = true;
  /** Each element of the live page and its double. */
  let doubles = new Map<Element, Element>();
  let mirrored = new WeakMap<Animation, Animation>();
  /** The copy's movements that stand for a live one. */
  let standing = new WeakSet<Animation>();
  let stale = false;
  /** The parts that made their own double, and what undoes that. */
  let own: Element[] = [];
  let undo: (() => void)[] = [];
  /** The copy's parts that lie in the page's flow (not fixed to the window): what placing may move. */
  let flowing: HTMLElement[] = [];
  /** Live elements seen on the page, each with its double: where the ones are, the others have to be. */
  let marks: (readonly [Element, Element])[] = [];
  const unmake = (): void => {
    for (const each of undo) each();
    undo = [];
    own = [];
  };

  const build = (): void => {
    unmake();
    doubles = new Map();
    mirrored = new WeakMap();
    standing = new WeakSet();
    flowing = [];
    marks = [];
    const parts: Element[] = [];
    for (const real of document.body.children) {
      if (real === sheet || real.localName === "script") continue;
      const clone = real.cloneNode(true) as Element;
      const to = [clone, ...clone.querySelectorAll("*")];
      [real, ...real.querySelectorAll("*")].forEach((from, at) => {
        const double = to[at] as HTMLElement | undefined;
        if (double === undefined) return;
        doubles.set(from, double);
        for (const name of GONE) double.removeAttribute(name);
        copyState(from, double);
        if (from.hasAttribute("popover")) {
          if (isOpen(from, ":popover-open")) pin(from, double);
          else double.style.display = "none";
        } else if (from.localName === "dialog" && isOpen(from, ":modal")) {
          pin(from, double);
          parts.push(backdrop(from)); // ahead of the clone the dialog is in: under it, over the rest
        }
      });
      const { position } = getComputedStyle(real);
      if (position === "static") flowing.push(clone as HTMLElement);
      // a fixed part styled by its id (a host may add one to the page) would lie in the copy's flow without it
      else if (position === "fixed" && real.getAttribute("id") !== null) pin(real, clone as HTMLElement);
      parts.push(clone);
    }
    sheet.replaceChildren(...parts);
    for (const [from, to] of doubles) {
      const make = ownLooks.get(from);
      if (make === undefined) continue;
      own.push(from);
      const cleanup = make(to as HTMLElement, theme);
      if (cleanup) undo.push(cleanup);
      for (const made of to.querySelectorAll("*")) for (const name of GONE) made.removeAttribute(name);
    }
    for (const [from, to] of doubles) {
      if (from.scrollTop !== 0) to.scrollTop = from.scrollTop;
      if (from.scrollLeft !== 0) to.scrollLeft = from.scrollLeft;
    }
  };

  const backdrop = (dialog: Element): Element => {
    const shade = document.createElement("div");
    shade.className = "turn-backdrop";
    shade.style.backgroundColor = getComputedStyle(dialog, "::backdrop").backgroundColor;
    return shade;
  };

  /** The double's movements stand still and are set to where the live ones are. */
  const move = (): void => {
    for (const real of document.getAnimations?.() ?? []) {
      const effect = real.effect as KeyframeEffect | null;
      const double = effect?.target == null ? undefined : doubles.get(effect.target);
      if (effect == null || double === undefined) continue;
      let copy = mirrored.get(real);
      if (copy === undefined) {
        const named = (real as CSSAnimation).animationName;
        copy = (named === undefined ? undefined : double.getAnimations()
          .find((own) => (own as CSSAnimation).animationName === named))
          ?? double.animate(effect.getKeyframes(),
            { ...effect.getTiming(), pseudoElement: effect.pseudoElement } as KeyframeAnimationOptions);
        copy.pause();
        mirrored.set(real, copy);
        standing.add(copy);
      }
      copy.currentTime = real.currentTime;
    }
    // what has come to rest on the live page would play again on its new double (bars filling, lists dropping in)
    for (const own of sheet.getAnimations({ subtree: true })) {
      // not the paint's own run over the copy (themeTurn.ts)
      if (own.id === "theme" || standing.has(own)) continue;
      try {
        own.finish();
      } catch {
        own.cancel(); // one without an end has no last state
      }
    }
  };

  /** Neither it nor anything around it is taken out of the page's flow or held at the window's edge. */
  const inFlow = (element: Element): boolean => {
    for (let at: Element | null = element; at !== null && at !== document.body; at = at.parentElement) {
      const position = getComputedStyle(at).position;
      if (position === "fixed" || position === "sticky" || position === "absolute") return false;
    }
    return true;
  };

  /** Bare elements of the live page that are in the window, spread over what is seen, with their doubles. */
  const seen = (): (readonly [Element, Element])[] => {
    const there: (readonly [Element, Element])[] = [];
    for (const [from, to] of doubles) {
      if (from.children.length !== 0) continue;
      const box = from.getBoundingClientRect();
      // not a double that a part's own look has since replaced (it is nowhere)
      if (box.height > 0 && box.top >= 0 && box.top < window.innerHeight && to.getBoundingClientRect().height > 0
        && inFlow(from)) there.push([from, to]);
    }
    const step = Math.max(1, Math.floor(there.length / MARKS));
    return there.filter((_, at) => at % step === 0);
  };

  /** What a phone's browser may lay out otherwise in the copy than on the page (on the owner's, everything stood
   * 28 px lower, D-677) is measured, not guessed: the copy's flow is moved until what is seen lies on itself.
   * The middle one of the marks' distances counts: a part that stands otherwise by itself moves nothing. Its
   * bars are fixed or stick to the window and stay where they are. */
  const place = (): void => {
    if (marks.some((pair) => pair.some((each) => each.getBoundingClientRect().height === 0))) marks = [];
    if (marks.length === 0) marks = seen();
    const first = flowing[0];
    const offs = marks.map(([from, to]) => to.getBoundingClientRect().top - from.getBoundingClientRect().top)
      .sort((a, b) => a - b);
    const off = offs[Math.floor(offs.length / 2)] ?? 0;
    if (first === undefined || Math.abs(off) <= 0.5) return;
    // read back, not remembered: a part whose style is taken over anew has lost its place
    const top = `${(parseFloat(first.style.top) || 0) - off}px`;
    for (const part of flowing) Object.assign(part.style, { position: "relative", top });
  };

  const changed = (records: MutationRecord[]): void => {
    for (const record of records) {
      const target = record.target as Element;
      if (sheet.contains(target)) continue;
      // the copy's own coming is no change of the page
      if (target === document.body && [...record.addedNodes].every((node) => node === sheet)) continue;
      const double = doubles.get(target);
      const name = record.attributeName;
      // a part that made its own double is made anew: the live one's colours are of the live look
      if (record.type !== "attributes" || double === undefined || target.hasAttribute("popover")
        || target.localName === "dialog" || own.some((part) => part.contains(target))) stale = true;
      else if (name !== null && !GONE.includes(name)) {
        const value = target.getAttribute(name);
        if (value === null) double.removeAttribute(name);
        else if (name === "style") (double as HTMLElement).style.cssText = (target as HTMLElement).style.cssText;
        else double.setAttribute(name, value);
      }
    }
  };

  const onScroll = (event: Event): void => {
    const from = event.target as Element | Document;
    if (from === document) return scrolled();
    const to = doubles.get(from as Element);
    if (to !== undefined) {
      to.scrollTop = (from as Element).scrollTop;
      to.scrollLeft = (from as Element).scrollLeft;
    }
  };
  const onInput = (event: Event): void => {
    const from = event.target as Element;
    const to = doubles.get(from);
    if (to !== undefined) copyState(from, to);
  };

  build();
  document.body.append(sheet);
  // in the top layer, so it lies over an open dialog as well
  const top = typeof sheet.showPopover === "function";
  if (top) {
    sheet.popover = "manual";
    sheet.showPopover();
  }
  const watch = typeof MutationObserver === "undefined" ? null : new MutationObserver(changed);
  watch?.observe(document.body, { attributes: true, childList: true, characterData: true, subtree: true });
  document.addEventListener?.("scroll", onScroll, { capture: true, passive: true });
  document.addEventListener?.("input", onInput, true);
  move();
  place();

  return {
    sheet,
    follow() {
      changed(watch?.takeRecords() ?? []);
      if (stale) {
        stale = false;
        // shown anew: above whatever has come into the top layer since
        if (top) sheet.hidePopover();
        build();
        if (top) sheet.showPopover();
      }
      move();
      place();
    },
    remove() {
      watch?.disconnect();
      document.removeEventListener?.("scroll", onScroll, { capture: true });
      document.removeEventListener?.("input", onInput, true);
      unmake();
      sheet.remove();
    },
  };
}
