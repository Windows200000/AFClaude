// The tooltip as one drop of paint (D-459): how erratic the pointer is (the wobble that in the end bursts
// it), how the drop follows with mass, and where drop and magnifier stand around a finger. Numbers only;
// lens.ts draws them.

/** A movement is judged in pieces at least this long: trembling is shorter. */
const PIECE = 8;
/** A turn back counts after a swing of at least this: reading, or an unsteady hand, is not shaking. */
export const SWING = 24;
/** The wobble fades to a third in this many milliseconds: gone about half a second after calm. */
export const FADE_MS = 200;
/** At this much wobble the drop bursts: two quick turns back are enough. The one number to tune it with. */
export const BURST = 1.45;
/** A turn back after a longer swing than this counts half: the way back to the next line, not a shake. */
const SWEEP = 150;

export class Wobble {
  private x = 0;
  private y = 0;
  private started = false;
  private way: readonly [number, number] | null = null;
  /** How far the pointer has gone since it last turned back. */
  private run = 0;
  private level = 0;
  private time = 0;
  /** The line along which it has been shaken. */
  axis: readonly [number, number] = [1, 0];

  reset(): void {
    this.started = false;
    this.way = null;
    this.run = 0;
    this.level = 0;
  }

  energy(time: number): number {
    return this.level * Math.exp(-Math.max(0, time - this.time) / FADE_MS);
  }

  /** Whether this position bursts it. */
  add(x: number, y: number, time: number): boolean {
    if (!this.started) {
      this.started = true;
      [this.x, this.y, this.time] = [x, y, time];
      return false;
    }
    const [dx, dy] = [x - this.x, y - this.y];
    const length = Math.hypot(dx, dy);
    if (length < PIECE) return false;
    [this.x, this.y] = [x, y];
    const way = [dx / length, dy / length] as const;
    const before = this.way;
    this.way = way;
    this.level = this.energy(time);
    this.time = time;
    const along = before === null ? 1 : way[0] * before[0] + way[1] * before[1];
    if (along < 0) {
      // back again: a full turn counts one, a sharp corner less
      if (this.run >= SWING) {
        this.level += -along * (this.run > SWEEP ? 0.5 : 1);
        this.axis = way;
      }
      this.run = length;
    } else {
      // a bend adds next to nothing, a jagged one a little
      this.level += (1 - along) ** 2 * 0.5;
      this.run += length;
    }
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
  if (side === "above" && room < need && under > room) side = "below";
  else if (side === "below" && (room >= need + AGAIN || (under < need && room > under))) side = "above";
  const within = (value: number, half: number): number =>
    Math.max(edge + half, Math.min(value, screen.width - edge - half));
  const way = side === "above" ? -1 : 1;
  const y = finger.y + way * (FINGER + LENS.height / 2);
  const near = y + way * (LENS.height / 2 + BETWEEN);
  return { side, lens: { x: within(finger.x, wide / 2), y, width: wide },
    bubble: { left: within(finger.x, bubble.width / 2) - bubble.width / 2,
      top: side === "above" ? near - bubble.height : near } };
}
