// What the guide behind "?" shows (guide.ts): a finger, or with a mouse its pointer, that does the gesture
// over and over until the person does. Paint leaves the "?" as liquid and lands where the finger then comes.
// Everything is a looping Web Animation on a layer that nothing can touch. Vivid: all of it; minimal: the same
// steps as plain fades and slides; off: a still picture.
import { motionLevel } from "../motion.ts";

export type Scene = "hold" | "slide" | "shake";
type Point = readonly [number, number];
/** A keyframe at a time of the loop, in ms. */
type Frame = readonly [number, Keyframe];

export const LOOP: Readonly<Record<Scene, number>> = { hold: 3200, slide: 2800, shake: 2800 };
/** How long the paint needs from the "?" to its place. */
export const FLOW_MS = 650;

const SVG = "http://www.w3.org/2000/svg";
/** A pointing hand; its fingertip is at TIP. */
const HAND = "M11 11c0-9 14-9 14 0v22c2-4 9-4 10 1c2-4 9-3 10 2c3-3 10-2 10 5v12c0 13-9 23-22 23h-4"
  + "c-8 0-13-4-17-11L3 47c-3-5 4-10 8-5z";
const ARROW = "M6 4l0 42l11-10l8 18l9-4l-8-17l15-1z";
const TIP = { hand: [18, 8] as Point, arrow: [6, 4] as Point };

export interface Show {
  /** The element scrolled: everything goes along. */
  move(by: number, x: number): void;
  /** A real finger is on the thing: the one shown gets out of the way. */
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

/** The finger or the pointer, touching at its element's own place. */
function pointer(layer: Element, touch: boolean, color: string, mirrored: boolean): {
  readonly at: HTMLElement;
  readonly art: HTMLElement;
} {
  const at = node(layer, "guide-at");
  at.style.setProperty("--paint", color);
  const art = node(at, touch ? "guide-hand" : "guide-arrow");
  const kind = touch ? "hand" : "arrow";
  const [tx, ty] = TIP[kind];
  const svg = shape(art, "svg", { width: 60, height: 76, viewBox: "0 0 60 76" });
  shape(svg, "path", { d: touch ? HAND : ARROW });
  if (touch) shape(svg, "path", { class: "guide-nail", d: "M14.5 12c0-5 7-5 7 0v6h-7z" });
  Object.assign((svg as SVGElement & ElementCSSInlineStyle).style, { left: `${-tx}px`, top: `${-ty}px`,
    transformOrigin: `${tx}px ${ty}px`, transform: `${mirrored ? "scaleX(-1) " : ""}rotate(${touch ? -24 : 0}deg)` });
  return { at, art };
}

/** Waves that run out from a spot, one for each time given. */
function waves(parent: Element, total: number, times: readonly number[], delay: number): void {
  if (motionLevel() !== "vivid") return;
  for (const time of times) {
    play(node(parent, "guide-wave"), total, [[time, { scale: "0.3", opacity: 0 }], [time + 30, { scale: "0.5", opacity: 1 }],
      [time + 620, { scale: "2.6", opacity: 0 }]], delay);
  }
}

/** The ring that fills while one stays. */
function filling(parent: Element, total: number, from: number, until: number, gone: number, delay: number): void {
  const svg = shape(parent, "svg", { class: "guide-fill", width: 56, height: 56, viewBox: "0 0 56 56" });
  const circle = shape(svg, "circle", { cx: 28, cy: 28, r: 24, pathLength: 1 });
  play(circle, total, [[from, { strokeDashoffset: 1, opacity: 1 }], [until, { strokeDashoffset: 0, opacity: 1 }],
    [gone, { strokeDashoffset: 0, opacity: 0 }]], delay);
}

/** What the gesture brings up, in small: a bubble with lines of words, above the finger. */
function ghost(layer: Element, at: Point, color: string, beside = false): {
  readonly box: HTMLElement;
  readonly place: Point;
} {
  const width = document.documentElement.clientWidth;
  // `beside`: where a real one already stands above the finger
  const x = beside ? at[0] + (at[0] < width / 2 ? 140 : -140) : at[0];
  const place: Point = [Math.max(62, Math.min(x, width - 62)), at[1] - (beside ? 14 : 66)];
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

/** Comes in, taps, comes down again and stays until the words are there; with a mouse: comes and rests. */
function hold(layer: Element, touch: boolean, at: Point, color: string, mirrored: boolean, delay: number): void {
  const total = LOOP.hold;
  const spot = node(layer, "guide-at", at);
  spot.style.setProperty("--paint", color);
  const contact = node(spot, "guide-spot");
  const hand = pointer(layer, touch, color, mirrored);
  hand.at.style.translate = `${at[0]}px ${at[1]}px`;
  const bubble = ghost(layer, at, color);
  const off: Point = [mirrored ? -22 : 22, touch ? 34 : 36];
  const up = (opacity = 1): Keyframe => to(touch ? [off[0], off[1]] : off, { scale: touch ? "1.35" : "1", opacity });
  const down: Keyframe = to([0, 0], { scale: touch ? "0.9" : "1", opacity: 1 });
  play(hand.art, total, touch
    ? [[0, up(0)], [280, up()], [520, down], [640, down], [880, up()], [1160, down], [2650, down], [2950, up()], [3200, up(0)]]
    : [[0, up(0)], [200, up()], [900, down], [2750, down], [3050, up()], [3200, up(0)]], delay);
  const flat: Keyframe = { opacity: 0.75, scale: "1" };
  const none: Keyframe = { opacity: 0, scale: "0.4" };
  play(contact, total, touch
    ? [[500, none], [540, flat], [640, flat], [800, none], [1150, none], [1200, flat], [2650, flat], [2900, none]]
    : [[900, none], [1000, flat], [2750, flat], [2950, none]], delay);
  waves(spot, total, touch ? [520, 1180, 1700] : [1000, 1700], delay);
  filling(spot, total, touch ? 1180 : 900, touch ? 2150 : 2000, 2750, delay);
  const shown = touch ? 2150 : 2000;
  play(bubble.box, total, [[shown, { opacity: 0, scale: "0.3" }], [shown + 260, { opacity: 1, scale: "1" }],
    [2850, { opacity: 1, scale: "1" }], [3100, { opacity: 0, scale: "1" }]], delay);
  if (motionLevel() === "off") {
    contact.style.opacity = "0.75";
    bubble.box.style.display = "none";
  }
}

/** Slides from the first to the second, without lifting: a trail of paint behind, waves at its edge. */
function slide(layer: Element, touch: boolean, first: Point, at: Point, color: string, mirrored: boolean): void {
  const total = LOOP.slide;
  const [start, end] = [500, 1800];
  const way = (delay: number, more: Keyframe = {}, gone: Keyframe = more): Frame[] => [
    [0, to(first, { ...more, opacity: 0 })], [250, to(first, more)], [start + delay, to(first, more)],
    [end + delay, to(at, more)], [end + delay + 300, to(at, gone)],
  ];
  if (motionLevel() === "vivid") {
    for (let drop = 1; drop <= 7; drop += 1) {
      const bead = node(layer, "guide-at");
      bead.style.setProperty("--paint", color);
      node(bead, "guide-trail").style.scale = String(1 - drop * 0.1);
      play(bead, total, way(drop * 60, { opacity: 0.75 - drop * 0.07 }, { opacity: 0 }));
    }
  }
  const spot = node(layer, "guide-at", motionLevel() === "off" ? at : null);
  spot.style.setProperty("--paint", color);
  node(spot, "guide-spot").style.opacity = "0.75";
  play(spot, total, [...way(0, { opacity: 1 }), [2500, to(at, { opacity: 0 })]]);
  waves(spot, total, [300, 650, 950, 1250, 1550, 1850], 0);
  const hand = pointer(layer, touch, color, mirrored);
  if (motionLevel() === "off") hand.at.style.translate = `${at[0]}px ${at[1]}px`;
  play(hand.at, total, [...way(0, { opacity: 1 }), [2500, to(at, { opacity: 1 })], [2750, to(at, { opacity: 0 })]]);
}

/** Shakes on the second until its bubble wobbles, pops and splatters into nothing. */
function shake(layer: Element, touch: boolean, at: Point, color: string, mirrored: boolean): void {
  const total = LOOP.shake;
  const spot = node(layer, "guide-at", at);
  spot.style.setProperty("--paint", color);
  const contact = node(spot, "guide-spot");
  const hand = pointer(layer, touch, color, mirrored);
  const bubble = ghost(layer, at, color, true);
  const vivid = motionLevel() === "vivid";
  // quicker and wider the longer it goes
  const swings = [0, -14, 18, -24, 29, -34, 36, -36, 32, 0];
  const times = [500, 620, 750, 880, 1000, 1120, 1240, 1360, 1480, 1620];
  const POP = 1620;
  hand.at.style.translate = `${at[0]}px ${at[1]}px`;
  // the fingertip's spot goes with it
  for (const part of [hand.at, spot]) {
    play(part, total, [[0, to(at, { opacity: 0 })], [250, to(at, { opacity: 1 })],
      ...swings.map((x, index): Frame => [times[index]!, to([at[0] + x, at[1]], { opacity: 1 })]),
      [2450, to(at, { opacity: 1 })], [2750, to(at, { opacity: 0 })]]);
  }
  contact.style.opacity = "0.75";
  waves(spot, total, [520, 760, 1000, 1240, 1480], 0);
  play(bubble.box, total, [[0, { opacity: 0, scale: "1", rotate: "0deg" }], [250, { opacity: 1, scale: "1" }],
    ...swings.map((x, index): Frame => [times[index]!, vivid
      ? { opacity: 1, scale: `${1 + Math.abs(x) / 90} ${1 - Math.abs(x) / 90}`, rotate: `${-x / 2.5}deg`,
        translate: `${bubble.place[0] + x * 0.6}px ${bubble.place[1]}px` }
      : { opacity: 1 }]),
    [POP + 90, { opacity: 0, scale: vivid ? "1.45" : "1" }]]);
  if (!vivid) return;
  // the splat: a ring where it was, and drops flying off
  const burst = node(layer, "guide-at", bubble.place);
  burst.style.setProperty("--paint", color);
  play(node(burst, "guide-burst"), total, [[POP, { opacity: 0, scale: "0.6" }], [POP + 40, { opacity: 1, scale: "1" }],
    [POP + 420, { opacity: 0, scale: "1.9" }]]);
  for (let drop = 0; drop < 11; drop += 1) {
    const angle = drop / 11 * Math.PI * 2 + 0.3;
    const far = 56 + (drop * 37 % 30);
    const [x, y] = [Math.cos(angle) * far * 1.25, Math.sin(angle) * far * 0.8];
    const flying = node(burst, "guide-splash");
    flying.style.width = flying.style.height = `${7 + drop * 5 % 8}px`;
    play(flying, total, [[POP, { opacity: 0, translate: "0 0", scale: "1" }], [POP + 30, { opacity: 1 }],
      [POP + 380, { opacity: 1, translate: `${x}px ${y}px`, scale: "1" }],
      [POP + 800, { opacity: 0, translate: `${x}px ${y + 34}px`, scale: "0.2" }]]);
  }
}

export interface Stage {
  readonly scene: Scene;
  /** A finger, else the mouse's pointer. */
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
  // the hand reaches in from the right below; at the right edge it would leave the screen, so from the left
  const mirrored = touch && at[0] > document.documentElement.clientWidth - 76;
  const flows = from !== null && motionLevel() === "vivid";
  if (from !== null) liquid(layer, centre(from), at, color, fromColor);
  if (scene === "hold") hold(layer, touch, at, color, mirrored, flows ? FLOW_MS - 120 : 0);
  else if (scene === "slide") slide(layer, touch, a, at, color, mirrored);
  else shake(layer, touch, at, color, mirrored);
  return {
    move: (by, x) => { layer.style.translate = `${x}px ${by}px`; },
    dim: (on) => layer.toggleAttribute("data-dim", on),
    stop: () => layer.remove(),
  };
}
