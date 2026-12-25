// The paperclip's menu flows like the tooltips (D-459): a drop leaves the paperclip and opens into the menu
// in the project's colour, the entries follow in a quick wave, and on closing all of it drains back into the
// paperclip. The words are uncovered and moved, never stretched. The menu can be pressed from the first
// frame on; all of it is there after about 150 ms.
import { motionLevel, MS, tipFlowOut } from "../motion.ts";
import { cornerFor, empty, flowWay, full, liquid, shapes, type Corner } from "../ooze.ts";

const EASE = "cubic-bezier(0.2, 0.8, 0.25, 1)";
/** Between one entry of the wave and the next. */
const STEP = 14;
const ENTRY = 120;
export const DRAIN_MS = 170;
/** The menu's way out of the paperclip: quicker than a hint, it is there to be pressed. */
const OOZE = 340;

interface Box {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

/** The menu's corner next to the paperclip: all of it drains into that one. */
export function cornerAt(menu: Box, clip: Box): Corner {
  return cornerFor({ w: menu.width, h: menu.height },
    { x: clip.left + clip.width / 2 - menu.left, y: clip.top + clip.height / 2 - menu.top });
}

const colorOf = (element: Element): string => {
  const style = getComputedStyle(element);
  return style.getPropertyValue("--p").trim() || style.getPropertyValue("--accent").trim();
};

export function flowOpen(menu: HTMLElement, clip: HTMLElement): void {
  const level = motionLevel();
  if (level === "off" || typeof menu.animate !== "function") return;
  const box = menu.getBoundingClientRect();
  const from = clip.getBoundingClientRect();
  const above = box.top < from.top;
  if (level === "minimal") {
    menu.animate([{ opacity: 0, translate: `0 ${above ? 8 : -8}px` }, { opacity: 1, translate: "0 0" }],
      { duration: ENTRY, easing: EASE });
    return;
  }
  menu.style.setProperty("--tip", colorOf(menu));
  tipFlowOut(menu, from, null, OOZE);
  clip.animate([{ scale: 1 }, { scale: 1.35, offset: 0.4 }, { scale: 0.92, offset: 0.75 }, { scale: 1 }],
    { duration: MS.soft, easing: EASE });
  const entries = [...menu.querySelectorAll<HTMLElement>("button")];
  // the wave starts beside the paperclip
  if (above) entries.reverse();
  entries.forEach((entry, at) => entry.animate(
    [{ opacity: 0.2, translate: `0 ${above ? 14 : -14}px` }, { opacity: 1, translate: `0 ${above ? -2 : 2}px`,
      offset: 0.75 }, { opacity: 1, translate: "0 0" }],
    { duration: ENTRY, delay: at * STEP, easing: EASE, fill: "backwards" }));
}

/** The menu that just closed, drained into the paperclip: a copy of it, which takes no press and is read to
 * nobody. Returns what takes it away early. */
export function flowShut(menu: HTMLElement, home: HTMLElement, clip: HTMLElement): () => void {
  const level = motionLevel();
  if (level === "off" || typeof menu.cloneNode !== "function" || typeof menu.animate !== "function") return () => {};
  const ghost = menu.cloneNode(true) as HTMLElement;
  ghost.removeAttribute("id");
  ghost.classList.add("attach-menu--drain");
  ghost.setAttribute("aria-hidden", "true");
  ghost.inert = true;
  home.append(ghost);
  ghost.showPopover?.();
  const gone = (): void => {
    clearTimeout(timer);
    ghost.remove();
  };
  const timer = setTimeout(gone, DRAIN_MS);
  if (level === "minimal") {
    ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: DRAIN_MS, fill: "forwards" });
    return gone;
  }
  const box = ghost.getBoundingClientRect();
  const corner = cornerAt(box, clip.getBoundingClientRect());
  const drain = liquid({ w: box.width, h: box.height }, corner, Math.floor(performance.now()));
  // back the way it came, into the paperclip's corner
  const outlines = shapes(drain, flowWay(drain, full(drain), empty(drain), DRAIN_MS, 1));
  ghost.animate(outlines.map((clipPath, at) => ({ clipPath,
    ...(at < outlines.length * 0.6 ? {} : { backgroundColor: colorOf(ghost) }) })),
  { duration: DRAIN_MS, easing: "ease-in", fill: "forwards" });
  return gone;
}
