// All movement of the dashboard (D-459): short, soft everyday motion, and now and then a splat or a smear of
// paint in a project's colour. CSS for what a style rule can say (presses, first show), the Web Animations
// API for the rest; a library would add nothing to these two. Only transforms, opacity and paint are
// animated, nothing loops, and nothing waits for an animation: the page is changed first and the movement
// shows what changed. `installMotion()` is called by the two browser entry points alone.
import { options } from "preact";
import { pour, type Pour } from "./components/liquid.ts";
import { keepMotion, motionFor, showMotion, storedMotion, type MotionSetting } from "./theme.ts";

/** The durations, in milliseconds; styles.css has the same ones as `--m-*`. */
export const MS = {
  press: 120, quick: 160, move: 200, soft: 240,
  wave: 600, smear: 620, splat: 720, cooldown: 2500, flow: 180, pop: 460,
} as const;
const EASE = "cubic-bezier(0.2, 0.8, 0.25, 1)";

export type { MotionSetting };

/** The reader's choice; null while they have made none. */
let setting: MotionSetting | null = null;

/** What applies now. The one place that says it: the scripts ask here, the style sheet reads the attribute. */
export function motionLevel(): MotionSetting {
  return motionFor(setting);
}

export function setMotion(next: MotionSetting | null): void {
  setting = next;
  if (typeof document !== "undefined") showMotion(motionLevel());
}

/** The reader's own choice, kept in this browser. */
export function chooseMotion(next: MotionSetting): void {
  setMotion(next);
  keepMotion(next);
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
  if (motionLevel() !== "vivid" || !special.take(MS.splat)) return;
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
  if (motionLevel() !== "vivid" || !special.take(MS.smear)) return;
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

/** The bubble comes out of the coloured part of what it explains, or over from the one before: as liquid
 * (liquid.ts). Under "minimal" it only fades in. */
export function tipFlowOut(bubble: HTMLElement, from: Pour["from"], ms?: number): void {
  const level = motionLevel();
  if (level === "off" || typeof bubble.animate !== "function") return;
  if (level === "minimal") run(bubble, [{ opacity: 0 }, { opacity: 1 }], { duration: MS.quick, fill: "none" });
  else pour({ bubble, from, ...(ms === undefined ? {} : { ms }) });
}

/** The bubble takes its new colour on the way from the last one (its movement is the drop's, lens.ts). */
export function tipRecolor(bubble: HTMLElement, color: string, last: string): void {
  if (motionLevel() === "off" || typeof bubble.animate !== "function") return;
  run(bubble, [{ "--tip": last }, { "--tip": color }], { duration: MS.flow, fill: "none" });
}

/** The pop that is running: there is never more than one. */
let popping: HTMLElement | null = null;

/** Where a thrown drop is after a share of its flight: out from the edge, pulled down a little. */
export function flight(x: number, y: number, angle: number, speed: number, share: number): readonly [number, number] {
  return [x + Math.cos(angle) * speed * share, y + Math.sin(angle) * speed * share + 46 * share * share];
}

/** The empty skin of a bubble or of the magnifier, where it stood. */
function skinOf(box: TipBox, color: string, radius: number, into: HTMLElement): HTMLElement {
  const skin = document.createElement("div");
  skin.className = "motion-skin";
  skin.style.setProperty("--drop", color);
  Object.assign(skin.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`,
    height: `${box.height}px`, borderRadius: `${radius}px` });
  into.append(skin);
  return skin;
}

/** The point of a box's edge that way from its middle: what is thrown leaves from the shape's own outline. */
export function onEdge(width: number, height: number, angle: number): readonly [number, number] {
  const [x, y] = [Math.cos(angle), Math.sin(angle)];
  const far = Math.min(width / 2 / Math.abs(x), height / 2 / Math.abs(y));
  return [x * far, y * far];
}

/** A skin of paint swells, tears, and flies apart: drops of many sizes from all round its edge, a few leaving
 * small splats. `big`: a burst from shaking. */
function popOne(box: TipBox, color: string, big: boolean, radius: number, into: HTMLElement): void {
  const skin = skinOf(box, color, radius, into);
  // the last swell, then it is gone at once
  run(skin, [{ transform: "scale(1)", opacity: 1 }, { transform: "scale(1.14, 1.22)", opacity: 1, offset: 0.98 },
    { transform: "scale(1.14, 1.22)", opacity: 0 }], { duration: 62, fill: "forwards", easing: "ease-in" });
  const [x, y] = middleOf(box);
  const svg = svgPart("svg", { class: "motion-paint", width: 1, height: 1 });
  Object.assign(svg.style, { left: `${x}px`, top: `${y}px`, color });
  into.append(svg);
  const count = big ? 28 : 16;
  for (let index = 0; index < count; index += 1) {
    const angle = (index + Math.random() * 0.8) / count * 2 * Math.PI;
    const [cx, cy] = onEdge(box.width, box.height, angle);
    const speed = (big ? 46 : 30) + Math.random() * (big ? 70 : 40);
    const r = index % 5 === 0 ? 5 + Math.random() * 4 : 2 + Math.random() * 3;
    const drop = svgPart("circle", { cx: 0, cy: 0, r, fill: "currentColor", opacity: 0 });
    svg.append(drop);
    const at = (share: number): string => {
      const [px, py] = flight(cx, cy, angle, speed, share);
      return `translate(${fixed(px)}px, ${fixed(py)}px)`;
    };
    run(drop, [{ transform: at(0), opacity: 1 }, { transform: at(0.45), opacity: 1 },
      { transform: at(0.75), opacity: 0.85 }, { transform: `${at(1)} scale(0.3)`, opacity: 0 }],
    { duration: MS.pop - 60, delay: 60, fill: "forwards", easing: "cubic-bezier(0.1, 0.7, 0.4, 1)" });
    if (index % (big ? 5 : 7) !== 2) continue;
    // where one lands it leaves a little splat
    const [sx, sy] = flight(cx, cy, angle, speed * 1.1, 0.8);
    const splatter = svgPart("path", { d: blob(Math.random, 9, r * 0.9, r * 1.6), fill: "currentColor", opacity: 0 });
    svg.append(splatter);
    const there = `translate(${fixed(sx)}px, ${fixed(sy)}px)`;
    run(splatter, [{ transform: `${there} scale(0.4)`, opacity: 0.8 },
      { transform: `${there} scale(1.1)`, opacity: 0.6, offset: 0.4 }, { transform: `${there} scale(1.1)`, opacity: 0 }],
    { duration: MS.pop * 0.6, delay: MS.pop * 0.4, fill: "forwards" });
  }
}

/** A tooltip that was let go or shaken pops, with its magnifier; the words are gone at once. Vivid only. */
export function tipPop(box: TipBox, color: string, big: boolean, glass: TipBox | null): void {
  if (motionLevel() !== "vivid" || typeof document === "undefined") return;
  popping?.remove();
  const into = popping = layer("over", MS.pop);
  popOne(box, color, big, 10, into);
  if (glass !== null) popOne(glass, color, big, 24, into);
}

/** "minimal": a bubble that goes at once is seen fading where it stood, as a copy of it (D-628). */
export function tipFade(bubble: HTMLElement, box: TipBox): void {
  if (motionLevel() !== "minimal" || typeof bubble.cloneNode !== "function" || typeof document === "undefined") return;
  const copy = bubble.cloneNode(true) as HTMLElement;
  for (const name of ["id", "popover", "data-held", "data-float", "data-pop", "data-gone", "data-pouring"]) {
    copy.removeAttribute(name);
  }
  copy.setAttribute("data-ghost", "true");
  // set again through the DOM: a copied style attribute is one the CSP may refuse
  copy.style.cssText = bubble.style.cssText;
  Object.assign(copy.style, { position: "fixed", margin: "0", translate: "none", transform: "none", right: "auto",
    bottom: "auto", left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px` });
  popping?.remove();
  (popping = layer("over", MS.quick)).append(copy);
  run(copy, [{ opacity: 1 }, { opacity: 0 }], { duration: MS.quick, fill: "forwards" });
}

// ---- the animations slider ---------------------------------------------------

/** The slider arrives at "vivid": a few small drops of its colour come off where the knob lands, on the side it
 * was thrown to. `from` and `to` are the knob's middle before and after; the longer the way, the further. */
export function droplets(from: readonly [number, number], to: readonly [number, number], color: string): void {
  if (motionLevel() !== "vivid" || typeof document === "undefined") return;
  const way = to[0] - from[0];
  const into = layer("over", MS.splat);
  const svg = svgPart("svg", { class: "motion-paint", width: 1, height: 1 });
  Object.assign(svg.style, { left: `${to[0]}px`, top: `${to[1]}px` });
  into.append(svg);
  for (let index = 0; index < 5; index += 1) {
    const angle = (index / 4 - 0.5) * Math.PI * 1.1 + (way < 0 ? Math.PI : 0);
    const speed = 16 + Math.random() * 10 + Math.abs(way) / 12;
    const drop = svgPart("circle", { cx: 0, cy: 0, r: 1.8 + Math.random() * 1.6, fill: color, opacity: 0 });
    svg.append(drop);
    const at = (share: number): string => {
      const [x, y] = flight(Math.cos(angle) * 14, Math.sin(angle) * 14, angle, speed, share);
      return `translate(${fixed(x)}px, ${fixed(y)}px)`;
    };
    run(drop, [{ transform: at(0), opacity: 1 }, { transform: at(0.6), opacity: 1 },
      { transform: `${at(1)} scale(0.3)`, opacity: 0 }],
    { duration: 380, delay: 200, fill: "forwards", easing: "cubic-bezier(0.1, 0.7, 0.4, 1)" });
  }
}

// ---- what a redraw changed --------------------------------------------------

/** What opens, closes, arrives or moves as one piece. Never a tooltip's own parts. */
const TRACKED = ".item, .bubble, .subtasks, .queued-list, .lineup li, .lineup, .phases, .project, .composer, "
  + ".composer > .send-state, .replies, .notices, .inbox, .projects, .past, .overview, .home-rest, .banner, "
  + ".problem, .stopped, .cp, .cp-projects, .past li, .gs-row, .gs-panel, .gs-door, .hr-amount";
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
  // minimal: the new bubble only fades in
  if (motionLevel() === "minimal") return;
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

/** A suggested answer was pressed: its bubble comes out of that button, in its colour. */
export function choosing(button: Element): void {
  if (motionLevel() !== "vivid" || typeof getComputedStyle !== "function") return;
  sent = { from: button.getBoundingClientRect(), color: colorOf(button), text: button.textContent ?? "" };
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
  const shrunk = motionLevel() === "vivid" ? "scale(0.97, 0.8)" : "none";
  run(copy, [{ opacity: 1, transform: "none" }, { opacity: 0, transform: shrunk }],
    { duration: MS.quick, fill: "forwards", easing: "ease-out" });
}

/** Something about to close that no redraw tells of (a native disclosure). */
export function leaving(element: Element | null): void {
  if (element === null || motionLevel() === "off" || typeof element.getBoundingClientRect !== "function"
    || typeof (element as HTMLElement).animate !== "function" || element.parentElement === null) return;
  ghost(element as HTMLElement, element.getBoundingClientRect(), element.parentElement);
}

function arrive(element: HTMLElement): void {
  if (motionLevel() === "minimal") {
    run(element, [{ opacity: 0 }, { opacity: 1 }], { duration: MS.quick });
  } else if (element.classList.contains("bubble--you") && sent !== null) {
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
  if (motionLevel() === "vivid" && element.matches(".bubble, .subtasks, .queued-list")) {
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

/** Whether another shows what left this redraw and closes the room itself (leave.ts, D-551). */
let taken: () => boolean = () => false;
export function yieldTo(check: () => boolean): void {
  taken = check;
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
  if (finished !== undefined && motionLevel() === "vivid") {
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
  // nothing opened or closed: typing, hovering and dragging move nothing. A part put away is shown leaving
  // by leave.ts, which moves the rest along with its paint.
  if ((entered.length === 0 && left.length === 0) || taken()) {
    sent = null;
    return;
  }
  const answered = [...before.questions].find(([card]) => !card.isConnected);
  const spot = answered === undefined ? undefined : before.seen.get(answered[0] as HTMLElement);
  if (motionLevel() === "vivid" && answered !== undefined && spot !== undefined && spot.parent.isConnected
    && onScreen(spot.box)) {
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
  if (block === null || id === null || id === lastProject || motionLevel() !== "vivid") return;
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
  setMotion(storedMotion());
  // the device's setting decides while the reader has chosen nothing
  window.matchMedia?.("(prefers-reduced-motion: reduce)").addEventListener?.("change", () => setMotion(setting));
  options.debounceRendering = (flush) => queueMicrotask(() => animatedFlush(flush, snapshot, play));
  document.addEventListener("click", onProject, true);
  document.addEventListener("focusin", onProject, true);
}
