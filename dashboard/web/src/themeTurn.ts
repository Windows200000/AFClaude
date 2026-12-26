// The change between light and dark (D-543): light paint pours over the page from the top left to the bottom
// right and the page comes up in its light look in it; to dark the same runs backwards. Nothing of the page is
// pictured, moved or laid out anew (D-576, D-664): the paint is one flat sheet in the light background's colour
// lying over the live page, and only its outline and its opacity change. A pour ends with the whole window
// covered; under that the page takes its new look, and the sheet fades from it. A View Transition is not used:
// on a phone whose browser has bars of its own it drew the page's picture squashed. The edge is the buttons'
// liquid (ooze.ts), run along the page's diagonal. A press while it runs turns it round. Under "minimal" the
// colours fade into each other (motion.ts); "off" changes at once.
import { motionLevel, recolor } from "./motion.ts";
import { empty, flowWay, full, liquid, paintMs, shapes, STEP_MS } from "./ooze.ts";
import { keepTheme, showTheme, THEME_COLORS, type Theme } from "./theme.ts";

/** How long the liquid's whole way takes; what of it changes nothing on the page is cut off. */
export const TURN_MS = paintMs(1100);
/** How long the sheet lies over the whole window, and how long it then takes to fade. */
export const HOLD_MS = 80;
export const FADE_MS = 200;
/** How much larger than a button's the tongues of a page's paint are. */
const SCALE = 4;
/** A page's coverage is judged at this many places along each side. */
const PROBES = 12;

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
  return way.slice(Math.max(0, counts.lastIndexOf(0)), last < 0 ? way.length : last + 1);
}

/** The sheet's whole timeline towards light: it pours, lies over everything, and fades. To dark it is played
 * backwards. `switchAt` is where on it the page under the sheet changes its look. */
export function sheetFrames(outlines: readonly string[]): { frames: Keyframe[]; duration: number; switchAt: number } {
  const pour = (outlines.length - 1) * STEP_MS;
  const duration = pour + HOLD_MS + FADE_MS;
  const whole = outlines[outlines.length - 1]!;
  const frames: Keyframe[] = outlines.map((clipPath, at) => ({ clipPath, opacity: 1, offset: at * STEP_MS / duration }));
  frames.push({ clipPath: whole, opacity: 1, offset: (pour + HOLD_MS) / duration },
    { clipPath: whole, opacity: 0, offset: 1 });
  return { frames, duration, switchAt: pour + HOLD_MS / 2 };
}

interface Turn {
  wanted: Theme;
  /** The look the turn was started towards. */
  readonly first: Theme;
  readonly movement: Animation;
}

let turning: Turn | null = null;
let seed = 1;

/** The paint: a flat sheet over the whole window that takes no press. In the top layer, so it lies over an open
 * dialog as well. Its size is what the styles give it: nothing is asked of the window or its bars. */
function laySheet(): HTMLElement {
  const sheet = document.createElement("div");
  sheet.className = "turn-paint";
  sheet.setAttribute("aria-hidden", "true");
  sheet.style.backgroundColor = THEME_COLORS.light;
  document.body.append(sheet);
  if (typeof sheet.showPopover === "function") {
    sheet.popover = "manual";
    sheet.showPopover();
  }
  return sheet;
}

function pour(next: Theme): void {
  const root = document.documentElement;
  const sheet = laySheet();
  seed += 1;
  const { frames, duration, switchAt } = sheetFrames(pageShapes(sheet.clientWidth, sheet.clientHeight, seed));
  const movement = sheet.animate(frames,
    { duration, fill: "both", id: "theme", direction: next === "light" ? "normal" : "reverse" });
  const turn: Turn = { wanted: next, first: next, movement };
  turning = turn;
  root.setAttribute("data-turn", "");
  let shown: Theme = next === "light" ? "dark" : "light";
  const show = (theme: Theme): void => {
    if (theme !== shown) showTheme(shown = theme);
  };
  const follow = (): void => {
    if (turning !== turn) return;
    const at = Number(movement.currentTime ?? 0);
    show((turn.first === "light" ? at : duration - at) >= switchAt ? "light" : "dark");
    requestAnimationFrame(follow);
  };
  requestAnimationFrame(follow);
  // at either end: turned round, it ends where it began
  movement.onfinish = () => {
    show(turn.wanted);
    root.removeAttribute("data-turn");
    sheet.remove();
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
    turning.movement.reverse();
    return;
  }
  if (motionLevel() === "vivid") {
    pour(next);
  } else {
    recolor();
    showTheme(next);
  }
}
