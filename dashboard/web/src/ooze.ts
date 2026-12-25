// The shape of the paint that oozes over a button (D-498): thick liquid that creeps out from a spot on its edge
// (D-517), or across from a whole side, in rounded tongues of its own width, start and pace, which merge. It has
// two edges. The front fills from nothing and, going back, drains into where it came from; the back, pushed
// forward, lets it pass through (a choice leaving for the next). Pure: flow.ts gives it to the browser.

export interface Spot {
  readonly x: number;
  readonly y: number;
}

export interface Size {
  readonly w: number;
  readonly h: number;
}

/** The places paint may come from: corners and places along the edges, as shares of the width and height. */
export const SPOTS: readonly Spot[] = [{ x: 0, y: 1 }, { x: 0.7, y: 0 }, { x: 1, y: 1 }, { x: 0, y: 0.5 },
  { x: 1, y: 0 }, { x: 0.3, y: 1 }, { x: 0, y: 0 }, { x: 1, y: 0.5 }];

export type Side = "left" | "right" | "top" | "bottom";

/** Where the paint comes from. */
export type Origin = Spot | Side;

export interface Box extends Size {
  readonly left: number;
  readonly top: number;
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
  /** From a spot: `u` is the distance from `x`, `y`, and `v` the angle round it from `from`, as far along a circle
   * of radius `radius`. */
  readonly round?: { readonly x: number; readonly y: number; readonly from: number; readonly radius: number };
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

/** How fast the paint fills and drains, all over the app (D-566): every such time is given at the first speed and
 * goes through `paintMs`; the style sheet's through --paint-pace, which flow.ts sets from this. Change the speed
 * here. Not the hint, which is slower on purpose (D-501). */
export const PAINT_PACE = 0.6;
export const paintMs = (ms: number): number => Math.round(ms * PAINT_PACE);
/** Between two keyframes, in ms; the browser moves one shape into the next on every refresh in between. */
export const STEP_MS = 1000 / 60;
/** Round the button, so that a border the fill also covers is covered. */
const OVER = 5;
/** How much faster than on average a movement starts; it ends at a creep. */
const SLOWING = 1.5;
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

/** The way of a liquid from a spot: all the directions from it into the button. */
function roundSpot({ w, h }: Size, spot: Spot):
{ readonly round: NonNullable<Liquid["round"]>; readonly span: number; readonly length: number;
  readonly middle: Liquid["middle"] } {
  // a little outside the button, so that its border is covered too
  const x = spot.x * w + (spot.x === 0 ? -OVER : spot.x === 1 ? OVER : 0);
  const y = spot.y * h + (spot.y === 0 ? -OVER : spot.y === 1 ? OVER : 0);
  const corner = (spot.x === 0 || spot.x === 1) && (spot.y === 0 || spot.y === 1);
  const quarter = Math.PI / 2;
  const from = corner ? quarter * (spot.y === 0 ? spot.x === 0 ? 0 : 1 : spot.x === 1 ? 2 : 3)
    : quarter * (spot.y === 0 ? 0 : spot.x === 1 ? 1 : spot.y === 1 ? 2 : -1);
  const far = (at: number, size: number): number => Math.max(at, size - at) + OVER;
  const length = Math.hypot(far(x, w), far(y, h));
  const radius = length * 0.45;
  const turn = Math.atan2(h / 2 - y, w / 2 - x) - from;
  const angle = (turn % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI);
  return { round: { x, y, from, radius }, span: (corner ? quarter : Math.PI) * radius, length,
    middle: { u: Math.hypot(w / 2 - x, h / 2 - y), v: angle * radius } };
}

export function liquid(size: Size, origin: Origin, seed: number): Liquid {
  const { w, h } = size;
  const upright = origin === "top" || origin === "bottom";
  // along the way and across it
  const [far, wide] = upright ? [h, w] : [w, h];
  const spot = typeof origin === "string" ? null : roundSpot(size, origin);
  const least = -OVER;
  const most = (spot === null ? wide : spot.span) + OVER;
  const spacing = clamp(Math.min(h, w) * 0.36, 11, 22);
  const random = dice(seed);
  const middle = spot === null ? { u: far / 2, v: wide / 2 } : spot.middle;
  // one tongue starts right where the paint comes from, towards the middle
  const first = middle.v;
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
  return { size, origin, ...spot === null ? {} : { round: spot.round },
    length: spot === null ? far + OVER : spot.length, middle,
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
const before = (of: Liquid, tongues: readonly Tongue[]): number[] =>
  // (a spot lies just outside the button: from there on the paint is seen at once)
  tongues.map(() => -soft(tongues) - 2 + (of.round === undefined ? 0 : OVER));
const past = (of: Liquid, tongues: readonly Tongue[]): number[] =>
  tongues.map(() => of.length + of.reach * 0.55 + OVER);

/** No paint yet, all of the button covered, and all of it gone out at the far side. */
export const empty = (of: Liquid): Paint =>
  ({ front: before(of, of.front), back: before(of, of.back).map((u) => u - 1) });
export const full = (of: Liquid): Paint => ({ front: past(of, of.front), back: empty(of).back });
export const gone = (of: Liquid): Paint => ({ front: past(of, of.front), back: past(of, of.back) });

/** How long one edge takes over the button: longer on a larger one, though not by as much. */
export const duration = (size: Size): number =>
  paintMs(clamp(700 + 1.4 * Math.hypot(size.w, size.h), 760, 1100));

/** Each tongue's own pace over the movement's share `x`: a late start or an early arrival, and a hesitation on
 * the way. It never stops altogether, and the first starts at once. */
function paces(count: number, random: () => number, first: number, home = false): ((x: number) => number)[] {
  return [...Array(count).keys()].map((at) => {
    const start = at === first ? 0 : random() * 0.3;
    // going home, the one by the spot is the last to arrive
    const end = at === (home ? first : (first + 1) % count) ? 1 : 0.66 + random() * (home ? 0.24 : 0.34);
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

/** The tongue that heads for the middle. */
const leading = (of: Liquid, tongues: readonly Tongue[]): number => nearest(tongues, of.middle.v);

/** How far into the button the paint can be seen along each way across it: from where to where, and whether the
 * area grows with the square of that (from a spot). */
function room(of: Liquid): { readonly v: number; readonly lo: number; readonly hi: number }[] {
  const { size: { w, h }, round } = of;
  // every second place is enough for a share
  return of.across.filter((_, at) => at % 2 === 0).map((v) => {
    if (round === undefined) {
      const upright = of.origin === "top" || of.origin === "bottom";
      return { v, lo: 0, hi: v >= 0 && v <= (upright ? w : h) ? upright ? h : w : 0 };
    }
    const angle = round.from + v / round.radius;
    let lo = 0;
    let hi = of.length;
    for (const [at, ray, size] of [[round.x, Math.cos(angle), w], [round.y, Math.sin(angle), h]] as const) {
      if (Math.abs(ray) < 1e-9) {
        if (at < 0 || at > size) hi = 0;
        continue;
      }
      const [near, far] = [-at / ray, (size - at) / ray].sort((a, b) => a - b) as [number, number];
      lo = Math.max(lo, near);
      hi = Math.min(hi, far);
    }
    return { v, lo, hi: Math.max(lo, hi) };
  });
}

/** How much of the button is under the paint, in no particular unit. */
function share(of: Liquid, places: ReturnType<typeof room>, paint: Paint): number {
  let sum = 0;
  for (const { v, lo, hi } of places) {
    if (hi <= lo) continue;
    const front = clamp(edge(of.reach, of.front, paint.front, v, 1), lo, hi);
    const back = clamp(edge(of.reach, of.back, paint.back, v, -1), lo, hi);
    if (front > back) sum += of.round === undefined ? front - back : (front * front - back * back) / 2;
  }
  return sum;
}

/** The same way at an even gait (the owner sees a freeze where the paint as seen stands still): what changes on
 * the button, however the tongues push and hesitate, goes on from the first step to the last and only slows at
 * the end. Dead stretches, past the button's edge or with tongues resting together, are passed over. */
function gait(of: Liquid, way: readonly Paint[]): Paint[] {
  const places = room(of);
  const shares = way.map((paint) => share(of, places, paint));
  const done = [0];
  for (let at = 1; at < way.length; at += 1) done.push(done[at - 1]! + Math.abs(shares[at]! - shares[at - 1]!));
  const last = way.length - 1;
  const all = done[last]!;
  if (all === 0) return [...way];
  let at = 0;
  return way.map((paint, step) => {
    if (step === 0 || step === last) return paint;
    const goal = all * (1 - (1 - step / last) ** SLOWING);
    while (at < last - 1 && done[at + 1]! < goal) at += 1;
    const span = done[at + 1]! - done[at]!;
    const part = span === 0 ? 1 : clamp((goal - done[at]!) / span, 0, 1);
    const between = (key: "front" | "back"): number[] =>
      way[at]![key].map((value, tongue) => value + (way[at + 1]![key][tongue]! - value) * part);
    return { front: between("front"), back: between("back") };
  });
}

/** The paint's way from `from` to `to`, one state per step: every tongue goes on from where it is. */
export function flowWay(of: Liquid, from: Paint, to: Paint, ms: number, seed: number): Paint[] {
  const random = dice(seed);
  const lead = leading(of, of.front);
  const front = paces(of.front.length, random, lead, to.front[lead]! < from.front[lead]!);
  const back = paces(of.back.length, random, leading(of, of.back));
  const steps = Math.max(2, Math.round(ms / STEP_MS));
  return gait(of, [...Array(steps + 1).keys()].map((step) => {
    const x = step / steps;
    const move = (a: readonly number[], b: readonly number[], pace: readonly ((x: number) => number)[]) =>
      a.map((value, at) => x >= 1 ? b[at]! : value + (b[at]! - value) * pace[at]!(x));
    return { front: move(from.front, to.front, front), back: move(from.back, to.back, back) };
  }));
}

/** Over the button and back where it came from, in one movement: each tongue turns round in its own time, slowing
 * into the turn and gathering pace out of it. */
export function washWay(of: Liquid, from: Paint, ms: number, seed: number): Paint[] {
  const random = dice(seed);
  const turns = of.front.map(() => 0.4 + random() * 0.2);
  const lead = leading(of, of.front);
  const { back, front: none } = empty(of);
  // only just over the far end: the top is where it turns, not a place to stay
  const top = of.front.map(() => of.length);
  const steps = Math.max(2, Math.round(ms / STEP_MS));
  return gait(of, [...Array(steps + 1).keys()].map((step) => {
    const x = step / steps;
    const front = from.front.map((value, at) => {
      const turn = at === lead ? 0.4 : turns[at]!;
      if (x < turn) return value + (top[at]! - value) * Math.sin(Math.PI / 2 * x / turn);
      return none[at]! + (top[at]! - none[at]!) * (x >= 1 ? 0 : Math.cos(Math.PI / 2 * (x - turn) / (1 - turn)));
    });
    return { front, back };
  }));
}

/** Points round a hole, and the tongues they belong to. */
const ROUND = 72;
const LOBES = 9;

/** The point a share `at` of the way round a box with rounded corners about 0, 0, and the way out of it there. */
function rim(a: number, b: number, r: number, at: number): readonly [number, number, number, number] {
  const flat = 2 * (a - r);
  const upright = 2 * (b - r);
  const arc = Math.PI / 2 * r;
  let left = at * (2 * flat + 2 * upright + 4 * arc);
  // the four sides from the top on, each with the corner after it
  for (let side = 0; ; side += 1) {
    const [long, half, across] = side % 2 === 0 ? [flat, a, b] : [upright, b, a];
    const [cos, sin] = [[1, 0], [0, 1], [-1, 0], [0, -1]][side % 4]!;
    let found: [number, number, number, number] | null = null;
    if (left <= long) {
      found = [left - long / 2, -across, 0, -1];
    } else if (left <= long + arc || side === 3) {
      const turn = r === 0 ? 0 : (left - long) / r;
      found = [half - r + r * Math.sin(turn), -across + r - r * Math.cos(turn), Math.sin(turn), -Math.cos(turn)];
    }
    if (found !== null) {
      const [x, y, outX, outY] = found;
      return [x * cos! - y * sin!, x * sin! + y * cos!, outX * cos! - outY * sin!, outX * sin! + outY * cos!];
    }
    left -= long + arc;
  }
}

/** A hole that opens in the middle of the button and grows until it has taken all of it (D-565): the paint runs
 * out into the outline, on every side at once, its edge in tongues as alive as elsewhere. Clip paths for what
 * holds the paint: everything round the hole. It only ever grows. */
export function holeShapes({ w, h }: Size, ms: number, seed: number): string[] {
  const random = dice(seed);
  const pace = paces(LOBES, random, 0);
  // how far each tongue bulges ahead of the round, or lags behind it
  const lumps = pace.map((_, lobe) => (lobe % 2 === 0 ? 1 : -1) * (0.4 + random() * 0.6) * Math.min(w, h) * 0.13);
  const from = random();
  const steps = Math.max(2, Math.round(ms / STEP_MS));
  const tenth = (value: number): number => Math.round(value * 10) / 10;
  const [left, right, top, bottom] = [-OVER, w + OVER, -OVER, h + OVER];
  const outer = `${left}px ${top}px, ${right}px ${top}px, ${right}px ${bottom}px, ${left}px ${bottom}px, ${left}px ${top}px`;
  return [...Array(steps + 1).keys()].map((step) => {
    const x = step / steps;
    const far = pace.map((own) => x >= 1 ? 1 : 0.6 * (1 - (1 - x) ** 1.5) + 0.4 * own(x));
    const ring = [...Array(ROUND).keys()].map((point) => {
      const at = (point / ROUND + from) % 1 * LOBES;
      const one = Math.floor(at) % LOBES;
      const next = (one + 1) % LOBES;
      const part = (1 - Math.cos(Math.PI * (at % 1))) / 2;
      const g = far[one]! + (far[next]! - far[one]!) * part;
      const [a, b] = [g * (w / 2 + OVER), g * (h / 2 + OVER)];
      // round at first, then ever squarer, as the button is
      const [u, v, outU, outV] = rim(a, b, Math.min(a, b) * (1 - 0.85 * g), point / ROUND);
      const bulge = (lumps[one]! + (lumps[next]! - lumps[one]!) * part) * Math.min(g, 1 - g) * 2;
      return `${tenth(w / 2 + u + outU * bulge)}px ${tenth(h / 2 + v + outV * bulge)}px`;
    });
    return `polygon(evenodd, ${outer}, ${ring.join(", ")}, ${ring[0]!}, ${left}px ${top}px)`;
  });
}

/** Whether the paint is over the middle of the button: what the words stand on. */
export function overMiddle(of: Liquid, paint: Paint): boolean {
  const { u, v } = of.middle;
  return edge(of.reach, of.front, paint.front, v, 1) > u && edge(of.reach, of.back, paint.back, v, -1) < u;
}

/** The outlines of a way, as clip paths, all with the same number of points so that the browser moves one into
 * the next. An edge that does not move is worked out once. `place` turns and stretches a point of the liquid's
 * own box into the thing's (themeTurn.ts runs one along the page's diagonal). */
export function shapes(of: Liquid, way: readonly Paint[], place?: (x: number, y: number) => readonly [number, number]):
string[] {
  const { size: { w, h }, origin, round, across, reach } = of;
  const rays = new Map<number, readonly [number, number]>();
  const ray = (v: number): readonly [number, number] => {
    let found = rays.get(v);
    if (found === undefined) {
      const angle = round!.from + v / round!.radius;
      rays.set(v, found = [Math.cos(angle), Math.sin(angle)]);
    }
    return found;
  };
  const point = (u: number, v: number): string => {
    let x: number;
    let y: number;
    if (round !== undefined) {
      // nothing lies behind the spot
      const out = Math.max(0, u);
      const [cos, sin] = ray(v);
      x = round.x + out * cos;
      y = round.y + out * sin;
    } else if (origin === "left" || origin === "right") {
      x = origin === "right" ? w - u : u;
      y = v;
    } else {
      x = v;
      y = origin === "bottom" ? h - u : u;
    }
    if (place !== undefined) [x, y] = place(x, y);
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
