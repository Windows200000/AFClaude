// A part that a press puts away (a dismissed notice, an answered question; D-551): the paint starts at the side
// by the pressed button, in that button's ink, covers the part and drains out at the far side, while what is
// below moves up with the draining. One movement. Nothing is asked of the views but `data-part` on the part: the
// action runs at once, and only a part that really goes is shown leaving; one that stays (or comes back after a
// failure) just stays. The room is closed once, at the start; what is below is then moved by `translate`.
import { motionLevel } from "./motion.ts";
import { coverWay, liquid, shapes, type Side } from "./ooze.ts";

/** Cover and drain together. */
export const LEAVE_MS = 700;
const FADE_MS = 180;
/** The share of the time until all is covered and the draining starts. */
const COVERED = 0.45;
/** A press counts for this long: the answer that takes the part away may take its time. */
const WAIT_MS = 8000;

interface Pressed {
  readonly part: HTMLElement;
  readonly ink: string;
  readonly side: Side;
  /** Where the part and all that follows it stood. */
  box: DOMRect;
  below: readonly (readonly [HTMLElement, number])[];
  readonly until: number;
}

const pressed = new Set<Pressed>();
const moving = new WeakMap<HTMLElement, Animation>();
let watch: MutationObserver | null = null;

/** The elements after `part`, at every level up to the page's body: what moves up when it goes. */
function following(part: HTMLElement): HTMLElement[] {
  const found: HTMLElement[] = [];
  for (let at: HTMLElement | null = part; at !== null && at !== document.body; at = at.parentElement) {
    for (let next = at.nextElementSibling; next !== null; next = next.nextElementSibling) {
      // what is held to the window does not move with the page
      if (next instanceof HTMLElement && getComputedStyle(next).position !== "fixed") found.push(next);
    }
  }
  return found;
}

const places = (part: HTMLElement): readonly (readonly [HTMLElement, number])[] =>
  following(part).map((element) => [element, element.getBoundingClientRect().top] as const);

/** The side of `box` that the button is nearest to: the paint comes in there and leaves opposite. */
export function sideOfButton(box: { left: number; top: number; width: number; height: number },
  button: { left: number; top: number; width: number; height: number }): Side {
  const across = (button.left + button.width / 2 - box.left) / box.width;
  const down = (button.top + button.height / 2 - box.top) / box.height;
  const near: [Side, number][] = [["left", across], ["right", 1 - across], ["top", down], ["bottom", 1 - down]];
  return near.sort((one, two) => one[1] - two[1])[0]![0];
}

const own = (button: Element): string => {
  const style = getComputedStyle(button);
  const ground = style.backgroundColor;
  return ground === "transparent" || /[,/] ?0\)$/.test(ground) ? style.color : ground;
};

function remember(event: Event): void {
  const button = event.target instanceof Element ? event.target.closest("button") : null;
  const part = button?.closest<HTMLElement>("[data-part]") ?? null;
  if (button === null || part === null || motionLevel() === "off" || button.matches("[aria-expanded], [aria-pressed]")) {
    return;
  }
  for (const one of pressed) if (one.part === part) pressed.delete(one);
  const box = part.getBoundingClientRect();
  pressed.add({ part, box, below: places(part), ink: own(button),
    side: sideOfButton(box, button.getBoundingClientRect()), until: performance.now() + WAIT_MS });
  watch?.observe(document.body, { childList: true, subtree: true });
}

/** `held`, the part that went, shown leaving where it stood. */
function leave(one: Pressed, home: Element): void {
  const calm = motionLevel() === "minimal";
  const ms = calm ? FADE_MS : LEAVE_MS;
  const { part, box } = one;
  // the very element, put back out of the way: it keeps its look; nothing can be pressed or read on it
  part.inert = true;
  part.setAttribute("aria-hidden", "true");
  part.removeAttribute("data-part");
  for (const element of part.querySelectorAll("[id]")) element.removeAttribute("id");
  Object.assign(part.style, { position: "fixed", left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`,
    height: `${box.height}px`, margin: "0", boxSizing: "border-box", pointerEvents: "none", zIndex: "5" });
  (home.isConnected ? home : document.body).append(part);
  if (calm) {
    part.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ms, fill: "forwards" }).onfinish = () => part.remove();
  } else {
    const paint = document.createElement("div");
    paint.className = "leave-paint";
    paint.style.background = one.ink;
    const of = liquid({ w: box.width, h: box.height }, one.side, Math.floor(performance.now()));
    const clips = shapes(of, coverWay(of, ms, Math.floor(box.height), COVERED));
    // what was in it is gone once it is covered
    for (const child of part.children) {
      child.animate([{ opacity: 1 }, { opacity: 1, offset: COVERED }, { opacity: 0, offset: COVERED + 0.01 },
        { opacity: 0 }], { duration: ms, fill: "forwards" });
    }
    const bare = { background: "transparent", borderColor: "transparent", boxShadow: "none" };
    part.animate([{}, { offset: COVERED }, { ...bare, offset: COVERED + 0.01 }, bare], { duration: ms,
      fill: "forwards" });
    part.append(paint);
    paint.animate(clips.map((clipPath) => ({ clipPath })), { duration: ms, fill: "forwards" }).onfinish =
      () => part.remove();
  }
  // what is below stands where it stood until the draining, then comes up with it
  for (const [element, was] of one.below) {
    if (!element.isConnected) continue;
    moving.get(element)?.cancel();
    const by = was - element.getBoundingClientRect().top;
    if (Math.abs(by) < 1) continue;
    moving.set(element, element.animate([{ translate: `0 ${by}px`, easing: "linear" },
      { translate: `0 ${by}px`, offset: calm ? 0 : COVERED, easing: "cubic-bezier(0.3, 0.2, 0.3, 1)" },
      { translate: "0 0" }], { duration: ms }));
  }
}

function gone(records: readonly MutationRecord[]): void {
  const now = performance.now();
  for (const one of pressed) {
    if (one.part.isConnected) {
      if (now > one.until) pressed.delete(one);
      continue;
    }
    pressed.delete(one);
    // taken away with the whole page: another page is its first drawing
    const home = records.find((record) => [...record.removedNodes].some((node) => node === one.part
      || node.contains(one.part)))?.target;
    if (now > one.until || !(home instanceof Element) || !home.isConnected) continue;
    const held = document.activeElement === document.body || one.part.contains(document.activeElement);
    leave(one, home);
    // the next one in line, else the heading: where the eye goes
    const next = one.below.map(([element]) => element).find((element) => element.isConnected)
      ?.querySelector<HTMLElement>("button, a[href], textarea, input");
    if (held) next?.focus({ preventScroll: true });
  }
  if (pressed.size === 0) watch?.disconnect();
}

/** Called by installFlow. */
export function installLeave(): void {
  if (typeof MutationObserver !== "function" || typeof document.addEventListener !== "function") return;
  watch = new MutationObserver(gone);
  document.addEventListener("click", remember, true);
}
