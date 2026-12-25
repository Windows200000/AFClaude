// What the guide behind "?" shows (guide.ts): one drop of paint that does the gesture itself, over and over
// until the person does (D-515). In the air it is a drop with its shadow apart; down on the thing it lies flat
// with no shadow, so a tap, a hold and a mouse resting above are told apart. It leaves the "?" as liquid.
// Everything is a looping Web Animation on a layer that nothing can touch. Vivid: all of it; minimal: still
// drops that fade in turn; off: a still picture.
import { motionLevel } from "../motion.ts";

export type Scene = "hold" | "slide" | "shake";
type Point = readonly [number, number];
/** A keyframe at a time of the loop, in ms. */
type Frame = readonly [number, Keyframe];

export const LOOP: Readonly<Record<Scene, number>> = { hold: 3200, slide: 2800, shake: 2800 };
/** How long the paint needs from the "?" to its place. */
export const FLOW_MS = 650;

const SVG = "http://www.w3.org/2000/svg";
export interface Show {
  /** The element scrolled: everything goes along. */
  move(by: number, x: number): void;
  /** A real finger is on the thing: the drop shown gets out of the way. */
  dim(on: boolean): void;
  stop(): void;
}

function node(layer: Element, name: string, at: Point | null = null): HTMLElement {
  const made = document.createElement("div");
  made.className = name;
  if (at !== null) made.style.translate = `${at[0]}px ${at[1]}px`;
  layer.append(made);
  return made;
}

function shape(parent: Element, name: string, attributes: Readonly<Record<string, string | number>>): SVGElement {
  const made = document.createElementNS(SVG, name) as SVGElement;
  for (const [key, value] of Object.entries(attributes)) made.setAttribute(key, String(value));
  parent.append(made);
  return made;
}

/** One loop (or one pass, `once`) of frames given by their times. */
function play(element: Element, total: number, frames: readonly Frame[], delay = 0, once = false): void {
  if (typeof element.animate !== "function" || motionLevel() === "off") return;
  const all = [...frames];
  if (all[0]![0] > 0) all.unshift([0, all[0]![1]]);
  if (all[all.length - 1]![0] < total) all.push([total, all[all.length - 1]![1]]);
  element.animate(all.map(([ms, frame]) => ({ easing: "cubic-bezier(0.4, 0, 0.3, 1)", ...frame, offset: ms / total })),
    { duration: total, delay, iterations: once ? 1 : Infinity, fill: "both" });
}

const to = ([x, y]: Point, more: Keyframe = {}): Keyframe => ({ translate: `${x}px ${y}px`, ...more });

/** How the drop is: how high over its place, how squashed, how far its point is drawn out, and its shadow. */
interface Pose {
  readonly lift: number;
  readonly scale: string;
  readonly shape: string;
  readonly shadow: number;
}

const POINTED = "6% 50% 50% 50% / 6% 50% 50% 50%";
const ROUND = "50% 50% 50% 50% / 50% 50% 50% 50%";
const WOBBLY = "46% 54% 57% 43% / 55% 44% 56% 45%";
/** How high a drop hovers that touches nothing. */
const LIFT = 34;
const AIR: Pose = { lift: LIFT, scale: "1 1", shape: POINTED, shadow: 0.6 };
/** A mouse resting: low over the thing, never on it. */
const NEAR: Pose = { lift: 16, scale: "1 1", shape: POINTED, shadow: 0.85 };
const DOWN: Pose = { lift: 0, scale: "1.15 0.95", shape: ROUND, shadow: 0 };
const FLAT: Pose = { lift: 0, scale: "1.55 0.6", shape: ROUND, shadow: 0 };
const SPREAD: Pose = { lift: 0, scale: "1.75 1.45", shape: WOBBLY, shadow: 0 };

interface Drop {
  /** Stands on the place; moved, the whole drop goes along. */
  readonly at: HTMLElement;
  readonly shadow: HTMLElement;
  /** Lifted, squashed and turned. */
  readonly body: HTMLElement;
  readonly paint: HTMLElement;
}

/** A drop over `point` as `pose` says, standing still until it is played. */
function drop(layer: Element, point: Point, color: string, pose: Pose, size = 1): Drop {
  const at = node(layer, "guide-at", point);
  at.style.setProperty("--paint", color);
  const shadow = node(at, "guide-shadow");
  const body = node(at, "guide-body");
  const paint = node(body, "guide-drop");
  shadow.style.opacity = String(pose.shadow);
  body.style.translate = `0 ${-pose.lift}px`;
  body.style.scale = pose.scale;
  paint.style.borderRadius = pose.shape;
  if (size !== 1) paint.style.scale = String(size);
  return { at, shadow, body, paint };
}

/** The drop through its poses, each at its time of the loop, with how much of it is there. */
function pose(one: Drop, total: number, poses: readonly (readonly [number, Pose, number?])[], delay = 0): void {
  play(one.body, total, poses.map(([ms, { lift, scale }, shown = 1]): Frame =>
    [ms, { translate: `0 ${-lift}px`, scale, opacity: shown }]), delay);
  play(one.paint, total, poses.map(([ms, { shape }]): Frame => [ms, { borderRadius: shape }]), delay);
  play(one.shadow, total, poses.map(([ms, { shadow }, shown = 1]): Frame => [ms, { opacity: shadow * shown }]), delay);
}

/** What the gesture brings up, in small: a bubble with lines of words over the drop, or under it where the
 * real one already stands in that place. */
function ghost(layer: Element, at: Point, color: string): {
  readonly box: HTMLElement;
  readonly place: Point;
} {
  const width = document.documentElement.clientWidth;
  const x = Math.max(62, Math.min(at[0], width - 62));
  const taken = [...document.querySelectorAll("[data-tooltip-open] > .tooltip-bubble, .tip-lens")].some((real) => {
    const box = real.getBoundingClientRect();
    return box.left < x + 54 && box.right > x - 54 && box.top < at[1] - 47 && box.bottom > at[1] - 93;
  });
  const place: Point = [x, at[1] + (taken ? 64 : -70)];
  const box = node(layer, "guide-ghost", place);
  box.style.setProperty("--paint", color);
  for (let line = 0; line < 2; line += 1) node(box, "guide-ghost-line");
  return { box, place };
}

/** Paint from the "?" to the place: a drop that draws a neck out, tears off and lands. */
function liquid(layer: Element, from: Point, goal: Point, color: string, was: string): void {
  if (motionLevel() !== "vivid" || typeof layer.animate !== "function") return;
  const svg = shape(layer, "svg", { class: "guide-goo", width: "100%", height: "100%" });
  const filter = shape(svg, "filter", { id: "guide-goo", x: "-25%", y: "-25%", width: "150%", height: "150%",
    "color-interpolation-filters": "sRGB" });
  shape(filter, "feGaussianBlur", { in: "SourceGraphic", stdDeviation: 5, result: "soft" });
  shape(filter, "feColorMatrix", { in: "soft", type: "matrix", values: "1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 24 -10" });
  const paint = shape(svg, "g", { filter: "url(#guide-goo)", fill: color });
  // it leaves in the colour of the "?" and takes the other on the way
  paint.animate([{ fill: was }, { fill: color }], { duration: FLOW_MS, fill: "both" });
  // a bow: sideways of the straight way, to the side with more room
  const [dx, dy] = [goal[0] - from[0], goal[1] - from[1]];
  const length = Math.max(1, Math.hypot(dx, dy));
  const side = Math.min(70, length / 4) * (from[0] > document.documentElement.clientWidth / 2 ? 1 : -1);
  const along = (t: number): Point => {
    const bow = Math.sin(Math.PI * t) * side;
    return [from[0] + dx * t - dy / length * bow, from[1] + dy * t + dx / length * bow];
  };
  const steps = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1];
  const eased = (t: number): number => t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2;
  const blob = (radius: number, frames: (t: number) => { readonly at: number; readonly scale: number }): void => {
    const circle = shape(paint, "circle", { cx: 0, cy: 0, r: radius });
    circle.animate(steps.map((t) => {
      const one = frames(t);
      const [x, y] = along(one.at);
      return { transform: `translate(${x}px, ${y}px) scale(${one.scale})`, offset: t };
    }), { duration: FLOW_MS, easing: "linear", fill: "both" });
  };
  // what stays at the "?" swells, gives the drop off and is drawn back
  blob(19, (t) => ({ at: 0, scale: t < 0.2 ? 0.5 + t * 3 : Math.max(0, 1.1 - (t - 0.2) * 2.2) }));
  // the drop, and what trails it: the further back the smaller, and each leaves a little later
  blob(17, (t) => ({ at: eased(t), scale: t > 0.9 ? 1.25 : 0.85 + 0.25 * Math.sin(t * 9) * (1 - t) }));
  // near enough to each other on any way to stay one thread
  const beads = Math.min(48, Math.max(9, Math.ceil(length / 12)));
  for (let bead = 1; bead <= beads; bead += 1) {
    const share = bead / beads;
    blob(14 - 8 * share, (t) => ({ at: eased(Math.max(0, t - share * 0.17 * (1 - t))), scale: t > 0.85 ? 0 : 1 }));
  }
  const gone = svg.animate([{ opacity: 1, offset: 0 }, { opacity: 1, offset: 0.8 }, { opacity: 0, offset: 1 }],
    { duration: FLOW_MS + 120, fill: "forwards" });
  gone.onfinish = () => svg.remove();
}

/** A finger: taps, comes down again and stays, spreading until the words grow out of it. A mouse: comes and
 * rests over it, the paint gathering under it. */
function hold(layer: Element, touch: boolean, at: Point, color: string, delay: number): void {
  const total = LOOP.hold;
  const ring = node(layer, "guide-at", at);
  ring.style.setProperty("--paint", color);
  const pushed = node(ring, "guide-ripple");
  const gathered = node(ring, "guide-spot");
  const bubble = ghost(layer, at, color);
  const one = drop(layer, at, color, AIR);
  if (touch) {
    pose(one, total, [[0, AIR, 0], [260, AIR], [500, AIR], [660, DOWN], [730, FLAT], [860, DOWN], [1100, AIR],
      [1280, AIR], [1480, DOWN], [1560, FLAT], [1700, DOWN], [2400, SPREAD], [2850, SPREAD], [3050, AIR], [3200, AIR, 0]],
    delay);
    play(pushed, total, [[680, { opacity: 0, scale: "0.7" }], [730, { opacity: 1, scale: "1.1" }],
      [950, { opacity: 0.9, scale: "2" }], [1250, { opacity: 0, scale: "2.6" }]], delay);
    // what spreads from under the drop while it stays
    play(gathered, total, [[1700, { opacity: 0, scale: "0.8" }], [1800, { opacity: 0.75, scale: "1" }],
      [2850, { opacity: 0.75, scale: "2.5" }], [3000, { opacity: 0, scale: "2.5" }]], delay);
  } else {
    pose(one, total, [[0, AIR, 0], [300, AIR], [900, NEAR], [2850, NEAR], [3050, AIR], [3200, AIR, 0]], delay);
    play(gathered, total, [[900, { opacity: 0, scale: "0.2" }], [1000, { opacity: 0.8, scale: "0.4" }],
      [2100, { opacity: 0.8, scale: "1.7" }], [2850, { opacity: 0.8, scale: "1.7" }], [3000, { opacity: 0, scale: "1.7" }]],
    delay);
  }
  const shown = touch ? 2150 : 1900;
  const small = { opacity: 0, scale: "0.1", translate: `${at[0]}px ${at[1] - (touch ? 0 : NEAR.lift)}px` };
  const full = { opacity: 1, scale: "1", translate: `${bubble.place[0]}px ${bubble.place[1]}px` };
  play(bubble.box, total, [[shown, small], [shown + 350, full], [2850, full], [3100, { ...full, opacity: 0 }]], delay);
}

/** Glides from the first to the second without lifting, drawn out along its way, the bubble with it. */
function slide(layer: Element, touch: boolean, first: Point, at: Point, color: string): void {
  const total = LOOP.slide;
  const [start, end] = [550, 1800];
  const way = (delay: number, gone = 1): Frame[] => [
    [0, to(first, { opacity: 0 })], [250, to(first, { opacity: 1 })], [start + delay, to(first, { opacity: 1 })],
    [end + delay, to(at, { opacity: 1 })], [2450, to(at, { opacity: gone })], [2750, to(at, { opacity: 0 })],
  ];
  // the trail: paint left a little behind, gone on arriving
  for (let bead = 1; bead <= 6; bead += 1) {
    const trail = drop(layer, first, color, { ...(touch ? DOWN : NEAR), shape: ROUND }, 0.8 - bead * 0.09);
    trail.shadow.remove();
    play(trail.at, total, way(bead * 70, 0));
  }
  const resting = touch ? DOWN : NEAR;
  const drawn: Pose = { ...resting, scale: "1.75 0.65", shape: ROUND };
  const one = drop(layer, first, color, resting);
  play(one.at, total, way(0));
  pose(one, total, [[0, resting], [start, resting], [start + 260, drawn], [end - 250, drawn],
    [end + 60, { ...resting, scale: "0.85 1.25" }], [end + 250, resting]]);
  // stretched along the way it goes, whichever way that is
  const angle = Math.atan2(at[1] - first[1], at[0] - first[0]) * 180 / Math.PI;
  one.body.style.rotate = `${angle}deg`;
  one.paint.style.rotate = `${45 - angle}deg`;
  const bubble = ghost(layer, first, color);
  const over = bubble.place[1] - first[1];
  const along = (x: number) => Math.max(62, Math.min(x, document.documentElement.clientWidth - 62));
  play(bubble.box, total, way(90).map(([ms, frame], index): Frame => {
    const point = index < 3 ? first : at;
    return [ms, { ...frame, translate: `${along(point[0])}px ${point[1] + over}px` }];
  }));
}

/** Thrown quickly left and right, drawn out, until the bubble wobbles, bursts into drops and is gone. */
function shake(layer: Element, touch: boolean, at: Point, color: string): void {
  const total = LOOP.shake;
  // quicker and wider the longer it goes
  // near an edge of the screen less wide, so that nothing leaves it
  const reach = Math.min(1, (Math.min(at[0], document.documentElement.clientWidth - at[0]) - 24) / 60);
  const swings = [0, -26, 34, -44, 52, -58, 60, -58, 48, 0].map((x) => x * Math.max(0.5, reach));
  const times = [500, 620, 740, 860, 980, 1100, 1220, 1340, 1460, 1600];
  const POP = 1600;
  const resting = touch ? DOWN : NEAR;
  const bubble = ghost(layer, at, color);
  const way = (delay: number): Frame[] => [[0, to(at, { opacity: 0 })], [250, to(at, { opacity: 1 })],
    ...swings.map((x, index): Frame => [times[index]! + delay, to([at[0] + x, at[1]], { opacity: 1 })]),
    [2450, to(at, { opacity: 1 })], [2750, to(at, { opacity: 0 })]];
  for (let bead = 3; bead >= 1; bead -= 1) {
    const trail = drop(layer, at, color, resting, 0.85 - bead * 0.15);
    trail.shadow.remove();
    play(trail.at, total, way(bead * 55));
    play(trail.body, total, [[0, { opacity: 0 }], [times[1]!, { opacity: 0.8 }], [times[8]!, { opacity: 0.8 }],
      [times[9]!, { opacity: 0 }]]);
  }
  const one = drop(layer, at, color, resting);
  play(one.at, total, way(0));
  pose(one, total, [[0, resting], [times[0]!, resting],
    ...swings.slice(1, -1).map((x, index) =>
      [times[index + 1]!, { ...resting, scale: `${1 + Math.abs(x) / 90} ${1 - Math.abs(x) / 170}`, shape: WOBBLY }] as const),
    [times[9]!, resting]]);
  play(bubble.box, total, [[0, { opacity: 0, scale: "1", rotate: "0deg" }], [250, { opacity: 1, scale: "1" }],
    ...swings.map((x, index): Frame => [times[index]!, { opacity: 1,
      scale: `${1 + Math.abs(x) / 160} ${1 - Math.abs(x) / 160}`, rotate: `${-x / 4}deg`,
      translate: `${bubble.place[0] + x * 0.5}px ${bubble.place[1]}px` }]),
    [POP + 90, { opacity: 0, scale: "1.45" }]]);
  // the burst: drops flying off
  const burst = node(layer, "guide-at", bubble.place);
  burst.style.setProperty("--paint", color);
  for (let bit = 0; bit < 11; bit += 1) {
    const angle = bit / 11 * Math.PI * 2 + 0.3;
    const far = 56 + (bit * 37 % 30);
    const [x, y] = [Math.cos(angle) * far * 1.25, Math.sin(angle) * far * 0.8];
    const flying = node(burst, "guide-splash");
    flying.style.width = flying.style.height = `${9 + bit * 5 % 9}px`;
    play(flying, total, [[POP, { opacity: 0, translate: "0 0", scale: "1" }], [POP + 30, { opacity: 1 }],
      [POP + 380, { opacity: 1, translate: `${x}px ${y}px`, scale: "1" }],
      [POP + 800, { opacity: 0, translate: `${x}px ${y + 34}px`, scale: "0.2" }]]);
  }
}

/** Minimal and off: the same told by drops that stay where they are. Minimal fades them in turn. */
function calm(layer: Element, scene: Scene, touch: boolean, first: Point, at: Point, color: string): void {
  const total = LOOP[scene];
  const resting = touch ? DOWN : NEAR;
  /** There from `from` to `till` of the loop; with motion off it stays all the same. */
  const during = (element: Element, from: number, till: number): void =>
    play(element, total, [[from, { opacity: 0 }], [from + 250, { opacity: 1 }], [till - 250, { opacity: 1 }],
      [till, { opacity: 0 }]]);
  const off = motionLevel() === "off";
  if (scene === "hold") {
    const ring = node(layer, "guide-at", at);
    ring.style.setProperty("--paint", color);
    const mark = node(ring, touch ? "guide-ripple" : "guide-spot");
    mark.style.opacity = "0.8";
    mark.style.scale = touch ? "1.9" : "1.7";
    // a finger: down once (the tap), up, down to stay; off: only the last
    if (touch && !off) {
      during(drop(layer, at, color, DOWN).at, 200, 800);
      during(drop(layer, at, color, AIR).at, 800, 1400);
    }
    const held = drop(layer, at, color, touch ? { ...SPREAD, scale: "1.5 1.3" } : NEAR);
    during(held.at, touch ? 1400 : 200, total);
    during(mark, touch ? 200 : 1100, total);
    during(ghost(layer, at, color).box, 2000, total);
    return;
  }
  const bubble = ghost(layer, at, color);
  if (scene === "slide") {
    for (let step = 0; step <= 3; step += 1) {
      const share = step / 3;
      const one = drop(layer, [first[0] + (at[0] - first[0]) * share, first[1] + (at[1] - first[1]) * share], color,
        resting, 0.4 + 0.6 * share);
      during(one.at, 200 + step * 350, total);
    }
    during(bubble.box, 1250, total);
    return;
  }
  for (const [x, from, till] of [[-48, 600, 1100], [48, 1100, 1600]] as const) {
    const side = drop(layer, [at[0] + x, at[1]], color, resting, 0.7);
    side.body.style.opacity = "0.6";
    during(side.at, from, till);
  }
  during(drop(layer, at, color, resting).at, 200, total);
  during(bubble.box, 200, 1900);
}

export interface Stage {
  readonly scene: Scene;
  /** A finger, else a mouse. */
  readonly touch: boolean;
  readonly first: Element;
  readonly second: Element;
  readonly color: string;
  /** The "?" the paint comes out of; null: it is there already. */
  readonly from: Element | null;
  readonly fromColor: string;
}

const centre = (element: Element): Point => {
  const box = element.getBoundingClientRect();
  return [box.left + box.width / 2, box.top + box.height / 2];
};

export function showScene({ scene, touch, first, second, color, from, fromColor }: Stage): Show {
  const layer = document.createElement("div");
  layer.className = "guide-show";
  layer.setAttribute("aria-hidden", "true");
  document.body.append(layer);
  const a = centre(first);
  const b = centre(second);
  const at = scene === "hold" ? a : b;
  const vivid = motionLevel() === "vivid";
  // the paint arrives where the drop first is: hovering over its place
  if (from !== null && vivid) liquid(layer, centre(from), [at[0], at[1] - LIFT], color, fromColor);
  if (!vivid) calm(layer, scene, touch, a, at, color);
  else if (scene === "hold") hold(layer, touch, at, color, from === null ? 0 : FLOW_MS - 120);
  else if (scene === "slide") slide(layer, touch, a, at, color);
  else shake(layer, touch, at, color);
  return {
    move: (by, x) => { layer.style.translate = `${x}px ${by}px`; },
    dim: (on) => layer.toggleAttribute("data-dim", on),
    stop: () => layer.remove(),
  };
}
