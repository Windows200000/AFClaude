// The change between light and dark (D-543): light paint pours over the page from the top left to the bottom
// right, the page already in its light look inside it; to dark it drains back the way it came. The paint's edge is
// the buttons' liquid (ooze.ts), run along the page's diagonal. A View Transition gives the two pictures of the
// page: the new one is live under or over a still of the old one, and only the clip of one of them moves, so
// nothing is redrawn or computed while it runs. A press while it runs turns it round. The theme's own switch stays
// live above the paint, so that its knob answers at once. Without View Transitions the colours fade into each
// other (motion.ts); "minimal" crossfades; "off" changes at once.
import { motionLevel, recolor } from "./motion.ts";
import { empty, flowWay, full, liquid, paintMs, shapes, STEP_MS } from "./ooze.ts";
import { keepTheme, showTheme, type Theme } from "./theme.ts";

/** How long the liquid's whole way takes; what of it changes nothing on the page is cut off. */
export const TURN_MS = paintMs(1100);
const FADE_MS = 200;
/** How much larger than a button's the tongues of a page's paint are. */
const SCALE = 4;
/** A phone's picture of the page reaches under its own bars, which come and go. */
const UNDER_BARS = 96;
/** A page's coverage is judged at this many places along each side. */
const PROBES = 12;
const SWITCH = ".nav-item--theme button";

/** How many of the points spread over a page of this size lie inside an outline. */
export function covered(shape: string, w: number, h: number): number {
  const points = shape.slice("polygon(".length, -1).split(", ").map((point) => point.split(" ").map(parseFloat));
  const inside = (x: number, y: number): boolean => {
    let odd = false;
    for (let at = 0, before = points.length - 1; at < points.length; before = at, at += 1) {
      const [ax, ay] = points[at] as [number, number];
      const [bx, by] = points[before] as [number, number];
      if (ay > y !== by > y && x < ax + (y - ay) / (by - ay) * (bx - ax)) odd = !odd;
    }
    return odd;
  };
  let count = 0;
  for (let across = 0; across <= PROBES; across += 1) {
    for (let down = 0; down <= PROBES; down += 1) {
      if (inside(1 + (w - 2) * across / PROBES, 1 + (h - 2) * down / PROBES)) count += 1;
    }
  }
  return count;
}

/** The outlines of the light look as it pours over (`to` light) or drains off a page of this size. */
export function pageShapes(w: number, h: number, to: Theme, seed: number): string[] {
  const long = Math.hypot(w, h);
  // how wide a page is across its diagonal: from the top right corner to the bottom left one
  const wide = 2 * w * h / long;
  const of = liquid({ w: long / SCALE, h: wide / SCALE }, "left", seed);
  const [from, goal] = to === "light" ? [empty(of), full(of)] : [full(of), empty(of)];
  const way = shapes(of, flowWay(of, from, goal, TURN_MS, seed), (x, y) => {
    const along = x * SCALE;
    const across = y * SCALE - wide / 2;
    return [(along * w - across * h) / long, (along * h + across * w) / long];
  });
  // without the steps before anything is to be seen and after all of it has changed: the paint never stands still
  const all = (PROBES + 1) ** 2;
  const counts = way.map((shape) => covered(shape, w, h));
  const [none, whole] = to === "light" ? [0, all] : [all, 0];
  const last = counts.indexOf(whole);
  return way.slice(Math.max(0, counts.lastIndexOf(none)), last < 0 ? way.length : last + 1);
}

interface Turn {
  /** The look the page under the paint has, and the one it is to end with. */
  readonly shown: Theme;
  wanted: Theme;
  movement: Animation | null;
}

let turning: Turn | null = null;
let seed = 1;

/** A press while the pictures stand over the page reaches the page as a whole, not what was pressed: one on the
 * switch's place is passed on to it. */
function pressThrough(event: MouseEvent): void {
  if (event.target !== document.documentElement) return;
  const button = document.querySelector<HTMLElement>(SWITCH);
  const box = button?.getBoundingClientRect();
  if (box !== undefined && event.clientX >= box.left && event.clientX <= box.right && event.clientY >= box.top
    && event.clientY <= box.bottom) button!.click();
}

function move(turn: Turn, level: "vivid" | "minimal"): Animation {
  const root = document.documentElement;
  if (level === "minimal") {
    return root.animate([{ opacity: 0 }, { opacity: 1 }],
      { duration: FADE_MS, fill: "both", id: "theme", pseudoElement: "::view-transition-new(root)" });
  }
  seed += 1;
  const frames = pageShapes(window.innerWidth, window.innerHeight + UNDER_BARS, turn.shown, seed)
    .map((clipPath) => ({ clipPath }));
  // the light look is the one that is clipped: coming, it is the new picture; going, the old one, which lies on top
  return root.animate(frames, { duration: (frames.length - 1) * STEP_MS, fill: "both", id: "theme",
    pseudoElement: turn.shown === "light" ? "::view-transition-new(root)" : "::view-transition-old(root)" });
}

/** Keeps the choice at once and brings the page to it. */
export function turnTheme(next: Theme): void {
  keepTheme(next);
  if (typeof document === "undefined") return;
  if (turning !== null) {
    if (next === turning.wanted) return;
    turning.wanted = next;
    turning.movement?.reverse();
    return;
  }
  const level = motionLevel();
  if (level === "off" || typeof document.startViewTransition !== "function") {
    recolor();
    showTheme(next);
    return;
  }
  const root = document.documentElement;
  const turn: Turn = { shown: next, wanted: next, movement: null };
  turning = turn;
  root.setAttribute("data-turn", level === "vivid" ? next : "fade");
  document.addEventListener("click", pressThrough, true);
  const done = (): void => {
    showTheme(turn.wanted);
    root.removeAttribute("data-turn");
    document.removeEventListener("click", pressThrough, true);
    turning = null;
  };
  const transition = document.startViewTransition(() => showTheme(next));
  transition.ready.then(() => {
    // pressed back before anything was seen
    if (turn.wanted !== turn.shown) return transition.skipTransition();
    turn.movement = move(turn, level);
    // turned round, it ends where it began: the page under it follows before the pictures are taken away
    turn.movement.onfinish = () => showTheme(turn.wanted);
  }, () => {
    // the browser skipped it (a hidden or resized page): the look is changed all the same
  });
  transition.finished.then(done, done);
}
