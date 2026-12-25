// How a tooltip comes out of what it explains (D-459, D-501): as thick liquid. A drop shows at once at the
// element's edge, creeps over to where the bubble stands, unevenly, and oozes out into it; closing, it goes
// back the same way. One outline of a fixed number of points, computed ahead: it clips the real bubble and
// a sheet of paint under its words, so no word is ever scaled or moved, and only clip-path and opacity
// move (no script per frame). The same outline lets one movement go on from where the paint is.

export interface Box {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

export interface Point {
  readonly x: number;
  readonly y: number;
}

/** The outline: the left side from the top down, then the right side from the bottom up. */
export type Outline = readonly Point[];

export interface Ends {
  /** The coloured part it comes out of. */
  readonly from: Box;
  readonly bubble: Box;
}

/** Opening takes this long, by the bubble's size; closing is somewhat quicker. */
export const OPEN_MS = { least: 450, most: 700 } as const;
export const CLOSE_MS = { least: 300, most: 400 } as const;
/** Points along the neck and along the bubble, on each side. */
const NECK_POINTS = 10;
const BODY_POINTS = 18;
/** The bubble's own corner. */
const CORNER = 10;
/** A drop on a long way drags a tail of at most this length. */
const TAIL = 120;
const STEPS = 32;

const clamp = (value: number, least = 0, most = 1): number => Math.max(least, Math.min(most, value));
const lerp = (a: number, b: number, by: number): number => a + (b - a) * by;
const span = (t: number, start: number, end: number): number => clamp((t - start) / (end - start));
const out = (by: number): number => 1 - (1 - by) ** 3;
const smooth = (by: number): number => by * by * (3 - 2 * by);

export function openTime(bubble: Box): number {
  return Math.round(clamp(400 + (bubble.width + bubble.height) * 0.7, OPEN_MS.least, OPEN_MS.most));
}

export function closeTime(bubble: Box): number {
  return Math.round(clamp(openTime(bubble) * 0.58, CLOSE_MS.least, CLOSE_MS.most));
}

/** The paint at a share `p` of the way out. */
export function oozeOutline(p: number, { from, bubble }: Ends): Outline {
  const down = bubble.top + bubble.height / 2 >= from.top + from.height / 2;
  const way = down ? 1 : -1;
  // where it leaves the element, and how far it is from there to the bubble
  const edge = down ? from.top + from.height : from.top;
  const gap = Math.max(0, way * ((down ? bubble.top : bubble.top + bubble.height) - edge));
  const reach = way * ((down ? bubble.top + bubble.height : bubble.top) - edge);
  const root = clamp(Math.min(from.width, from.height) / 2, 13, 18);
  const bx = bubble.left + bubble.width / 2;
  const sx = clamp(bx, from.left + Math.min(root, from.width / 2), from.left + from.width - Math.min(root, from.width / 2));

  // the front creeps over; the tail stays at the element for a while and is then drawn in
  const front = lerp(root, reach, 1 - (1 - span(p, 0, 0.46)) ** 2);
  const tail = Math.min(front - 1.6 * root, Math.max(lerp(-root * 0.7, gap, smooth(span(p, 0.36, 0.9))),
    Math.min(gap, front - bubble.height - TAIL)));
  const near = clamp(gap, tail, front);
  // round as a drop while it travels, the bubble's own corners as it lands
  const corner = Math.min(lerp(64, CORNER, smooth(span(p, 0.35, 0.9))), (front - tail) / 2);
  const domed = 1 - smooth(span(p, 0.45, 0.9));
  // it spreads once it is there: when the front reaches the bubble's place
  const arrival = 0.2 * clamp(gap / Math.max(1, reach));

  const us: number[] = [];
  const neck: number[] = [];
  for (let index = 0; index < NECK_POINTS + BODY_POINTS; index += 1) {
    const inNeck = index < NECK_POINTS;
    // more points at the ends, where the corners are
    const share = inNeck ? index / NECK_POINTS : (1 - Math.cos((index - NECK_POINTS) / (BODY_POINTS - 1) * Math.PI)) / 2;
    us.push(inNeck ? lerp(tail, near, share) : lerp(near, front, share));
  }
  const middles = us.map((u) => lerp(sx, bx, smooth(gap === 0 ? 1 : clamp(u / gap))));
  // thinnest in the middle of the neck, thinner as time goes
  for (const u of us) {
    const along = gap === 0 ? 1 : clamp(u / gap);
    neck.push(root * (1 - 0.4 * Math.sin(along * Math.PI) * span(front, 0, gap + 1)) * (1 - 0.6 * smooth(span(p, 0.35, 0.85))));
  }
  const sides = [-1, 1].map((side) => {
    let half = us.map((u, index) => {
      const depth = clamp((u - gap) / bubble.height);
      // each place spreads at its own time: a lobe that pushes ahead and one that follows
      const late = 0.03 + arrival + 0.08 * depth + 0.12 * (0.5 + 0.5 * Math.sin(depth * 4 + side * 2.2));
      // the neck keeps its own width; the step into the bubble is a slope
      const spread = out(span(p, late, late + 0.55)) * smooth(clamp((u - gap + 30) / 30));
      const full = side * ((side < 0 ? bubble.left : bubble.left + bubble.width) - middles[index]!);
      return lerp(neck[index]!, full, spread);
    });
    // soft as paint is: no step between a place and its neighbours
    const soft = 1 - smooth(span(p, 0.7, 1));
    for (let pass = 0; pass < 4; pass += 1) {
      half = half.map((value, index) => index === 0 || index === half.length - 1 ? value
        : lerp(value, (half[index - 1]! + 2 * value + half[index + 1]!) / 4, soft));
    }
    return half.map((value, index) => {
      const end = Math.max(0, Math.min(us[index]! - tail, front - us[index]!));
      // a drop's ends are domes across its whole width; a landed bubble's are its corners
      const short = end < corner ? 1 - Math.sqrt(Math.max(0, 1 - ((corner - end) / corner) ** 2)) : 0;
      const inset = lerp(corner * short, value * short, domed);
      return middles[index]! + side * Math.max(0, value - inset);
    });
  });
  const left = us.map((u, index): Point => ({ x: sides[0]![index]!, y: edge + way * u }));
  const right = us.map((u, index): Point => ({ x: sides[1]![index]!, y: edge + way * u }));
  if (!down) {
    left.reverse();
    right.reverse();
  }
  return [...left, ...right.reverse()];
}

/** The bubble's own outline, as the movement ends. */
export const boxOutline = (bubble: Box): Outline =>
  oozeOutline(1, { bubble, from: { left: bubble.left + bubble.width / 2, top: bubble.top - 1, width: 0, height: 0 } });

const centre = (outline: Outline): Point => ({ x: outline.reduce((sum, at) => sum + at.x, 0) / outline.length,
  y: outline.reduce((sum, at) => sum + at.y, 0) / outline.length });

/** From one outline to another, the places nearest the goal first: it flows over as a drop with a tail. */
export function flowOutline(from: Outline, to: Outline, t: number): Outline {
  const [start, goal] = [centre(from), centre(to)];
  const far = from.map((at) => Math.hypot(at.x - goal.x, at.y - goal.y));
  const least = Math.min(...far);
  const range = Math.max(1, Math.max(...far) - least);
  let outline = to.map((at, index) => {
    const late = 0.2 * (far[index]! - least) / range;
    const by = smooth(span(t, late, late + 0.8));
    return { x: lerp(from[index]!.x, at.x, by), y: lerp(from[index]!.y, at.y, by) };
  });
  // none of it at either end; in between it gathers into a drop that drags a tail behind, then spreads again
  const under = Math.sin(clamp(t) * Math.PI);
  const [ax, ay] = [goal.x - start.x, goal.y - start.y];
  const far2 = Math.hypot(ax, ay);
  if (far2 > 20) {
    const middle = centre(outline);
    outline = outline.map((at) => {
      const [dx, dy] = [at.x - middle.x, at.y - middle.y];
      const length = Math.max(1, Math.hypot(dx, dy));
      const behind = Math.max(0, -(dx * ax + dy * ay) / (length * far2));
      const radius = Math.min(length, 24 + Math.min(70, far2 * 0.3) * behind ** 4);
      const by = under;
      return { x: lerp(at.x, middle.x + dx / length * radius, by), y: lerp(at.y, middle.y + dy / length * radius, by) };
    });
  }
  for (let pass = 0; pass < 6; pass += 1) {
    const count = outline.length;
    outline = outline.map((at, index) => {
      const [before, after] = [outline[(index + count - 1) % count]!, outline[(index + 1) % count]!];
      return { x: lerp(at.x, (before.x + 2 * at.x + after.x) / 4, under),
        y: lerp(at.y, (before.y + 2 * at.y + after.y) / 4, under) };
    });
  }
  return outline;
}

/** One movement: the outline and how much of the two sheets covers the bubble, by the share of its time. */
export interface Movement {
  readonly ms: number;
  outline(t: number): Outline;
  /** How far out it is, which says what the sheets show: 0 at the element, 1 the bubble. */
  out(t: number): number;
}

/** Out of the element; or on from where the paint is, when there is some. */
export function opening(ends: Ends, paint: { readonly outline: Outline; readonly out: number } | null): Movement {
  const ms = openTime(ends.bubble);
  if (paint === null) return { ms, outline: (t) => oozeOutline(t, ends), out: (t) => t };
  const goal = boxOutline(ends.bubble);
  // the new words come under the paint and out of it
  return { ms, outline: (t) => flowOutline(paint.outline, goal, t), out: (t) => lerp(0.15, 1, t) };
}

/** Back the same way; broken off on the way out, it turns round where it is. */
export function closing(ends: Ends, at: { readonly outline: Outline; readonly out: number } | null): Movement {
  const start = at?.out ?? 1;
  const back = (t: number): number => start * (1 - smooth(t));
  return {
    ms: closeTime(ends.bubble),
    out: back,
    outline: (t) => {
      const goal = oozeOutline(back(t), ends);
      if (at === null) return goal;
      const by = smooth(span(t, 0, 0.4));
      return goal.map((to, index) => ({ x: lerp(at.outline[index]!.x, to.x, by), y: lerp(at.outline[index]!.y, to.y, by) }));
    },
  };
}

/** How much the sheet over the words and the one under them cover. */
export const sheets = (share: number): { readonly veil: number; readonly paint: number } =>
  ({ veil: 1 - span(share, 0.18, 0.5), paint: 1 - smooth(span(share, 0.45, 0.95)) });

const polygon = (outline: Outline, box: Box): string =>
  `polygon(${outline.map((at) => `${(at.x - box.left).toFixed(1)}px ${(at.y - box.top).toFixed(1)}px`).join(", ")})`;

interface Running {
  readonly move: Movement;
  readonly clip: Animation;
  end(): void;
}

let running: Running | null = null;

/** Where the paint of the running movement is. */
export function paintNow(): { readonly outline: Outline; readonly out: number } | null {
  if (running === null) return null;
  const t = clamp(Number(running.clip.currentTime ?? 0) / running.move.ms);
  return { outline: running.move.outline(t), out: running.move.out(t) };
}

/** Ends the movement at once; the bubble shows as it is. */
export function stopPour(): void {
  running?.end();
}

function play(bubble: HTMLElement, box: Box, move: Movement, done: () => void): void {
  const times = Array.from({ length: STEPS + 1 }, (_, index) => index / STEPS);
  const outlines = times.map((t) => move.outline(t));
  // the paint under the words reaches wherever the outline goes; the outline alone shapes it
  const points = outlines.flat();
  const left = Math.min(box.left, ...points.map((at) => at.x));
  const top = Math.min(box.top, ...points.map((at) => at.y));
  const right = Math.max(box.left + box.width, ...points.map((at) => at.x));
  const bottom = Math.max(box.top + box.height, ...points.map((at) => at.y));
  const sheet = (name: string): HTMLElement => {
    const element = document.createElement("span");
    element.className = name;
    element.setAttribute("aria-hidden", "true");
    bubble.append(element);
    return element;
  };
  const paint = sheet("tip-ooze");
  // inside the bubble's 2px border
  Object.assign(paint.style, { left: `${left - box.left - 2}px`, top: `${top - box.top - 2}px`,
    width: `${right - left}px`, height: `${bottom - top}px` });
  const veil = sheet("tip-veil");
  bubble.setAttribute("data-pouring", "true");
  const timing: KeyframeAnimationOptions = { duration: move.ms, easing: "linear", fill: "both", id: "motion" };
  const clip = bubble.animate(outlines.map((outline) => ({ clipPath: polygon(outline, box) })), timing);
  const fades = [
    paint.animate(times.map((t) => ({ opacity: sheets(move.out(t)).paint })), timing),
    veil.animate(times.map((t) => ({ opacity: sheets(move.out(t)).veil })), timing),
  ];
  const own: Running = {
    move,
    clip,
    end: () => {
      if (running === own) running = null;
      for (const animation of [clip, ...fades]) animation.cancel();
      paint.remove();
      veil.remove();
      bubble.removeAttribute("data-pouring");
      done();
    },
  };
  running = own;
  clip.onfinish = () => own.end();
}

const animated = (bubble: HTMLElement): boolean =>
  typeof bubble.animate === "function" && typeof bubble.getBoundingClientRect === "function";

export interface Pour {
  readonly bubble: HTMLElement;
  readonly from: Box;
  /** The one shown just before: the paint flows over from there. */
  readonly last: { readonly box: Box } | null;
  /** How long it takes, where not by its size (a menu, which is pressed rather than read). */
  readonly ms?: number;
}

/** Brings the bubble out. Nothing waits for it: it is in its place from the start. */
export function pour({ bubble, from, last, ms }: Pour): void {
  const paint = paintNow() ?? (last === null ? null : { outline: boxOutline(last.box), out: 1 });
  stopPour();
  if (!animated(bubble)) return;
  const box = bubble.getBoundingClientRect();
  if (box.width === 0) return;
  const move = opening({ from, bubble: box }, paint);
  play(bubble, box, ms === undefined ? move : { ...move, ms }, () => {});
}

/** A picture of the bubble goes back into its element; the bubble itself is gone with its tooltip. */
export function flowBack(bubble: HTMLElement, from: Box): void {
  const at = paintNow();
  stopPour();
  if (!animated(bubble) || typeof bubble.cloneNode !== "function") return;
  const box = bubble.getBoundingClientRect();
  if (box.width === 0) return;
  const ghost = bubble.cloneNode(true) as HTMLElement;
  for (const name of ["id", "role", "popover", "data-held", "data-stays", "data-hint"]) ghost.removeAttribute(name);
  ghost.setAttribute("data-float", "true");
  ghost.setAttribute("data-ghost", "true");
  ghost.setAttribute("aria-hidden", "true");
  ghost.inert = true;
  Object.assign(ghost.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`,
    height: `${box.height}px`, translate: "none", transform: "none" });
  // the real one goes without a fade of its own
  bubble.setAttribute("data-gone", "true");
  (bubble.closest("dialog") ?? document.body).append(ghost);
  if (typeof ghost.showPopover === "function") {
    ghost.popover = "manual";
    ghost.showPopover();
  }
  play(ghost, box, closing({ from, bubble: box }, at), () => ghost.remove());
}
