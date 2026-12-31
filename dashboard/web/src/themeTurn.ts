// The change between light and dark (D-543): light paint pours over the page from the top left to the bottom
// right, and inside it the page is seen in its light look, outside it still in the dark one (D-677); to dark the
// same runs backwards. The light look is a second copy of the page (components/pageCopy.ts) lying over the live
// one; only its outline moves, and nothing of the page is pictured, moved or laid out anew (D-576, D-664). A View
// Transition is not used: on a phone whose browser has bars of its own it drew the page's picture squashed. The
// edge is the buttons' liquid (ooze.ts), run along the page's diagonal. A press while it runs turns it round.
// Under "minimal" the colours fade into each other (motion.ts); "off" changes at once.
import { layCopy } from "./components/pageCopy.ts";
import { motionLevel, recolor } from "./motion.ts";
import { empty, flowWay, full, liquid, paintMs, shapes, STEP_MS } from "./ooze.ts";
import { keepTheme, showTheme, type Theme } from "./theme.ts";

/** How long the liquid's whole way takes; what of it changes nothing on the page is cut off. */
export const TURN_MS = paintMs(1100);
/** How much larger than a button's the tongues of a page's paint are. */
const SCALE = 4;
/** A page's coverage is judged at this many places along each side. */
const PROBES = 12;

/** How many of the points spread over a page of this size lie inside an outline. A row at a time (where the
 * outline crosses it), as the press waits for this. */
export function covered(shape: string, w: number, h: number): number {
  const points = shape.slice("polygon(".length, -1).split(", ").map((point) => point.split(" ").map(parseFloat));
  let count = 0;
  for (let down = 0; down <= PROBES; down += 1) {
    const y = 1 + (h - 2) * down / PROBES;
    const crossings: number[] = [];
    let [bx, by] = points[points.length - 1] as [number, number];
    for (const point of points) {
      const ax = point[0] as number;
      const ay = point[1] as number;
      if (ay > y !== by > y) crossings.push(ax + (y - ay) / (by - ay) * (bx - ax));
      bx = ax;
      by = ay;
    }
    for (let across = 0; across <= PROBES; across += 1) {
      const x = 1 + (w - 2) * across / PROBES;
      let odd = false;
      for (const crossing of crossings) if (x < crossing) odd = !odd;
      if (odd) count += 1;
    }
  }
  return count;
}

/** The outlines of the light paint as it pours over a page of this size. */
export function pageShapes(w: number, h: number, seed: number): string[] {
  const long = Math.hypot(w, h);
  // how wide a page is across its diagonal: from the top right corner to the bottom left one
  const wide = 2 * w * h / long;
  const of = liquid({ w: long / SCALE, h: wide / SCALE }, "left", seed);
  const way = shapes(of, flowWay(of, empty(of), full(of), TURN_MS, seed), (x, y) => {
    const along = x * SCALE;
    const across = y * SCALE - wide / 2;
    return [(along * w - across * h) / long, (along * h + across * w) / long];
  });
  // without the steps before anything is to be seen and after all of it has changed: the paint never stands still
  const counts = way.map((shape) => covered(shape, w, h));
  const last = counts.indexOf((PROBES + 1) ** 2);
  // the last one of all closes what may be left between the places judged
  return [...way.slice(Math.max(0, counts.lastIndexOf(0)), last < 0 ? way.length : last + 1), way[way.length - 1]!];
}

/** The outlines as the copy's clip, seen from the page's origin: the window is scrolled by (x, y). */
export function clipFrames(outlines: readonly string[], x: number, y: number): Keyframe[] {
  return outlines.map((outline) => {
    const points = outline.slice("polygon(".length, -1).split(", ").map((point) => point.split(" ").map(parseFloat));
    return { clipPath: `polygon(${points.map(([px, py]) =>
      `${(px! + x).toFixed(1)}px ${(py! + y).toFixed(1)}px`).join(", ")})` };
  });
}

interface Turn {
  wanted: Theme;
  /** Not there until the paint has begun. */
  movement: Animation | null;
}

let turning: Turn | null = null;
let seed = 1;

/** The press is answered first (the button shows the new choice); copying the page takes longer than a press may
 * wait, so the paint begins once that frame is on the screen. */
function pour(next: Theme): void {
  const turn: Turn = { wanted: next, movement: null };
  turning = turn;
  requestAnimationFrame(() => requestAnimationFrame(() => begin(turn)));
}

function begin(turn: Turn): void {
  const root = document.documentElement;
  const next = turn.wanted;
  // pressed back before the paint began: nothing to change
  if (next === (root.getAttribute("data-theme") ?? "dark")) {
    turning = null;
    return;
  }
  let outlines: string[] = [];
  let movement: Animation | null = null;
  const frames = (): Keyframe[] => clipFrames(outlines, window.scrollX, window.scrollY);
  const page = layCopy("light", () => (movement?.effect as KeyframeEffect | undefined)?.setKeyframes(frames()));
  // as tall as the window is with the browser's bars away (the copy's ground, styles.css)
  const tall = parseFloat(getComputedStyle(page.sheet, "::before").height) || window.innerHeight;
  seed += 1;
  outlines = pageShapes(root.clientWidth, tall, seed);
  const paint = page.sheet.animate(frames(), { duration: (outlines.length - 1) * STEP_MS, fill: "both", id: "theme",
    direction: next === "light" ? "normal" : "reverse" });
  movement = turn.movement = paint;
  root.setAttribute("data-turn", "");
  // to dark the live page changes at once, under the light copy that still covers all of it
  if (next === "dark") showTheme("dark");
  const follow = (): void => {
    if (turning !== turn) return;
    page.follow();
    requestAnimationFrame(follow);
  };
  requestAnimationFrame(follow);
  // at either end: turned round, it ends where it began
  paint.onfinish = () => {
    showTheme(turn.wanted);
    // the new colours are taken without easing into them
    void document.body.offsetWidth;
    root.removeAttribute("data-turn");
    page.remove();
    turning = null;
  };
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
  if (motionLevel() === "vivid") {
    pour(next);
  } else {
    recolor();
    showTheme(next);
  }
}
