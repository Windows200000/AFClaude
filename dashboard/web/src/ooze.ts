// The shape of the paint that oozes over a button (D-498): thick liquid that creeps in from a corner, or from a
// whole side, in rounded tongues of its own width, start and pace, which merge. It has two edges, a front and a
// back, both pushed forward, so it fills (front), drains (back) or passes through (both). Pure: flow.ts gives it
// to the browser.

export interface Spot {
  readonly x: number;
  readonly y: number;
}

export interface Size {
  readonly w: number;
  readonly h: number;
}

/** A corner: 1 for the right and for the bottom. */
export interface Corner {
  readonly right: 0 | 1;
  readonly bottom: 0 | 1;
}

export type Side = "left" | "right" | "top" | "bottom";

/** Where the paint comes from. */
export type Origin = Corner | Side;

export interface Box extends Size {
  readonly left: number;
  readonly top: number;
}

/** The corner nearest to `spot`; a press by key has none and starts at the bottom left. */
export function cornerFor(size: Size, spot: Spot | null): Corner {
  if (spot === null) return { right: 0, bottom: 1 };
  return { right: spot.x > size.w / 2 ? 1 : 0, bottom: spot.y > size.h / 2 ? 1 : 0 };
}

/** A choice moves from the button at `old` to the one at `next`: the side of `next` that faces `old`. Paint
 * leaves `old` through its opposite and comes into `next` through it, so both flow the same way. Level with each
 * other: left or right; in another row: top or bottom. */
export function sideFacing(old: Box, next: Box): Side {
  const across = next.left + next.w / 2 - old.left - old.w / 2;
  const down = next.top + next.h / 2 - old.top - old.h / 2;
  if (Math.abs(down) < Math.min(old.h, next.h) / 2) return across > 0 ? "left" : "right";
  return down > 0 ? "top" : "bottom";
}

interface Tongue {
  /** Its place across the way, and half its width. */
  readonly c: number;
  readonly r: number;
}

/** One button's liquid: the way it runs (`u`), across it (`v`), and its tongues. */
export interface Liquid {
  readonly size: Size;
  readonly origin: Origin;
  /** The way's slant: from a corner towards the far one, from a side straight across. */
  readonly cos: number;
  readonly sin: number;
  /** How far along the way the button reaches. */
  readonly length: number;
  /** The middle of the button, along and across. */
  readonly middle: { readonly u: number; readonly v: number };
  /** How far a tongue's head is ahead of its sides. */
  readonly reach: number;
  /** The places across the way where the edges are drawn. */
  readonly across: readonly number[];
  readonly front: readonly Tongue[];
  readonly back: readonly Tongue[];
}

/** Where the paint is: how far each tongue of the two edges has got. */
export interface Paint {
  readonly front: readonly number[];
  readonly back: readonly number[];
}

/** Between two keyframes, in ms; the browser moves one shape into the next on every refresh in between. */
export const STEP_MS = 1000 / 60;
/** Round the button, so that a border the fill also covers is covered. */
const OVER = 5;
/** How softly two tongues run into each other. */
const SOFT = 3.5;

const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));

/** Numbers from 0 to 1 that the seed alone decides. */
export function dice(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = state + 0x6d2b79f5 >>> 0;
    let t = Math.imul(state ^ state >>> 15, state | 1);
    t ^= t + Math.imul(t ^ t >>> 7, t | 61);
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}

export function liquid(size: Size, origin: Origin, seed: number): Liquid {
  const { w, h } = size;
  const side = typeof origin === "string";
  const upright = origin === "top" || origin === "bottom";
  // along the way and across it
  const [far, wide] = upright ? [h, w] : [w, h];
  // towards the far corner: across a wide button nearly level, across a round one slanted
  const angle = side ? 0 : clamp(Math.atan2(h, w), 0.2, Math.PI / 4);
  const cos = Math.cos(angle);
  const sin = Math.sin(angle);
  const least = -(far + OVER) * sin - OVER;
  const most = (wide + OVER) * cos + OVER;
  const spacing = clamp(Math.min(h, w) * 0.36, 11, 22);
  const random = dice(seed);
  // one tongue starts right where the paint comes from
  const first = side ? wide / 2 : 0;
  const tongues = (): Tongue[] => {
    const found: Tongue[] = [];
    for (let at = least + random() * spacing * 0.5; at < most + spacing * 0.5; at += spacing * (0.65 + random() * 0.7)) {
      found.push({ c: at, r: spacing * (0.55 + random() * 0.45) });
    }
    const near = nearest(found, first);
    found[near] = { c: first, r: found[near]!.r };
    return found;
  };
  const count = Math.round(clamp((most - least) / 2.5, 24, 64));
  return { size, origin, cos, sin, length: (far + OVER) * cos + (side ? 0 : (wide + OVER) * sin),
    middle: { u: far / 2 * cos + wide / 2 * sin, v: wide / 2 * cos - far / 2 * sin },
    reach: clamp(Math.min(h, w) * 0.55, 14, 28),
    across: [...Array(count).keys()].map((at) => least + (most - least) * at / (count - 1)),
    front: tongues(), back: tongues() };
}

/** How far behind its head a tongue's side is, `q` half widths from its middle: a round head. */
const drop = (reach: number, q: number): number => reach * (1 - Math.exp(-0.9 * q * q));

/** The edge at `v`: the tongues run into each other, the furthest ahead (`way` 1) or behind (-1) leading. Runs
 * for every point of every step, so it allocates nothing. */
function edge(reach: number, tongues: readonly Tongue[], heads: readonly number[], v: number, way: 1 | -1): number {
  // the tongues grow out of a level edge, so that at rest nothing of them shows
  let lead = -Infinity;
  for (let at = 0; at < heads.length; at += 1) lead = Math.max(lead, heads[at]!);
  const long = reach * clamp((lead + soft(tongues) + 2) / reach, 0, 1);
  let top = -Infinity;
  let sum = 0;
  for (let at = 0; at < tongues.length; at += 1) {
    const { c, r } = tongues[at]!;
    const value = way * heads[at]! - drop(long, Math.abs(v - c) / r);
    if (value > top) {
      sum = sum * Math.exp((top - value) / SOFT) + 1;
      top = value;
    } else if (value > top - 6 * SOFT) {
      sum += Math.exp((value - top) / SOFT);
    }
  }
  return way * (top + SOFT * Math.log(sum));
}

const soft = (tongues: readonly Tongue[]): number => SOFT * Math.log(tongues.length);

/** The edges before the button and past it. */
const before = (tongues: readonly Tongue[]): number[] => tongues.map(() => -soft(tongues) - 2);
const past = (of: Liquid, tongues: readonly Tongue[]): number[] =>
  tongues.map(() => of.length + of.reach + soft(tongues) + OVER);

/** No paint yet, all of the button covered, and all of it gone out at the far side. */
export const empty = (of: Liquid): Paint => ({ front: before(of.front), back: before(of.back).map((u) => u - 1) });
export const full = (of: Liquid): Paint => ({ front: past(of, of.front), back: empty(of).back });
export const gone = (of: Liquid): Paint => ({ front: past(of, of.front), back: past(of, of.back) });

/** How long one edge takes over the button: longer on a larger one, though not by as much. */
export const duration = (size: Size): number => clamp(700 + 1.4 * Math.hypot(size.w, size.h), 760, 1100);

/** Each tongue's own pace over the movement's share `x`: a late start or an early arrival, and a hesitation on
 * the way. It never stops altogether, and the first starts at once. */
function paces(count: number, random: () => number, first: number): ((x: number) => number)[] {
  return [...Array(count).keys()].map((at) => {
    const start = at === first ? 0 : random() * 0.3;
    const end = at === (first + 1) % count ? 1 : 0.66 + random() * 0.34;
    const often = random() < 0.5 ? 1 : 2;
    const phase = random() * 2 * Math.PI;
    const chance = random();
    // the first does not hesitate: a tap is answered at once
    const much = at === first ? 0 : 0.45 + chance * 0.4;
    return (x: number): number => {
      const z = clamp((x - start) / (end - start), 0, 1);
      const g = z + much * (Math.sin(2 * Math.PI * often * z + phase) - Math.sin(phase)) / (2 * Math.PI * often);
      // quick at the start, creeping at the end
      return 0.7 * g + 0.3 * (1 - clamp(1 - g, 0, 1) ** 3);
    };
  });
}

/** The tongue at `v`, or the nearest to it. */
function nearest(tongues: readonly Tongue[], v: number): number {
  let best = 0;
  for (let at = 1; at < tongues.length; at += 1) {
    if (Math.abs(tongues[at]!.c - v) < Math.abs(tongues[best]!.c - v)) best = at;
  }
  return best;
}

/** The tongue beside the corner (at 0 across), or in the middle of a side. */
const leading = (of: Liquid, tongues: readonly Tongue[]): number =>
  nearest(tongues, typeof of.origin === "string" ? of.middle.v : 0);

/** The paint's way from `from` to `to`, one state per step: every tongue goes on from where it is. `trail`:
 * the share of the time the back edge waits before it follows (0: both at once). */
export function flowWay(of: Liquid, from: Paint, to: Paint, ms: number, seed: number, trail = 0): Paint[] {
  const random = dice(seed);
  const front = paces(of.front.length, random, leading(of, of.front));
  const back = paces(of.back.length, random, leading(of, of.back));
  const steps = Math.max(2, Math.round(ms / STEP_MS));
  return [...Array(steps + 1).keys()].map((step) => {
    const x = step / steps;
    const ahead = trail === 0 ? x : Math.min(1, x / (1 - trail * 0.8));
    const behind = trail === 0 ? x : Math.max(0, (x - trail) / (1 - trail));
    const move = (a: readonly number[], b: readonly number[], pace: readonly ((x: number) => number)[], at: number) =>
      a.map((value, index) => at >= 1 ? b[index]! : value + (b[index]! - value) * pace[index]!(at));
    return { front: move(from.front, to.front, front, ahead), back: move(from.back, to.back, back, behind) };
  });
}

/** Whether the paint is over the middle of the button: what the words stand on. */
export function overMiddle(of: Liquid, paint: Paint): boolean {
  const { u, v } = of.middle;
  return edge(of.reach, of.front, paint.front, v, 1) > u && edge(of.reach, of.back, paint.back, v, -1) < u;
}

/** The outlines of a way, as clip paths, all with the same number of points so that the browser moves one into
 * the next. An edge that does not move is worked out once. */
export function shapes(of: Liquid, way: readonly Paint[]): string[] {
  const { size: { w, h }, origin, cos, sin, across, reach } = of;
  const point = (u: number, v: number): string => {
    const along = u * cos - v * sin;
    const down = u * sin + v * cos;
    let x: number;
    let y: number;
    if (typeof origin !== "string") {
      x = origin.right === 1 ? w - along : along;
      y = origin.bottom === 1 ? h - down : down;
    } else if (origin === "left" || origin === "right") {
      x = origin === "right" ? w - along : along;
      y = down;
    } else {
      x = down;
      y = origin === "bottom" ? h - along : along;
    }
    // toFixed is the slowest part of a shape
    return `${Math.round(x * 10) / 10}px ${Math.round(y * 10) / 10}px`;
  };
  const still = (part: "front" | "back"): boolean =>
    way.every((paint) => paint[part].every((value, at) => value === way[0]![part][at]));
  const backStill = still("back");
  const frontStill = still("front");
  let back: number[] = [];
  let backText = "";
  let front: number[] = [];
  let frontText = "";
  return way.map((paint, step) => {
    const newBack = step === 0 || !backStill;
    if (newBack) {
      back = across.map((v) => edge(reach, of.back, paint.back, v, -1));
      backText = back.map((u, at) => point(u, across[at]!)).join(", ");
    }
    if (newBack || !frontStill) {
      if (step === 0 || !frontStill) front = across.map((v) => edge(reach, of.front, paint.front, v, 1));
      // where the back has caught up, nothing is left
      frontText = front.map((u, at) => point(Math.max(u, back[at]!), across[at]!)).reverse().join(", ");
    }
    return `polygon(${backText}, ${frontText})`;
  });
}
