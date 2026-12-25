// The tooltip as one drop of paint (D-459): how erratic the pointer is (the wobble that in the end bursts
// it), how the drop follows with mass, and where drop and magnifier stand around a finger. Numbers only;
// lens.ts draws them.

/** A movement is judged in pieces at least this long: a resting finger's jitter is shorter. */
const PIECE = 4;
/** A turn back counts once the pointer has come this far back: reading, or an unsteady hand, stays under it. */
export const SWING = 18;
/** A way that bows out further than this share of its length is a curve, not a way there to turn back from. */
const BOW = 0.35;
/** A way this short in time counts in full, one this long not at all: the tempo makes a shake, not the width. */
const QUICK = 400;
const SLOW = 600;
/** And it must be covered at least this fast, in pixels a millisecond: none of it below the first. */
const CREEP = 0.06;
const BRISK = 0.1;
/** The wobble holds this long after a turn, then fades to a third in FADE_MS: gone soon after calm. */
export const HOLD_MS = 400;
export const FADE_MS = 100;
/** At this much wobble the drop bursts: two quick turns back are enough. The one number to tune it with. */
export const BURST = 1.45;

const ramp = (value: number, none: number, full: number): number =>
  Math.max(0, Math.min(1, (value - none) / (full - none)));

interface Sample {
  readonly x: number;
  readonly y: number;
  readonly time: number;
}

/** How hard the pointer is turned back and forth. It follows each way from where it set out to its furthest
 * point; coming back from there is a turn, worth more the quicker the way was. */
export class Wobble {
  /** The way since the last turn: its first point is where it set out. */
  private way: Sample[] = [];
  private furthest = 0;
  private level = 0;
  private time = 0;
  /** The line along which it has been shaken. */
  axis: readonly [number, number] = [1, 0];

  reset(): void {
    this.way = [];
    this.furthest = 0;
    this.level = 0;
  }

  energy(time: number): number {
    return this.level * Math.exp(-Math.max(0, time - this.time - HOLD_MS) / FADE_MS);
  }

  /** How far the way bows out from the straight line to its furthest point, as a share of that line. */
  private bow(): number {
    const [from, to] = [this.way[0]!, this.way[this.furthest]!];
    const [dx, dy] = [to.x - from.x, to.y - from.y];
    const long = dx * dx + dy * dy;
    return this.way.slice(0, this.furthest).reduce((most, at) =>
      Math.max(most, Math.abs((at.x - from.x) * dy - (at.y - from.y) * dx) / long), 0);
  }

  /** Whether this position bursts it. */
  add(x: number, y: number, time: number): boolean {
    const last = this.way.at(-1);
    if (last === undefined) {
      this.way = [{ x, y, time }];
      return false;
    }
    if (Math.hypot(x - last.x, y - last.y) < PIECE) return false;
    // a finger that rested sets out when it moves, not when it came down
    if (this.way.length === 1) this.way = [{ ...last, time: Math.max(last.time, time - 50) }];
    this.way.push({ x, y, time });
    const from = this.way[0]!;
    const far = this.way[this.furthest]!;
    const out = Math.hypot(far.x - from.x, far.y - from.y);
    const now = Math.hypot(x - from.x, y - from.y);
    if (now >= out) {
      this.furthest = this.way.length - 1;
      return false;
    }
    if (out < SWING || Math.hypot(x - far.x, y - far.y) < SWING || out - now < SWING / 2) return false;
    const took = Math.max(1, far.time - from.time);
    const worth = this.bow() > BOW ? 0 : ramp(SLOW - took, 0, SLOW - QUICK) * ramp(out / took, CREEP, BRISK);
    if (worth > 0) {
      this.level = this.energy(time) + worth;
      this.time = time;
      this.axis = [(far.x - from.x) / out, (far.y - from.y) / out];
    }
    this.way = this.way.slice(this.furthest);
    this.furthest = this.way.length - 1;
    if (this.level < BURST) return false;
    this.reset();
    return true;
  }
}

export interface Body {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

/** One step of the spring the drop hangs on: it lags a little and settles with one soft swing. */
export function dropStep(body: Body, toX: number, toY: number, seconds: number): void {
  // small steps, so that a late frame does not throw it off
  for (let left = Math.min(seconds, 0.064); left > 0; left -= 0.008) {
    const step = Math.min(left, 0.008);
    body.vx += (500 * (toX - body.x) - 30 * body.vx) * step;
    body.vy += (500 * (toY - body.y) - 30 * body.vy) * step;
    body.x += body.vx * step;
    body.y += body.vy * step;
  }
}

/** A stretch along a direction, the other way narrower so that the volume stays about the same. The words
 * stay upright: turned, stretched, turned back. */
export function stretch(angle: number, by: number): string {
  if (Math.abs(by) < 0.004) return "none";
  return `rotate(${angle.toFixed(3)}rad) scale(${(1 + by).toFixed(3)}, ${(1 / (1 + by)).toFixed(3)}) `
    + `rotate(${(-angle).toFixed(3)}rad)`;
}

/** The drop's shape: pulled along its way, and swinging along the line it is shaken on. */
export function shapeOf(body: Body, energy: number, axis: readonly [number, number], time: number,
  most: number): string {
  const pull = Math.min(most, Math.hypot(body.vx, body.vy) / 5000);
  const swing = Math.min(1, energy / BURST) * most * 1.6;
  if (swing > pull) return stretch(Math.atan2(axis[1], axis[0]), swing * Math.sin(time / 38));
  return stretch(Math.atan2(body.vy, body.vx), pull);
}

/** How far the magnifier's near edge stays from the middle of a finger. */
export const FINGER = 64;
export const LENS = { width: 206, height: 88 } as const;
/** Between magnifier and bubble: room for the hint. */
const BETWEEN = 24;
/** The highest a bubble may be so that the magnifier stays free at every place of the finger (D-572): on a phone
 * 390 px wide and 844 high, with 70 px of top bar and 64 px of tab bar, half of what is left holds the finger's
 * gap, the glass, the hint and the bubble. */
export const LENS_ROOM = (780 - 70) / 2 - FINGER - LENS.height - BETWEEN;
/** Above again only with this much to spare, so that it does not flip to and fro. */
const AGAIN = 40;

export interface Stack {
  readonly side: "above" | "below";
  /** The magnifier's centre and width. */
  readonly lens: { readonly x: number; readonly y: number; readonly width: number };
  readonly bubble: { readonly left: number; readonly top: number };
}

/** Finger, gap, magnifier, bubble: upward, or downward where the top has no room; pushed in at the sides. */
export function stackAt(finger: { readonly x: number; readonly y: number }, bubble: { readonly width: number;
  readonly height: number }, screen: { readonly width: number; readonly ceiling: number; readonly floor: number },
  before: "above" | "below" | null, edge = 8): Stack {
  const need = FINGER + LENS.height + BETWEEN + bubble.height;
  const wide = Math.min(LENS.width, screen.width - 2 * edge);
  const room = finger.y - screen.ceiling;
  const under = screen.floor - finger.y;
  let side: "above" | "below" = before ?? "above";
  // a side is left only for one with clearly more room
  const more = before === null ? 0 : AGAIN;
  if (side === "above" && room < need && under > room + more) side = "below";
  else if (side === "below" && (room >= need + AGAIN || (under < need && room > under + more))) side = "above";
  const within = (value: number, half: number): number =>
    Math.max(edge + half, Math.min(value, screen.width - edge - half));
  const way = side === "above" ? -1 : 1;
  const y = finger.y + way * (FINGER + LENS.height / 2);
  const near = y + way * (LENS.height / 2 + BETWEEN);
  return { side, lens: { x: within(finger.x, wide / 2), y, width: wide },
    bubble: { left: within(finger.x, bubble.width / 2) - bubble.width / 2,
      // never off the screen: where neither side has room for it, it comes over the glass rather than out of sight
      top: Math.max(screen.ceiling, Math.min(side === "above" ? near - bubble.height : near,
        screen.floor - bubble.height)) } };
}
