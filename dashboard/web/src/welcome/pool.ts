// The paint behind the screens before the app (D-475): drops of liquid in several colours that drift, run
// into each other and give way to the finger. One canvas for the whole stay, so one step flows into the
// next: the outline where the drops' field passes a level (marching squares), filled, then coloured by each
// drop's own glow. It never takes a press and nothing waits for it. Vivid moves; minimal and off stand still.
// It stops when nothing has happened for a while and while the page is hidden.
import { paintMs } from "../ooze.ts";
import { motionLevel } from "../motion.ts";
import { inSignUp, signUp } from "./squeeze.ts";

export const PAINT = ["#7654ff", "#e0479e", "#ff7a3d", "#14b8a6", "#3b82f6"] as const;
/** The colour of set-up's steps; the end is the app's own. */
export const STEP_COLORS = ["#3b82f6", "#e0479e", "#ff7a3d"] as const;
export const APP_PAINT = "#7654ff";

/** A drop counts as far as twice its radius; alone its outline is at exactly the radius. */
export const LEVEL = 0.5625;
const IDLE_MS = 25_000;
const CELL = 7;

export interface Blob {
  x: number;
  y: number;
  vx: number;
  vy: number;
  r: number;
  /** Where it rests, as shares of the window, and its size as a share of the smaller side. */
  readonly hx: number;
  readonly hy: number;
  readonly size: number;
  color: string;
}

/** Around the edges: the middle is the form's. */
const HOMES: readonly (readonly [number, number, number])[] = [
  [0.08, 0.07, 0.2], [0.62, 0.02, 0.17], [0.97, 0.19, 0.16], [0.02, 0.62, 0.13], [0.99, 0.7, 0.17],
  [0.18, 0.95, 0.22], [0.72, 0.98, 0.2],
  // small ones that wander off and run back into the big ones
  [0.3, 0.09, 0.07], [0.9, 0.36, 0.06], [0.1, 0.8, 0.065], [0.8, 0.86, 0.075], [0.45, 0.93, 0.06],
];

export function newBlobs(width: number, height: number): Blob[] {
  const side = Math.max(320, Math.min(width, height));
  return HOMES.map(([hx, hy, size], index) => ({ x: width * hx, y: height * hy, vx: 0, vy: 0, r: side * size,
    hx, hy, size, color: PAINT[index % PAINT.length]! }));
}

export interface Forces {
  readonly width: number;
  readonly height: number;
  /** Seconds since it began: the drift. */
  readonly time: number;
  readonly finger: { readonly x: number; readonly y: number } | null;
  /** While something is being sent: they circle the middle. */
  readonly stir: boolean;
  /** After a refusal: seconds left of shaking and draining. */
  readonly drain: number;
}

/** One frame: each drop hangs on a spring at its drifting home, and moves away from a finger. */
export function step(blobs: readonly Blob[], forces: Forces, seconds: number): void {
  const { width, height, time, finger, stir, drain } = forces;
  const side = Math.max(320, Math.min(width, height));
  blobs.forEach((blob, index) => {
    const far = side * (blob.size < 0.1 ? 0.22 : 0.09);
    let tx = width * blob.hx + Math.sin(time * 0.5 + index * 1.7) * far;
    let ty = height * blob.hy + Math.cos(time * 0.41 + index * 2.3) * far;
    if (stir) {
      const angle = time * 2.4 + index / blobs.length * 2 * Math.PI;
      tx = width / 2 + Math.cos(angle) * Math.min(width * 0.46, side * 0.75);
      ty = height * 0.45 + Math.sin(angle) * height * 0.36;
    }
    if (drain > 0) {
      ty = height * 1.02;
      tx += Math.sin(time * 38) * side * 0.12 * Math.min(1, drain);
    }
    let ax = (tx - blob.x) * 16 - blob.vx * 4.2;
    let ay = (ty - blob.y) * 16 - blob.vy * 4.2;
    if (finger !== null) {
      const dx = blob.x - finger.x;
      const dy = blob.y - finger.y;
      const far = Math.hypot(dx, dy) || 1;
      const push = Math.max(0, 1 - far / (blob.r * 2.2)) * 3200;
      ax += dx / far * push;
      ay += dy / far * push;
    }
    blob.vx += ax * seconds;
    blob.vy += ay * seconds;
    blob.x += blob.vx * seconds;
    blob.y += blob.vy * seconds;
    blob.r += (side * blob.size - blob.r) * Math.min(1, seconds * 4);
  });
}

export interface Lump {
  readonly x: number;
  readonly y: number;
  readonly r: number;
}

/** The drops' field on a grid of `cols` by `rows` points, `cell` apart. */
export function fieldOf(lumps: readonly Lump[], cols: number, rows: number, cell: number,
  into: Float32Array = new Float32Array(cols * rows)): Float32Array {
  into.fill(0);
  for (const { x, y, r } of lumps) {
    const reach = 2 * r;
    const left = Math.max(0, Math.ceil((x - reach) / cell));
    const right = Math.min(cols - 1, Math.floor((x + reach) / cell));
    const top = Math.max(0, Math.ceil((y - reach) / cell));
    const bottom = Math.min(rows - 1, Math.floor((y + reach) / cell));
    for (let row = top; row <= bottom; row += 1) {
      for (let col = left; col <= right; col += 1) {
        const share = 1 - ((col * cell - x) ** 2 + (row * cell - y) ** 2) / (reach * reach);
        if (share > 0) into[row * cols + col]! += share * share;
      }
    }
  }
  return into;
}

/** The part of the grid above `LEVEL` as polygons, one per cell it touches, all turning the same way, so
 * that one fill shows no seams. */
export function outline(field: Float32Array, cols: number, rows: number, cell: number,
  point: (x: number, y: number, first: boolean) => void, close: () => void): void {
  const value = (at: number): number => field[at]!;
  for (let row = 0; row < rows - 1; row += 1) {
    for (let col = 0; col < cols - 1; col += 1) {
      const at = row * cols + col;
      const corners = [value(at), value(at + 1), value(at + cols + 1), value(at + cols)];
      if (corners.every((corner) => corner < LEVEL)) continue;
      let first = true;
      const emit = (x: number, y: number): void => {
        point(x * cell, y * cell, first);
        first = false;
      };
      for (let side = 0; side < 4; side += 1) {
        const here = corners[side]!;
        const next = corners[(side + 1) % 4]!;
        const x = col + (side === 1 || side === 2 ? 1 : 0);
        const y = row + (side >= 2 ? 1 : 0);
        if (here >= LEVEL) emit(x, y);
        if ((here >= LEVEL) !== (next >= LEVEL)) {
          const way = (LEVEL - here) / (next - here);
          const nx = col + (side === 0 || side === 1 ? 1 : 0);
          const ny = row + (side === 1 || side === 2 ? 1 : 0);
          emit(x + (nx - x) * way, y + (ny - y) * way);
        }
      }
      close();
    }
  }
}

// ---- on the page -------------------------------------------------------------

interface Pool {
  readonly canvas: HTMLCanvasElement;
  readonly context: CanvasRenderingContext2D;
  blobs: Blob[];
  field: Float32Array;
  width: number;
  height: number;
  finger: { x: number; y: number } | null;
  stir: boolean;
  drain: number;
  /** When it last had something to do. */
  awake: number;
  last: number;
  time: number;
  frame: number;
  users: number;
  readonly stop: AbortController;
}

let pool: Pool | null = null;
/** Whether the last press was a key: the guide after set-up then says how a keyboard does it. */
let byKey = false;
export const lastByKey = (): boolean => byKey;
/** Something was sent and not refused: if the screen goes now, it was right. */
let sent = false;

const alive = (): boolean => typeof document !== "undefined" && typeof document.body?.append === "function"
  && typeof requestAnimationFrame === "function";

function size(state: Pool): void {
  const width = window.innerWidth;
  // the largest the window gets: the phone's bars and keyboard do not move the paint
  const height = Math.max(window.innerHeight, window.screen?.height ?? 0);
  if (width === state.width && height === state.height) return;
  state.width = width;
  state.height = height;
  const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
  state.canvas.width = Math.round(width * ratio);
  state.canvas.height = Math.round(height * ratio);
  state.context.setTransform(ratio, 0, 0, ratio, 0, 0);
  state.blobs = newBlobs(width, Math.min(height, window.innerHeight)).map((blob, index) =>
    ({ ...blob, color: state.blobs[index]?.color ?? blob.color }));
}

function draw(state: Pool): void {
  const { context, width, height, blobs } = state;
  const cols = Math.ceil(width / CELL) + 1;
  const rows = Math.ceil(height / CELL) + 1;
  if (state.field.length !== cols * rows) state.field = new Float32Array(cols * rows);
  const lumps: Lump[] = state.finger === null ? blobs : [...blobs, { ...state.finger, r: 30 }];
  fieldOf(lumps, cols, rows, CELL, state.field);
  context.globalCompositeOperation = "source-over";
  context.clearRect(0, 0, width, height);
  context.beginPath();
  outline(state.field, cols, rows, CELL,
    (x, y, first) => first ? context.moveTo(x, y) : context.lineTo(x, y), () => context.closePath());
  context.fillStyle = APP_PAINT;
  context.fill();
  // each drop colours the paint around it: where two run together, the colours mix
  context.globalCompositeOperation = "source-atop";
  for (const blob of blobs) {
    const glow = context.createRadialGradient(blob.x, blob.y, 0, blob.x, blob.y, blob.r * 1.7);
    glow.addColorStop(0, blob.color);
    glow.addColorStop(0.55, blob.color);
    glow.addColorStop(1, `${blob.color}00`);
    context.fillStyle = glow;
    context.fillRect(blob.x - blob.r * 1.7, blob.y - blob.r * 1.7, blob.r * 3.4, blob.r * 3.4);
  }
  // wet: a light on each drop's upper side
  for (const blob of blobs) {
    const [x, y] = [blob.x - blob.r * 0.32, blob.y - blob.r * 0.4];
    const light = context.createRadialGradient(x, y, 0, x, y, blob.r * 0.5);
    light.addColorStop(0, "rgba(255, 255, 255, 0.34)");
    light.addColorStop(1, "rgba(255, 255, 255, 0)");
    context.fillStyle = light;
    context.fillRect(x - blob.r * 0.5, y - blob.r * 0.5, blob.r, blob.r);
  }
  context.globalCompositeOperation = "source-over";
}

function tick(now: number): void {
  const state = pool;
  if (state === null) return;
  state.frame = 0;
  if (document.hidden) return;
  // 60 pictures a second are enough, on a faster screen too: easier on the battery
  if (now - state.last < 15) {
    state.frame = requestAnimationFrame(tick);
    return;
  }
  const seconds = Math.min(0.032, Math.max(0, (now - state.last) / 1000));
  state.last = now;
  state.time += seconds;
  state.drain = Math.max(0, state.drain - seconds);
  size(state);
  step(state.blobs, { width: state.width, height: Math.min(state.height, window.innerHeight), time: state.time,
    finger: state.finger, stir: state.stir, drain: state.drain }, seconds);
  draw(state);
  if (motionLevel() === "vivid" && (now - state.awake < IDLE_MS || state.stir)) state.frame = requestAnimationFrame(tick);
}

/** Something happened: move again. Where nothing moves, only draw what is now. */
function wake(): void {
  const state = pool;
  if (state === null) return;
  if (motionLevel() !== "vivid") {
    size(state);
    draw(state);
    return;
  }
  state.awake = performance.now();
  if (state.frame === 0) {
    state.last = state.awake;
    state.frame = requestAnimationFrame(tick);
  }
}

function open(): Pool | null {
  const canvas = document.createElement("canvas");
  const context = typeof canvas.getContext === "function" ? canvas.getContext("2d") : null;
  if (context === null) return null;
  canvas.className = "welcome-pool";
  canvas.setAttribute("aria-hidden", "true");
  document.body.append(canvas);
  const stop = new AbortController();
  const state: Pool = { canvas, context, blobs: [], field: new Float32Array(0), width: 0, height: 0, finger: null,
    stir: false, drain: 0, awake: 0, last: 0, time: 0, frame: 0, users: 0, stop };
  const options = { signal: stop.signal, passive: true, capture: true };
  const move = (event: PointerEvent): void => {
    if (motionLevel() !== "vivid" || (event.pointerType === "touch" && event.type === "pointermove"
      && state.finger === null)) return;
    state.finger = { x: event.clientX, y: event.clientY };
    wake();
  };
  const lift = (event: PointerEvent): void => {
    if (event.pointerType === "touch") state.finger = null;
    wake();
  };
  document.addEventListener("pointerdown", () => {
    byKey = false;
  }, options);
  document.addEventListener("keydown", () => {
    byKey = true;
  }, options);
  document.addEventListener("pointerdown", move, options);
  document.addEventListener("pointermove", move, options);
  document.addEventListener("pointerup", lift, options);
  document.addEventListener("pointercancel", lift, options);
  // a touch that scrolls the page still stirs the paint
  document.addEventListener("touchmove", (event) => {
    const touch = event.touches[0];
    if (touch === undefined || motionLevel() !== "vivid") return;
    state.finger = { x: touch.clientX, y: touch.clientY };
    wake();
  }, options);
  document.addEventListener("touchend", () => {
    state.finger = null;
  }, options);
  // every letter typed makes one drop jump
  document.addEventListener("input", () => {
    const blob = state.blobs[Math.floor(Math.random() * state.blobs.length)];
    if (blob !== undefined && motionLevel() === "vivid") blob.r *= 1.22;
    wake();
  }, options);
  document.addEventListener("focusin", wake, options);
  document.addEventListener("visibilitychange", wake, options);
  window.addEventListener("resize", wake, options);
  return state;
}

/** A screen wants the paint behind it; the answer gives it back. The last one to go takes it along, a moment
 * later so that the next screen keeps it. */
export function holdPool(): () => void {
  if (!alive()) return () => {};
  pool ??= open();
  const state = pool;
  if (state === null) return () => {};
  state.users += 1;
  wake();
  return () => {
    state.users -= 1;
    setTimeout(() => {
      if (state.users > 0 || pool !== state) return;
      cancelAnimationFrame(state.frame);
      state.stop.abort();
      state.canvas.remove();
      pool = null;
      // gone after sending something that was not refused: the way in is open
      if (sent && !inSignUp()) splash();
      sent = false;
      // no screen before the app is left, so no set-up either
      signUp(false);
    }, 0);
  };
}

/** Something was sent (name and password, a code, the passkey asked for). */
export function sendingNow(): void {
  sent = true;
}

/** The next step is here: if what was sent led to it, the paint bursts and opens onto it (D-627). Not
 * during set-up, where the cards change in paint and the burst comes once, at the end (D-669). */
export function moved(): void {
  if (!sent) return;
  sent = false;
  if (!inSignUp()) splash();
}

/** The drops circle while the answer is awaited. */
export function stir(on: boolean): void {
  if (pool === null || pool.stir === on) return;
  pool.stir = on;
  wake();
}

/** It was refused: the paint shakes and drains, and comes back. `calm`: nothing went wrong. */
export function refused(calm: boolean): void {
  sent = false;
  if (pool === null) return;
  pool.stir = false;
  if (!calm) pool.drain = 0.9;
  wake();
}

/** The paint takes a step's colour; with none it is many colours again. The drop from `from` leads. */
export function tint(color: string | null, from: { readonly x: number; readonly y: number } | null = null): void {
  const state = pool;
  if (state === null) return;
  size(state);
  state.blobs.forEach((blob, index) => {
    // a step's own colour in most drops, two neighbours of it in the rest
    blob.color = color === null || index % 3 === 2 ? PAINT[index % PAINT.length]! : color;
    if (from !== null && motionLevel() === "vivid") {
      // out of where the step stands, one after the other
      blob.x = from.x + (blob.x - from.x) * 0.25;
      blob.y = from.y + (blob.y - from.y) * 0.25;
    }
  });
  wake();
}

/** From the start again: everything flies out of the middle. */
export function replay(): void {
  const state = pool;
  if (state === null || motionLevel() !== "vivid") return;
  for (const blob of state.blobs) {
    blob.x = state.width / 2;
    blob.y = window.innerHeight / 2;
    blob.r *= 0.4;
  }
  wake();
}

// ---- the big splat -----------------------------------------------------------

export const SPLASH_MS = paintMs(1100);

/** How far the paint has spread and how far the opening in it has, as shares, at `t` of the splat. */
export function splashAt(t: number): { readonly paint: number; readonly hole: number } {
  const out = (by: number): number => 1 - (1 - Math.max(0, Math.min(1, by))) ** 3;
  const into = (by: number): number => Math.max(0, Math.min(1, by)) ** 2;
  return { paint: out(t / 0.42), hole: into((t - 0.4) / 0.6) };
}

function ragged(context: CanvasRenderingContext2D, x: number, y: number, radius: number, seed: number): void {
  context.beginPath();
  for (let at = 0; at <= 72; at += 1) {
    const angle = at / 72 * 2 * Math.PI;
    const far = radius * (1 + 0.09 * Math.sin(angle * 5 + seed) + 0.06 * Math.sin(angle * 11 - seed * 2));
    context.lineTo(x + Math.cos(angle) * far, y + Math.sin(angle) * far);
  }
  context.fill();
}

/** The paint runs together, bursts over the window and opens: what is underneath is there already and takes
 * presses all along. Vivid only. */
export function splash(at?: { readonly x: number; readonly y: number }): void {
  // one burst for one answer
  sent = false;
  if (!alive() || motionLevel() !== "vivid") return;
  const canvas = document.createElement("canvas");
  const context = typeof canvas.getContext === "function" ? canvas.getContext("2d") : null;
  if (context === null) return;
  canvas.className = "welcome-splash";
  canvas.setAttribute("aria-hidden", "true");
  document.body.append(canvas);
  // over a popup that opens with the page underneath, like the time zone's
  if (typeof canvas.showPopover === "function") {
    canvas.popover = "manual";
    setTimeout(() => {
      if (canvas.isConnected) canvas.showPopover();
    }, 30);
  }
  const width = window.innerWidth;
  const height = window.innerHeight;
  canvas.width = width;
  canvas.height = height;
  const x = at?.x ?? width / 2;
  const y = at?.y ?? height * 0.45;
  const reach = Math.hypot(Math.max(x, width - x), Math.max(y, height - y)) * 1.15;
  const drops = Array.from({ length: 34 }, (_, index) => ({ angle: (index + Math.random()) / 34 * 2 * Math.PI,
    far: 0.45 + Math.random() * 0.75, r: 4 + Math.random() * 16, color: PAINT[index % PAINT.length]! }));
  let start: number | null = null;
  const frame = (now: number): void => {
    start ??= now;
    const t = (now - start) / SPLASH_MS;
    if (t >= 1) {
      canvas.remove();
      return;
    }
    const { paint, hole } = splashAt(t);
    context.globalCompositeOperation = "source-over";
    context.clearRect(0, 0, width, height);
    // rings of the other colours run ahead of the app's own
    PAINT.slice(1).forEach((color, index) => {
      context.fillStyle = color;
      ragged(context, x, y, reach * paint * (1 - index * 0.04), index * 2.1 + t * 3);
    });
    context.fillStyle = APP_PAINT;
    ragged(context, x, y, reach * paint * 0.83, t * 4);
    for (const drop of drops) {
      const way = reach * drop.far * splashAt(t * 1.15).paint;
      context.fillStyle = drop.color;
      context.beginPath();
      context.arc(x + Math.cos(drop.angle) * way, y + Math.sin(drop.angle) * way + 160 * t * t,
        drop.r * (1 - t * 0.6), 0, 2 * Math.PI);
      context.fill();
    }
    context.globalCompositeOperation = "destination-out";
    context.fillStyle = "#000";
    if (hole > 0) ragged(context, x, y, reach * 1.2 * hole, 7 - t * 3);
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}
