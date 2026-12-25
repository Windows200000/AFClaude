// The movement of the sliding switches and of the animations slider: a knob that is a drop of liquid and, in a
// switch, one colour pouring in behind it while the other drains away ahead of it. A movement is worked out as a
// whole when it starts (springs, sampled) and given to the browser as keyframes: nothing runs per frame, a
// redraw of the page leaves it alone, and a second press reads where it is and turns round from there. The
// switch itself has changed by then: only the paint is late.
import { PAINT_PACE } from "../ooze.ts";
import { motionLevel } from "../motion.ts";

/** Between two keyframes, in ms: one frame of a 120 Hz screen. */
export const STEP_MS = 1000 / 120;
const LONGEST = 120;
const MINIMAL = 24;
const ROWS = 15;
/** The empty glass between the two colours, as a share of the track's width. */
const GAP = 0.36;

/** One moment: the knob's place and speed, and how far the colour has changed (0 to 1) and how fast. */
export interface Moment {
  readonly p: number;
  readonly pv: number;
  readonly m: number;
  readonly mv: number;
}

const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));
const px = (value: number): string => `${value.toFixed(1)}px`;

/** The whole way from `from` to the knob at `target` and the colour changed. "vivid": a springy knob that runs
 * ahead and a heavier liquid that follows. "minimal": both ease over in a fifth of a second. */
export function travel(from: Moment, target: number, level: "vivid" | "minimal"): Moment[] {
  const frames = [from];
  if (level === "minimal") {
    for (let at = 1; at <= MINIMAL; at += 1) {
      const share = 1 - (1 - at / MINIMAL) ** 3;
      frames.push({ p: from.p + (target - from.p) * share, pv: 0, m: from.m + (1 - from.m) * share, mv: 0 });
    }
    return frames;
  }
  let { p, pv, m, mv } = from;
  // the switch's paint goes with its knob: the whole spring runs at the paint's pace
  const step = STEP_MS / 1000 / 4 / PAINT_PACE;
  for (let at = 1; at <= LONGEST; at += 1) {
    for (let part = 0; part < 4; part += 1) {
      pv += (13 * 13 * (target - p) - 2 * 0.56 * 13 * pv) * step;
      p += pv * step;
      mv += (10.5 * 10.5 * (1 - m) - 2 * 10.5 * mv) * step;
      m += mv * step;
    }
    frames.push({ p, pv, m, mv });
    if (Math.abs(1 - m) < 0.008 && Math.abs(target - p) < 0.006 && Math.abs(pv) < 0.08) break;
  }
  frames.push({ p: target, pv: 0, m: 1, mv: 0 });
  return frames;
}

/** Where a movement is after `ms` of it. */
export function momentAt(frames: readonly Moment[], ms: number): Moment {
  const at = clamp(ms / STEP_MS, 0, frames.length - 1);
  const one = frames[Math.floor(at)]!;
  const two = frames[Math.ceil(at)]!;
  const share = at - Math.floor(at);
  const mix = (key: keyof Moment): number => one[key] + (two[key] - one[key]) * share;
  return { p: mix("p"), pv: mix("pv"), m: mix("m"), mv: mix("mv") };
}

/** The same moment seen from the way back: what was coming is what was there before. */
export function turned(at: Moment): Moment {
  return { p: at.p, pv: at.pv, m: 1 - at.m, mv: -at.mv };
}

/** The knob as a drop: long while it is fast, flat for a moment where it runs into an end (`ends`: the places it
 * rests at, the first and last), which is its wobble. `x` in places of the knob, `sx`, `sy` its shape. */
export function knobPose(at: Moment, ends: number): { readonly x: number; readonly sx: number; readonly sy: number } {
  const over = Math.max(0, at.p - ends, -at.p);
  const long = 1 + Math.min(0.45, Math.abs(at.pv) * 0.075);
  const sx = long - Math.min(0.3, over * 2.6);
  return { x: clamp(at.p, -0.035, ends + 0.035), sx, sy: 1 / (1 + (long - 1) * 0.65) + Math.min(0.22, over * 2) };
}

/** The two colours' outlines in a track of `w` by `h`: `inside` for the one coming, `outside` for the one going.
 * `way` is +1 where the knob goes right, `time` in seconds moves the waves. The front of the coming one and the
 * back of the going one keep a gap; the going one's surface sinks as it drains. Everything hangs on the moment,
 * so the way back starts from the very same outline. */
export function liquidShapes(w: number, h: number, at: Moment, way: 1 | -1, time: number):
{ readonly inside: string; readonly outside: string } {
  // the spring's long last bit would leave a sliver of glass: both ends are reached a little early
  const m = clamp((at.m - 0.03) / 0.94, 0, 1);
  const bulge = Math.sin(Math.PI * m);
  const speed = clamp(at.mv / 3.5, -1, 1);
  const centre = -2 + m * (w + 4);
  const gap = GAP * w * bulge;
  const x = (value: number): string => px(way === 1 ? value : w - value);
  const wave = (y: number): number =>
    (Math.sin(y * 0.18 + time * 13) * 0.75 + Math.sin(y * 0.33 - time * 19) * 0.25) * h * 0.2 * bulge;
  const rows = [...Array(ROWS).keys()].map((row) => -2 + (h + 4) * row / (ROWS - 1));
  // a surface that falls while this colour is the one draining
  const surface = (sink: number, across: number): number =>
    -2 + sink * h * 0.62 * bulge + Math.sin(across * 0.17 + time * 17) * h * 0.11 * sink * bulge;
  const along = (from: number, to: number, sink: number): string[] => [...Array(ROWS).keys()].map((part) => {
    const across = from + (to - from) * part / (ROWS - 1);
    return `${x(across)} ${px(surface(sink, across))}`;
  });
  const drain = Math.max(0, speed);
  const back = Math.max(0, -speed);
  const front = (row: number): number => centre - gap / 2 + wave(rows[row]!);
  const rear = (row: number): number => centre + gap / 2 - wave(rows[row]!);
  const inTop = surface(back, centre - gap / 2);
  const inside = [...along(-4, front(0), back),
    ...rows.map((y, row) => `${x(front(row))} ${px(Math.max(y, inTop))}`),
    `${x(-4)} ${px(h + 2)}`];
  const outTop = surface(drain, centre + gap / 2);
  const outside = [...rows.map((y, row) => `${x(rear(row))} ${px(Math.max(y, outTop))}`),
    `${x(w + 4)} ${px(h + 2)}`, ...along(w + 4, rear(0), drain)];
  return { inside: `polygon(${inside.join(", ")})`, outside: `polygon(${outside.join(", ")})` };
}

// ---- on the page -------------------------------------------------------------

/** A movement under way. */
export interface Running {
  readonly frames: readonly Moment[];
  readonly animations: readonly Animation[];
}

/** Where `running` is now, or null once it has ended. */
export function nowIn(running: Running | undefined): Moment | null {
  const first = running?.animations[0];
  if (running === undefined || first === undefined || first.playState === "finished" || first.playState === "idle") {
    return null;
  }
  return momentAt(running.frames, Number(first.currentTime ?? 0));
}

const timing = (frames: readonly Moment[]): KeyframeAnimationOptions =>
  ({ duration: (frames.length - 1) * STEP_MS, id: "slide" });

/** The keyframes of the knob; `go` the pixels from one place to the next, `ends` the last place. */
function knobFrames(frames: readonly Moment[], go: number, ends: number, level: "vivid" | "minimal",
  pressed: number, soft = 1): Keyframe[] {
  return frames.map((at, index) => {
    const full = level === "vivid" ? knobPose(at, ends) : { x: at.p, sx: 1, sy: 1 };
    // a wide knob gives less of its shape, or it would leave the track
    const pose = { x: full.x, sx: 1 + (full.sx - 1) * soft, sy: 1 + (full.sy - 1) * soft };
    // the swell of the press goes over into the drop
    const swell = 1 + (pressed - 1) * Math.max(0, 1 - index / 10);
    return { translate: `${px(pose.x * go)} 0px`,
      scale: `${(pose.sx * swell).toFixed(3)} ${(pose.sy * swell).toFixed(3)}` };
  });
}

const swollen = (knob: Element): number =>
  typeof getComputedStyle === "function" ? parseFloat(getComputedStyle(knob).scale) || 1 : 1;

/** Starts the knob alone from where it is to the place `target`, one of `ends` + 1 places `go` pixels apart. */
export function slideKnob(knob: HTMLElement, running: Running | undefined, from: number, target: number,
  go: number, ends: number): Running | undefined {
  const level = motionLevel();
  const current = nowIn(running);
  const at = current ?? { p: from, pv: 0, m: 0, mv: 0 };
  const pressed = current === null ? swollen(knob) : 1;
  for (const animation of running?.animations ?? []) animation.cancel();
  if (level === "off" || typeof knob.animate !== "function") return undefined;
  const frames = travel({ ...at, m: 0, mv: 0 }, target, level);
  return { frames, animations: [knob.animate(knobFrames(frames, go, ends, level, pressed, 0.4), timing(frames))] };
}

const filling = new WeakMap<Element, Running & { readonly before: string }>();

/** The track of the animations slider has just been redrawn from the value `before`: the new value's colour
 * (`.ms-paint`) pours in as the knob goes `way`, the old one (`.ms-old`) drains ahead of it. */
export function slideFill(track: HTMLElement, before: string, way: 1 | -1): void {
  if (typeof track.animate !== "function") return;
  const level = motionLevel();
  const coming = track.querySelector<HTMLElement>(".ms-paint");
  const going = track.querySelector<HTMLElement>(".ms-old");
  const running = filling.get(track);
  const current = nowIn(running);
  for (const animation of running?.animations ?? []) animation.cancel();
  filling.delete(track);
  if (level === "off" || coming === null || going === null) return;
  const back = current !== null && running!.before === track.getAttribute("data-value");
  going.setAttribute("data-value", before);
  const frames = travel(back ? turned(current) : { p: 0, pv: 0, m: 0, mv: 0 }, 0, level);
  const options = timing(frames);
  const start = performance.now() / 1000;
  const shapes = frames.map((at, index) =>
    liquidShapes(track.clientWidth, track.clientHeight, at, way, start + index * STEP_MS / 1000));
  const animations = level === "minimal" ? [
    coming.animate(frames.map((at) => ({ opacity: clamp(at.m, 0, 1) })), options),
    going.animate(frames.map((at) => ({ visibility: "visible", opacity: 1 - clamp(at.m, 0, 1) })), options),
  ] : [
    coming.animate(shapes.map((shape) => ({ clipPath: shape.inside })), options),
    going.animate(shapes.map((shape) => ({ clipPath: shape.outside, visibility: "visible" })), options),
  ];
  filling.set(track, { frames, animations, before });
}

/** What a switch showed: its colour and the knob's side. */
export interface Look {
  readonly level: string;
  readonly side: "left" | "right";
}

interface Sliding extends Running {
  readonly before: Look;
  readonly way: 1 | -1;
}

const sliding = new WeakMap<Element, Sliding>();

/** The switch in `track` has just been redrawn from `before` to `now`. */
export function slideSwitch(track: HTMLElement, before: Look, now: Look): void {
  // a page without movement (a test's) has nothing to move
  if (typeof track.animate !== "function") return;
  const running = sliding.get(track);
  const level = motionLevel();
  const knob = track.querySelector<HTMLElement>(".sw-knob");
  const coming = track.querySelector<HTMLElement>(".sw-liquid");
  const going = track.querySelector<HTMLElement>(".sw-old");
  const glass = track.querySelector<HTMLElement>(".sw-glass");
  const current = nowIn(running);
  // a drop on its way has its own shape; only one at rest carries the press's swell into the movement
  const pressed = knob === null || current !== null ? 1 : swollen(knob);
  for (const animation of running?.animations ?? []) animation.cancel();
  sliding.delete(track);
  if (level === "off" || knob === null || coming === null || going === null || glass === null) return;
  const target = now.side === "right" ? 1 : 0;
  // back to what is still draining: the same liquids, the other way
  const back = current !== null && running!.before.level === now.level && running!.before.side === now.side;
  const way = back ? (running!.way === 1 ? -1 : 1)
    // a change that leaves the knob (a problem) pours from the knob's side
    : (before.side === now.side ? (target === 1 ? -1 : 1) : (target === 1 ? 1 : -1));
  const rest = before.side === "right" ? 1 : 0;
  const from: Moment = current === null ? { p: rest, pv: 0, m: 0, mv: 0 }
    : back ? turned(current) : { p: current.p, pv: current.pv, m: 0, mv: 0 };
  const frames = travel(from, target, level);
  const start = performance.now() / 1000;
  const go = track.clientWidth - knob.offsetWidth - 2 * knob.offsetLeft;
  const options = timing(frames);
  const animations = [knob.animate(knobFrames(frames, go, 1, level, pressed), options)];
  if (level === "minimal") {
    animations.push(
      coming.animate(frames.map((at) => ({ opacity: clamp(at.m, 0, 1) })), options),
      going.animate(frames.map(() => ({ visibility: "visible" })), options),
    );
  } else {
    const shapes = frames.map((at, index) =>
      liquidShapes(track.clientWidth, track.clientHeight, at, way, start + index * STEP_MS / 1000));
    animations.push(
      coming.animate(shapes.map((shape) => ({ clipPath: shape.inside })), options),
      going.animate(shapes.map((shape) => ({ clipPath: shape.outside, visibility: "visible" })), options),
      glass.animate(frames.map(() => ({ visibility: "visible" })), options),
    );
  }
  sliding.set(track, { frames, animations, before, way });
}
