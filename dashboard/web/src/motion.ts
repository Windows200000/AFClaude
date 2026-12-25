// All movement of the dashboard (D-459): short, soft everyday motion, and now and then a splat or a smear of
// paint in a project's colour. CSS for what a style rule can say (presses, first show), the Web Animations
// API for the rest; a library would add nothing to these two. Only transforms, opacity and paint are
// animated, nothing loops, and nothing waits for an animation: the page is changed first and the movement
// shows what changed. `installMotion()` is called by the two browser entry points alone.
import { options } from "preact";

/** The durations, in milliseconds; styles.css has the same ones as `--m-*`. */
export const MS = {
  press: 120, quick: 160, move: 200, soft: 240,
  wave: 600, smear: 620, splat: 720, cooldown: 2500, flow: 180, pop: 300,
} as const;
const EASE = "cubic-bezier(0.2, 0.8, 0.25, 1)";

/** "calm": no splats and smears. "off": nothing moves. */
export type MotionSetting = "on" | "calm" | "off";

let setting: MotionSetting = "on";

const reduced = (): boolean => typeof window !== "undefined" && window.matchMedia !== undefined
  && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** What applies now: the setting, or nothing at all for a reader who asked their device for less motion. */
export function motionLevel(): MotionSetting {
  return reduced() ? "off" : setting;
}

export function setMotion(next: MotionSetting): void {
  setting = next;
  if (typeof document !== "undefined") document.documentElement?.setAttribute("data-motion", next);
}

/** One special moment at a time, with a pause after it. */
export class SpecialGate {
  private readonly now: () => number;
  private free = 0;

  constructor(now: () => number = () => performance.now()) {
    this.now = now;
  }

  /** Whether one that lasts `ms` may start now; if so, it counts as started. */
  take(ms: number): boolean {
    const at = this.now();
    if (at < this.free) return false;
    this.free = at + ms + MS.cooldown;
    return true;
  }
}

/** Draws the change at once, and only then shows it moving: an animation never holds anything back. */
export function animatedFlush<T>(flush: () => void, snapshot: () => T, play: (before: T) => void): void {
  let before: T | null = null;
  try {
    if (motionLevel() !== "off") before = snapshot();
  } finally {
    // also when looking at the page failed: Preact asks only once, so a redraw left out here would be the last
    flush();
  }
  if (before !== null) play(before);
}

// ---- paint ------------------------------------------------------------------

export interface Drop {
  readonly x: number;
  readonly y: number;
  readonly r: number;
}

const fixed = (value: number): string => value.toFixed(1);

/** A closed, rounded blob around 0,0 with a ragged edge. */
function blob(random: () => number, points: number, least: number, more: number): string {
  const at = Array.from({ length: points }, (_, index) => {
    const angle = (index + random() * 0.6) / points * 2 * Math.PI;
    // every other point further out, so that the edge splashes instead of being round
    const radius = least + random() * more * (index % 2 === 0 ? 1 : 0.35);
    return [Math.cos(angle) * radius, Math.sin(angle) * radius] as const;
  });
  const mid = (one: number): string => {
    const [x1, y1] = at[one % points]!;
    const [x2, y2] = at[(one + 1) % points]!;
    return `${fixed((x1 + x2) / 2)} ${fixed((y1 + y2) / 2)}`;
  };
  return `M${mid(points - 1)}${at.map(([x, y], index) => `Q${fixed(x)} ${fixed(y)} ${mid(index)}`).join("")}Z`;
}

/** A thrown tongue of paint: wide at the pool, thin in the neck, round at its end. */
function finger(angle: number, reach: number, r: number): string {
  const [ux, uy] = [Math.cos(angle), Math.sin(angle)];
  const at = (along: number, across: number): string => `${fixed(ux * along - uy * across)} `
    + `${fixed(uy * along + ux * across)}`;
  return `M${at(8, 9)}Q${at(reach * 0.55, r * 0.15)} ${at(reach, r)}`
    + `A${fixed(r)} ${fixed(r)} 0 0 0 ${at(reach, -r)}Q${at(reach * 0.55, -r * 0.15)} ${at(8, -9)}Z`;
}

/** A splat's parts: the pool in the middle, its thin outer edge, the tongues and the drops thrown from it. */
export function splatShapes(random: () => number = Math.random): { pool: string; wash: string;
  fingers: string[]; drops: Drop[] } {
  const turn = random() * 2 * Math.PI;
  const fingers = Array.from({ length: 5 }, (_, index) => finger(turn + (index + random() * 0.7) / 5 * 2 * Math.PI,
    34 + random() * 30, 2.5 + random() * 3.5));
  const drops = Array.from({ length: 13 }, (_, index) => {
    const angle = turn + (index + random()) / 13 * 2 * Math.PI;
    const far = random();
    const distance = 44 + far * 48;
    return {
      x: Math.cos(angle) * distance,
      y: Math.sin(angle) * distance * 0.8,
      r: 1.2 + (1 - far) * 2.5 + (index % 4 === 0 ? random() * 4 : 0),
    };
  });
  return { pool: blob(random, 18, 19, 19), wash: blob(random, 16, 30, 22), fingers, drops };
}

export interface Streak {
  readonly path: string;
  readonly width: number;
  readonly delay: number;
  readonly opacity: number;
}

/** A brush pulled to the right over `length` and about 30 high: a dense middle, thin ragged bristles around. */
export function smearShapes(length: number, random: () => number = Math.random): Streak[] {
  const stroke = (y: number, from: number, to: number, width: number, opacity: number): Streak => {
    const bend = (random() - 0.5) * 5;
    return {
      path: `M${fixed(from)} ${fixed(y)}Q${fixed((from + to) / 2)} ${fixed(y - 4 + bend)} ${fixed(to)} `
        + `${fixed(y - 2 + bend * 0.5)}`,
      width,
      delay: random() * 70,
      opacity,
    };
  };
  const body = Array.from({ length: 4 }, (_, index) => stroke(-6 + index * 4.5 + random() * 2,
    6 + random() * 8, length * (0.55 + random() * 0.2), 8 + random() * 4, 0.8));
  const bristles = Array.from({ length: 11 }, (_, index) => stroke(-13 + index * 2.7 + random() * 1.5,
    random() * length * 0.18, length * (0.62 + random() * 0.38), 0.8 + random() * 2, 0.5 + random() * 0.5));
  return [...body, ...bristles];
}

const SVG = "http://www.w3.org/2000/svg";

function svgPart(name: string, attributes: Readonly<Record<string, string | number>>): SVGElement {
  const part = document.createElementNS(SVG, name) as SVGElement;
  for (const [key, value] of Object.entries(attributes)) part.setAttribute(key, String(value));
  return part;
}

function run(element: Element, frames: Keyframe[], timing: KeyframeAnimationOptions): Animation {
  return element.animate(frames, { easing: EASE, fill: "backwards", ...timing, id: "motion" });
}

/** A layer over the whole window that takes no press and is read to nobody, gone when `ms` are over. */
function layer(kind: "paint" | "ghost" | "over", ms: number): HTMLDivElement {
  const box = document.createElement("div");
  box.className = `motion-layer motion-layer--${kind}`;
  box.setAttribute("aria-hidden", "true");
  box.inert = true;
  document.body.append(box);
  // over the bubbles, which are in the browser's top layer or high in the page
  if (kind === "over" && typeof box.showPopover === "function") {
    box.popover = "manual";
    box.showPopover();
  }
  setTimeout(() => box.remove(), ms + 40);
  return box;
}

/** A piece of paint around a point of the window, behind the page's text. */
function paint(x: number, y: number, color: string, ms: number): SVGElement {
  const svg = svgPart("svg", { class: "motion-paint", width: 1, height: 1 });
  svg.style.left = `${x}px`;
  svg.style.top = `${y}px`;
  svg.style.color = color;
  layer("paint", ms).append(svg);
  run(svg, [{ opacity: 0.9 }, { opacity: 0.75, offset: 0.55 }, { opacity: 0 }], { duration: ms, easing: "linear",
    fill: "forwards" });
  return svg;
}

const special = new SpecialGate();

/** A splat of paint at a point: a question answered, a step finished. */
export function splat(x: number, y: number, color: string, size = 1): void {
  if (motionLevel() !== "on" || !special.take(MS.splat)) return;
  const svg = paint(x, y, color, MS.splat);
  svg.style.scale = String(size);
  const { pool, wash, fingers, drops } = splatShapes();
  const middle = svgPart("g", { fill: "currentColor" });
  middle.append(svgPart("path", { d: wash, opacity: 0.22 }), svgPart("path", { d: pool }),
    ...fingers.map((d) => svgPart("path", { d })));
  svg.append(middle);
  run(middle, [{ transform: "scale(0.25)" }, { transform: "scale(1.08)", offset: 0.7 }, { transform: "scale(1)" }],
    { duration: MS.soft });
  for (const drop of drops) {
    const flying = svgPart("circle", { cx: drop.x, cy: drop.y, r: drop.r, fill: "currentColor" });
    svg.append(flying);
    run(flying, [{ transform: `translate(${-drop.x * 0.6}px, ${-drop.y * 0.6}px)`, opacity: 0 },
      { opacity: 1, offset: 0.25 }, { transform: "translate(0, 0)", opacity: 1 }], { duration: MS.soft + 70 });
  }
}

/** By a block's far end, where its first line leaves room; smaller where the page is narrow. */
function splatBy(box: DOMRect, color: string): void {
  const narrow = window.innerWidth < 700;
  splat(box.right - (narrow ? 56 : 90), box.top + (narrow ? 10 : 28), color, narrow ? 0.7 : 1);
}

/** A smear from a point to the right: another project is being looked at. */
export function smear(x: number, y: number, length: number, color: string): void {
  if (motionLevel() !== "on" || !special.take(MS.smear)) return;
  const svg = paint(x, y, color, MS.smear);
  for (const streak of smearShapes(length)) {
    const line = svgPart("path", { d: streak.path, fill: "none", stroke: "currentColor", opacity: streak.opacity,
      "stroke-width": streak.width, "stroke-linecap": "round" });
    svg.append(line);
    run(line, [{ transform: "scaleX(0.02)" }, { transform: "scaleX(1)" }],
      { duration: MS.soft + 40, delay: streak.delay });
  }
}

/** The page takes a new project colour as a ring spreading from where it was picked. */
export function wave(x: number, y: number, color: string): void {
  if (motionLevel() === "off") return;
  recolor(MS.wave);
  const ring = document.createElement("div");
  ring.className = "motion-wave";
  ring.style.left = `${x}px`;
  ring.style.top = `${y}px`;
  ring.style.setProperty("--wave", color);
  layer("paint", MS.wave).append(ring);
  const reach = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y)) / 100;
  run(ring, [{ transform: "scale(0.2)", opacity: 0.55 }, { transform: `scale(${reach.toFixed(2)})`, opacity: 0 }],
    { duration: MS.wave, fill: "forwards" });
}

/** Where the pointer last was pressed or let go, and whether it is still down (a drag). */
const pointer = { x: 0, y: 0, down: false };
let waiting: string | null = null;
let waveTimer: ReturnType<typeof setTimeout> | undefined;

/** A project's colour changed: the wave starts once it has settled, so a drag makes one and not many. */
export function recolored(color: string): void {
  if (motionLevel() === "off" || typeof document === "undefined") return;
  waiting = color;
  clearTimeout(waveTimer);
  if (!pointer.down) waveTimer = setTimeout(settledColor, 120);
}

function settledColor(): void {
  const color = waiting;
  waiting = null;
  if (color === null || pointer.down) return;
  if (pointer.x === 0 && pointer.y === 0) wave(window.innerWidth / 2, window.innerHeight / 3, color);
  else wave(pointer.x, pointer.y, color);
}

function onPointer(event: PointerEvent): void {
  pointer.x = event.clientX;
  pointer.y = event.clientY;
  pointer.down = event.type === "pointerdown";
  if (!pointer.down && waiting !== null) {
    clearTimeout(waveTimer);
    waveTimer = setTimeout(settledColor, 40);
  }
}

let recoloring: ReturnType<typeof setTimeout> | undefined;

/** For a moment colours fade into their new values instead of jumping (a new look, a new project colour). */
export function recolor(ms: number = MS.soft): void {
  if (motionLevel() === "off" || typeof document === "undefined") return;
  const root = document.documentElement;
  if (root?.classList === undefined) return;
  root.classList.add("motion-recolor");
  clearTimeout(recoloring);
  recoloring = setTimeout(() => root.classList.remove("motion-recolor"), ms + 40);
}

// ---- a tooltip's paint (D-459) ------------------------------------------------

interface TipBox {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

const middleOf = (box: TipBox): readonly [number, number] => [box.left + box.width / 2, box.top + box.height / 2];

const nearest = (value: number, least: number, most: number): number => Math.max(least, Math.min(value, most));

/** A drop of paint pulled from the coloured part to the bubble's near edge, and gone into it. */
function strand(from: TipBox, to: TipBox, color: string): void {
  const [fx, fy] = middleOf(from);
  const start = [nearest(to.left + to.width / 2, from.left, from.left + from.width), fy] as const;
  const end = [nearest(start[0], to.left + 10, to.left + to.width - 10),
    fy < to.top + to.height / 2 ? to.top + 3 : to.top + to.height - 3] as const;
  const length = Math.hypot(end[0] - start[0], end[1] - start[1]);
  const drop = document.createElement("div");
  drop.className = "motion-strand";
  drop.style.setProperty("--drop", color);
  Object.assign(drop.style, { left: `${start[0] - 7}px`, top: `${start[1] - 7}px`,
    width: `${Math.round(length) + 14}px` });
  layer("over", MS.flow).append(drop);
  const turn = `rotate(${Math.atan2(end[1] - start[1], end[0] - start[0]).toFixed(3)}rad)`;
  run(drop, [{ transform: `${turn} scale(${(14 / (length + 14)).toFixed(3)}, 0.6)`, opacity: 1 },
    { transform: `${turn} scale(1, 0.75)`, opacity: 0.85, offset: 0.45 },
    { transform: `translate(${end[0] - start[0]}px, ${end[1] - start[1]}px) ${turn} `
      + `scale(${(20 / (length + 14)).toFixed(3)}, 1)`, opacity: 0 }], { duration: MS.flow, fill: "forwards" });
}

/** The bubble spreads out of the coloured part of what it explains. Its words are there from the first
 * frame; only how much of them is uncovered grows, and fast. */
export function tipFlowOut(bubble: HTMLElement, box: TipBox, color: string, from: TipBox): void {
  if (motionLevel() === "off" || typeof bubble.animate !== "function") return;
  const [fx, fy] = middleOf(from);
  const x = Math.round(nearest(fx - box.left, 8, box.width - 8));
  const y = Math.round(fy < box.top + box.height / 2 ? 0 : box.height);
  const reach = Math.ceil(Math.hypot(Math.max(x, box.width - x), box.height)) + 40;
  run(bubble, [{ clipPath: `circle(12px at ${x}px ${y}px)` }, { clipPath: `circle(${reach}px at ${x}px ${y}px)` }],
    { duration: MS.flow, fill: "none" });
  strand(from, box, color);
}

/** The bubble flows from where the last one stood to its own place, taking its new colour on the way. */
export function tipFlowOver(bubble: HTMLElement, box: TipBox, color: string,
  last: { readonly box: TipBox; readonly color: string }): void {
  if (motionLevel() === "off" || typeof bubble.animate !== "function") return;
  const [x, y] = middleOf(last.box);
  const [toX, toY] = middleOf(box);
  // the individual properties add to the bubble's own transform
  run(bubble, [{ translate: `${x - toX}px ${y - toY}px`, scale: "0.92", "--tip": last.color },
    { translate: "0px 0px", scale: "1", "--tip": color }], { duration: MS.flow, fill: "none" });
}

/** The one pop that is running: letting go happens often, so there is never more than this small one. */
let popping: HTMLElement | null = null;

/** A tooltip that was let go or shaken: its empty skin wobbles, pops like a soap bubble and splatters into
 * nothing. The words are gone at once. Nothing under "calm". */
export function tipPop(box: TipBox, color: string): void {
  if (motionLevel() !== "on" || typeof document === "undefined") return;
  popping?.remove();
  popping = layer("over", MS.pop);
  const skin = document.createElement("div");
  skin.className = "motion-skin";
  skin.style.setProperty("--drop", color);
  Object.assign(skin.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`,
    height: `${box.height}px` });
  popping.append(skin);
  const shape = (x: number, y: number): string => `scale(${x}, ${y})`;
  run(skin, [{ transform: shape(1, 1), opacity: 1 }, { transform: shape(1.05, 0.9), offset: 0.14 },
    { transform: shape(0.95, 1.08), offset: 0.28 }, { transform: shape(1.04, 0.96), offset: 0.42 },
    { transform: shape(1.1, 1.14), opacity: 0.7, offset: 0.55 }, { transform: shape(1.16, 1.22), opacity: 0 }],
  { duration: MS.pop, easing: "linear", fill: "forwards" });
  const [x, y] = middleOf(box);
  const svg = svgPart("svg", { class: "motion-paint", width: 1, height: 1 });
  Object.assign(svg.style, { left: `${x}px`, top: `${y}px`, color });
  popping.append(svg);
  for (let index = 0; index < 10; index += 1) {
    const angle = (index + Math.random() * 0.6) / 10 * 2 * Math.PI;
    const [cx, cy] = [Math.cos(angle) * box.width / 2, Math.sin(angle) * box.height / 2];
    const far = 10 + Math.random() * 18;
    const drop = svgPart("circle", { cx: 0, cy: 0, r: 1.5 + Math.random() * 2.5, fill: "currentColor", opacity: 0 });
    svg.append(drop);
    run(drop, [{ transform: `translate(${cx}px, ${cy}px)`, opacity: 1 },
      { transform: `translate(${cx + Math.cos(angle) * far}px, ${cy + Math.sin(angle) * far}px) scale(0.2)`,
        opacity: 0 }], { duration: MS.pop / 2, delay: MS.pop / 2, fill: "forwards" });
  }
}

/** The outline of a rounded box whose edge carries small waves. */
export function ripplePath(width: number, height: number, radius: number, amplitude: number, phase: number): string {
  const r = Math.min(radius, width / 2, height / 2);
  const [w, h] = [width - 2 * r, height - 2 * r];
  const arc = Math.PI / 2 * r;
  // the four sides and corners, as a walk along the edge: position and the way out of the box
  const parts: readonly (readonly [number, (at: number) => readonly [number, number, number, number]])[] = [
    [w, (at) => [r + at, 0, 0, -1]],
    [arc, (at) => corner(width - r, r, -Math.PI / 2 + at / r)],
    [h, (at) => [width, r + at, 1, 0]],
    [arc, (at) => corner(width - r, height - r, at / r)],
    [w, (at) => [width - r - at, height, 0, 1]],
    [arc, (at) => corner(r, height - r, Math.PI / 2 + at / r)],
    [h, (at) => [0, height - r - at, -1, 0]],
    [arc, (at) => corner(r, r, Math.PI + at / r)],
  ];
  function corner(x: number, y: number, angle: number): readonly [number, number, number, number] {
    const [c, s] = [Math.cos(angle), Math.sin(angle)];
    return [x + c * r, y + s * r, c, s];
  }
  const around = 2 * (w + h) + 4 * arc;
  // a whole number of waves, about one per 34 px, so that the ends meet
  const waves = Math.max(3, Math.round(around / 34));
  const count = waves * 6;
  const points: string[] = [];
  let part = 0;
  let before = 0;
  for (let index = 0; index < count; index += 1) {
    const at = index / count * around;
    while (part < parts.length - 1 && at - before > parts[part]![0]) before += parts[part++]![0];
    const [x, y, outX, outY] = parts[part]![1](at - before);
    const out = amplitude * Math.sin(index / 6 * 2 * Math.PI - phase);
    points.push(`${fixed(x + outX * out)} ${fixed(y + outY * out)}`);
  }
  return `M${points.join("L")}Z`;
}

const RIPPLE_PX = 2.5;
let ripple: { readonly bubble: HTMLElement; readonly svg: SVGElement; readonly path: SVGElement;
  width: number; height: number; kicked: number; frame: number } | null = null;

export function tipRippleStop(): void {
  if (ripple === null) return;
  cancelAnimationFrame(ripple.frame);
  ripple.svg.remove();
  ripple.bubble.removeAttribute("data-ripple");
  ripple = null;
}

/** The bubble is being pushed: waves run around its outline and settle once it rests. Only an outline
 * drawn behind the words moves; its size is read once. */
export function tipRipple(bubble: HTMLElement): void {
  if (motionLevel() === "off" || typeof requestAnimationFrame !== "function"
    || typeof bubble.append !== "function" || typeof document === "undefined") return;
  if (ripple?.bubble === bubble) {
    ripple.kicked = performance.now();
    return;
  }
  tipRippleStop();
  const [width, height] = [bubble.offsetWidth, bubble.offsetHeight];
  if (!(width > 0)) return;
  const svg = svgPart("svg", { class: "tip-ripple", width, height, "aria-hidden": "true" });
  const path = svgPart("path", {});
  svg.append(path);
  bubble.append(svg);
  bubble.setAttribute("data-ripple", "true");
  const state = { bubble, svg, path, width, height, kicked: performance.now(), frame: 0 };
  ripple = state;
  const draw = (time: number): void => {
    // fades out over about a quarter of a second after the last push
    const energy = Math.exp(-Math.max(0, time - state.kicked) / 90);
    if (energy < 0.06 || !bubble.isConnected) {
      tipRippleStop();
      return;
    }
    path.setAttribute("d", ripplePath(state.width, state.height, 10, RIPPLE_PX * energy, time / 45));
    state.frame = requestAnimationFrame(draw);
  };
  draw(state.kicked);
}

// ---- what a redraw changed --------------------------------------------------

/** What opens, closes, arrives or moves as one piece. Never a tooltip's own parts. */
const TRACKED = ".item, .bubble, .subtasks, .queued-list, .lineup li, .lineup, .phases, .project, .composer, "
  + ".composer > .send-state, .replies, .notices, .inbox, .projects, .past, .overview, .home-rest, .banner, "
  + ".problem, .stopped, .cp, .cp-projects, .past li";
/** More than this gone at once is another page, not something closing. */
const MOST_GHOSTS = 6;

interface Seen {
  readonly box: DOMRect;
  readonly parent: Element;
}

interface Snapshot {
  readonly view: string | null | undefined;
  readonly seen: Map<HTMLElement, Seen>;
  readonly unfinished: Set<Element>;
  readonly questions: Map<Element, string>;
}

interface Sent {
  readonly from: DOMRect;
  readonly color: string;
  readonly text: string;
}

let sent: Sent | null = null;

const colorOf = (element: Element): string => getComputedStyle(element).getPropertyValue("--edge").trim()
  || getComputedStyle(element).getPropertyValue("--accent").trim();

/** A message leaves its box: its bubble slides out of there and the colour runs from the button into it. */
export function sending(form: Element | null): void {
  if (form === null || motionLevel() === "off" || typeof form.querySelector !== "function"
    || typeof getComputedStyle !== "function") return;
  const box = form.querySelector("textarea");
  const button = form.querySelector("button[type=submit]");
  // an answer's card goes as a whole, with its own moment
  if (box === null || button === null || form.closest(".question") !== null) return;
  sent = { from: box.getBoundingClientRect(), color: colorOf(form), text: box.value.trim() };
  const at = button.getBoundingClientRect();
  const dot = document.createElement("div");
  dot.className = "motion-drop";
  dot.style.setProperty("--drop", sent.color);
  dot.style.left = `${at.left + at.width / 2}px`;
  dot.style.top = `${at.top + at.height / 2}px`;
  layer("ghost", MS.soft).append(dot);
  run(dot, [{ transform: "translate(0, 0) scale(1)", opacity: 0.9 },
    { transform: `translate(${sent.from.left + 24 - at.left - at.width / 2}px, `
      + `${sent.from.top + sent.from.height / 2 - at.top - at.height / 2}px) scale(2.2)`, opacity: 0 }],
  { duration: MS.soft, fill: "forwards" });
}

/** The page's own pieces: a ghost still fading is a copy of one, and touched it would stand there in full again. */
export function tracked(page: ParentNode = document): HTMLElement[] {
  return [...page.querySelectorAll<HTMLElement>(TRACKED)].filter((element) => element.closest(".motion-layer") === null);
}

function snapshot(): Snapshot {
  const seen = new Map<HTMLElement, Seen>();
  for (const element of tracked()) {
    if (element.parentElement !== null) {
      seen.set(element, { box: element.getBoundingClientRect(), parent: element.parentElement });
    }
  }
  return {
    view: document.querySelector("main")?.getAttribute("data-view"),
    seen,
    unfinished: new Set(document.querySelectorAll(".phase:not(.phase--done)")),
    questions: new Map([...document.querySelectorAll(".question")].map((card) => [card, colorOf(card)])),
  };
}

const onScreen = (box: DOMRect): boolean => box.bottom > -40 && box.top < window.innerHeight + 40 && box.height > 0;

/** A picture of something that is gone, fading where it stood. Its ancestors come along empty, so that the
 * same style rules reach it; it takes no press and is read to nobody. */
export function ghost(element: HTMLElement, box: DOMRect, parent: Element): void {
  const copy = element.cloneNode(true) as HTMLElement;
  for (const part of [copy, ...copy.querySelectorAll("[id], [data-tooltip-open]")]) {
    part.removeAttribute("id");
    part.removeAttribute("data-tooltip-open");
  }
  // set again through the DOM: a copied style attribute is one the CSP may refuse
  copy.style.cssText = element.style.cssText;
  Object.assign(copy.style, { position: "fixed", margin: "0", left: `${box.left}px`, top: `${box.top}px`,
    width: `${box.width}px`, height: `${box.height}px`, right: "auto", bottom: "auto", overflow: "hidden" });
  let inside: HTMLElement = copy;
  for (let at: Element | null = parent; at !== null && at !== document.body; at = at.parentElement) {
    const shell = at.cloneNode(false) as HTMLElement;
    shell.removeAttribute("id");
    shell.style.cssText = (at as HTMLElement).style.cssText;
    shell.style.display = "contents";
    shell.append(inside);
    inside = shell;
  }
  layer("ghost", MS.quick).append(inside);
  run(copy, [{ opacity: 1, transform: "none" }, { opacity: 0, transform: "scale(0.97, 0.8)" }],
    { duration: MS.quick, fill: "forwards", easing: "ease-out" });
}

/** Something about to close that no redraw tells of (a native disclosure). */
export function leaving(element: Element | null): void {
  if (element === null || motionLevel() === "off" || typeof element.getBoundingClientRect !== "function"
    || typeof (element as HTMLElement).animate !== "function" || element.parentElement === null) return;
  ghost(element as HTMLElement, element.getBoundingClientRect(), element.parentElement);
}

function arrive(element: HTMLElement): void {
  if (element.classList.contains("bubble--you") && sent !== null) {
    const to = element.getBoundingClientRect();
    const dx = Math.max(-80, Math.min(80, sent.from.left - to.left));
    const dy = Math.max(-90, Math.min(90, sent.from.top - to.top));
    run(element, [{ transform: `translate(${dx}px, ${dy}px) scale(0.92)`, opacity: 0.3 },
      { transform: "none", opacity: 1 }], { duration: MS.soft });
    sent = null;
  } else {
    run(element, [{ transform: "translateY(8px)", opacity: 0 }, { transform: "none", opacity: 1 }],
      { duration: MS.soft });
  }
  if (element.matches(".bubble, .subtasks, .queued-list")) {
    const color = colorOf(element);
    run(element, [{ boxShadow: `0 0 0 3px ${color}` }, { boxShadow: "0 0 0 0 transparent" }],
      { duration: MS.wave, fill: "none", easing: "ease-out" });
  }
}

/** The message just sent is only waiting to be sorted: a bubble rises out of the box and is gone. */
function riseSent(message: Sent): void {
  const bubble = document.createElement("div");
  bubble.className = "motion-sent";
  bubble.textContent = message.text;
  bubble.style.setProperty("--drop", message.color);
  Object.assign(bubble.style, { left: `${message.from.left + 8}px`, top: `${message.from.top}px`,
    maxWidth: `${message.from.width - 16}px` });
  layer("ghost", MS.wave).append(bubble);
  run(bubble, [{ transform: "none", opacity: 0.2 }, { transform: "translateY(-30px)", opacity: 1, offset: 0.4 },
    { transform: "translateY(-48px) scale(0.9)", opacity: 0 }], { duration: MS.wave, fill: "forwards" });
}

/** The page changed to another one: it comes in as a whole. */
function turnPage(): void {
  const main = document.querySelector("main");
  if (main !== null) {
    run(main, [{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }], { duration: MS.soft });
  }
}

function play(before: Snapshot): void {
  if (document.querySelector("main")?.getAttribute("data-view") !== before.view) {
    sent = null;
    turnPage();
    return;
  }
  const now = tracked();
  const entered = now.filter((element) => !before.seen.has(element));
  const left = [...before.seen.keys()].filter((element) => !element.isConnected);
  const finished = [...before.unfinished].find((phase) => phase.isConnected && phase.classList.contains("phase--done"));
  if (finished !== undefined) {
    const box = finished.getBoundingClientRect();
    // at the tile's corner, beside its name
    splat(box.right - 4, box.top + 2, colorOf(finished), 0.7);
  }
  // a message just sent may add nothing yet: it is only waiting to be sorted
  if (sent !== null && !entered.some((element) => element.matches(".thread, .bubble")
    || element.querySelector(".bubble") !== null)) {
    riseSent(sent);
    sent = null;
  }
  // nothing opened or closed: typing, hovering and dragging move nothing
  if (entered.length === 0 && left.length === 0) return;
  const answered = [...before.questions].find(([card]) => !card.isConnected);
  const spot = answered === undefined ? undefined : before.seen.get(answered[0] as HTMLElement);
  if (answered !== undefined && spot !== undefined && spot.parent.isConnected && onScreen(spot.box)) {
    splatBy(spot.box, answered[1]);
  }
  // only the outermost: what is inside comes and goes with it
  const gone = new Set<Element>(left);
  let ghosts = false;
  const outer = left.filter((element) => !gone.has(before.seen.get(element)!.parent)
    && before.seen.get(element)!.parent.isConnected);
  if (outer.length <= MOST_GHOSTS) {
    for (const element of outer) {
      const { box, parent } = before.seen.get(element)!;
      // one that only takes another's place needs no picture of the old one
      const replaced = entered.some((next) => next.parentElement === parent && next.className === element.className);
      if (replaced || !onScreen(box)) continue;
      ghost(element, box, parent);
      ghosts = true;
    }
  }
  const moved = new Map<Element, readonly [number, number]>();
  for (const element of now) {
    for (const animation of element.getAnimations()) if (animation.id === "motion") animation.cancel();
  }
  const fresh = new Set<Element>(entered);
  // all measured before any moves: a box measured inside one already moving would be off by that
  const boxes = new Map(now.map((element) => [element, element.getBoundingClientRect()]));
  for (const element of now) {
    const old = before.seen.get(element);
    if (old === undefined) continue;
    const box = boxes.get(element)!;
    const [dx, dy] = [old.box.left - box.left, old.box.top - box.top];
    moved.set(element, [dx, dy]);
    // what its ancestor already carries along is not moved twice
    let carried: readonly [number, number] = [0, 0];
    for (let at = element.parentElement; at !== null; at = at.parentElement) {
      const found = moved.get(at);
      if (found !== undefined) {
        carried = found;
        break;
      }
    }
    const [x, y] = [dx - carried[0], dy - carried[1]];
    if (Math.hypot(x, y) < 1 || !(onScreen(box) || onScreen(old.box))) continue;
    // closing up starts once what left has all but faded, so that no text lies on text
    run(element, [{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }],
      { duration: MS.move, delay: ghosts ? MS.quick - 50 : 0 });
  }
  for (const element of entered) {
    let within = false;
    for (let at = element.parentElement; at !== null && !within; at = at.parentElement) within = fresh.has(at);
    if (within || !onScreen(element.getBoundingClientRect())) continue;
    arrive(element);
  }
  sent = null;
}

// ---- moving between projects ------------------------------------------------

let lastProject: string | null = null;

/** Beside the project's name, never under it: from where its header's words end. */
function smearAt(block: Element): void {
  const title = block.querySelector("h3") ?? block;
  const head = title.parentElement ?? block;
  const words = [...(head === block ? [title] : head.children)].map((part) => {
    const range = document.createRange();
    range.selectNodeContents(part);
    return range.getBoundingClientRect();
  });
  const line = title.getBoundingClientRect();
  const from = Math.max(...words.map((box) => box.right)) + 14;
  const room = block.getBoundingClientRect().right - from;
  smear(from, line.top + line.height / 2 + 2, Math.max(90, Math.min(300, room)), colorOf(block));
}

function onProject(event: Event): void {
  if (!(event.target instanceof Element)) return;
  const block = event.target.closest(".project");
  const id = block?.getAttribute("data-project") ?? null;
  if (block === null || id === null || id === lastProject) return;
  lastProject = id;
  // after the press has done its work, so that it paints where things are then
  requestAnimationFrame(() => smearAt(block));
}

// ---- the preview's way to see them ------------------------------------------

/** The middle of the first project's block (or name) that can be seen, scrolled to if none can. */
function someProject(): Element | null {
  const blocks = [...document.querySelectorAll(".project, .cp-project, .tag--project.themed")];
  const seen = blocks.filter((block) => {
    const box = block.getBoundingClientRect();
    return box.top > 60 && box.top < window.innerHeight - 100;
  });
  const chosen = seen[Math.floor(Math.random() * seen.length)] ?? blocks[0] ?? null;
  if (chosen !== null && seen.length === 0) chosen.scrollIntoView({ block: "center" });
  return chosen;
}

export function showSplat(): void {
  const block = someProject();
  if (block === null) return;
  splatBy(block.getBoundingClientRect(), colorOf(block));
}

export function showSmear(): void {
  const block = someProject();
  if (block !== null) smearAt(block.closest(".project") ?? block);
}

/** Watches every redraw of the page. The first draw is not one, so nothing moves when the page loads. */
export function installMotion(): void {
  setMotion(setting);
  options.debounceRendering = (flush) => queueMicrotask(() => animatedFlush(flush, snapshot, play));
  for (const type of ["pointerdown", "pointerup", "pointercancel"] as const) {
    document.addEventListener(type, onPointer, true);
  }
  document.addEventListener("click", onProject, true);
  document.addEventListener("focusin", onProject, true);
}
