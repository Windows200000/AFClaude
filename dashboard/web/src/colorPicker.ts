// The project colour picker (D-460): one hue's slice of the colour space (colourfulness across, lightness
// up), with a slider through the hues. On the slice: what clashes is hatched, the more the denser, and thin
// borders part the spots by which other colour is the most similar there. All of it follows the slider in the
// same frame: what a hue's slice is by itself is worked out once (`hueTable`), a frame only compares that with
// the few other colours and lets the canvas paint. Colours are drawn as the current
// look shows them (colorMath `shades`). A clash warns and never locks. Spots no sRGB screen shows stay dark.
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import {
  adjustedL, CHECKS, DEFAULT_CHECKS, STATUS_COLORS, BACKGROUNDS, hexToLch, hexToRgb, inGamut, judge, lchToRgb,
  maxChroma, rgbToHex, sample, samples, shown, suggest, toByte, type CheckId, type FixedColor, type Judge,
  type Lch, type Mode, type NamedColor, type Samples,
} from "./colorMath.ts";
import { Tooltip } from "./components/tooltip.ts";
import { colorName, contrast, mix } from "./projectColor.ts";

/** The area's own pixels; the style sheet stretches it to the page. */
export const AREA_WIDTH = 360;
export const AREA_HEIGHT = 264;
/** Clashes and the most similar colour are judged once per this many pixels in each direction (borders are
 * interpolated in between): a new hue has to be drawn while a finger drags the slider. */
export const CELL = 8;
export const COLUMNS = AREA_WIDTH / CELL;
export const ROWS = AREA_HEIGHT / CELL;
/** The colours are worked out this coarsely (they change slowly) and stretched smoothly. */
export const COLOR_COLUMNS = 30;
export const COLOR_ROWS = 88;
const COLOR_ROW = AREA_HEIGHT / COLOR_ROWS;
export const MIN_LIGHTNESS = 0.3;
export const MAX_LIGHTNESS = 0.92;
const LIGHT_STEP = 0.01;
const CHROMA_STEP = 0.01;
const HUE_STEP = 10;
/** From these clash scores on the hatching gets denser; below the first it is left out. */
export const HATCH_FROM = [0.5, 1.1, 2] as const;
const HATCH = [{ period: 16, width: 2, ink: 0.22 }, { period: 11, width: 2, ink: 0.45 },
  { period: 7, width: 3, ink: 0.6 }] as const;
/** A chosen colour below this score has only small clashes. */
export const SMALL_CLASH = 0.5;
/** This share of a slice, its best spots, is left unhatched even where they clash a little (no more than the
 * sparsest hatching would say), so that the eye finds where to go. The words under the area still name it. */
export const BEST_SHARE = 0.1;
export const FREE_BELOW = HATCH_FROM[1];
/** Other colours within this hue of the slice are dotted on it. */
const SAME_HUE = 15;
const MAX_LABELS = 5;
/** Between two of the hues worked ahead, the page gets to do its own work. */
const AHEAD_MS = 4;
const AHEAD_WAIT_MS = 150;

const clamp01 = (v: number): number => Math.min(1, Math.max(0, v));

const scales = new Map<number, number>();

/** The colourfulness at the area's right edge: the most this hue reaches at any lightness shown, so that every
 * slice uses the whole width. */
export function chromaScale(hue: number): number {
  const key = Math.round(hue) % 360;
  let scale = scales.get(key);
  if (scale === undefined) {
    scale = 0;
    for (let l = MIN_LIGHTNESS; l <= MAX_LIGHTNESS; l += 0.01) scale = Math.max(scale, maxChroma(l, key));
    scale *= 1.04;
    scales.set(key, scale);
  }
  return scale;
}

/** Where a point of the area (0..1 from the left and from the top) lies in colour, at the slider's hue. */
export function areaColor(x: number, y: number, hue: number): Lch {
  return { l: MAX_LIGHTNESS - clamp01(y) * (MAX_LIGHTNESS - MIN_LIGHTNESS), c: clamp01(x) * chromaScale(hue),
    h: hue };
}

/** The other way round: where a colour sits on the slice of `hue`, 0..1. */
export function areaPoint({ l, c }: Lch, hue: number): { readonly x: number; readonly y: number } {
  return { x: clamp01(c / chromaScale(hue)), y: clamp01((MAX_LIGHTNESS - l) / (MAX_LIGHTNESS - MIN_LIGHTNESS)) };
}

/** The colour a position stands for: its own, or the most colourful one a screen has there. */
export function positionHex({ l, c, h }: Lch): string {
  return rgbToHex(lchToRgb({ l, c: Math.min(c, maxChroma(l, h)), h }));
}

/** An arrow key's move on the slice, PageUp/PageDown through the hues; null for any other key. Shift takes
 * five steps at once. */
export function keyStep(position: Lch, key: string, shift: boolean): Lch | null {
  const times = shift ? 5 : 1;
  if (key === "PageUp" || key === "PageDown") {
    return { ...position, h: (position.h + (key === "PageUp" ? HUE_STEP : -HUE_STEP) + 360) % 360 };
  }
  const chroma = key === "ArrowLeft" ? -1 : key === "ArrowRight" ? 1 : 0;
  const light = key === "ArrowDown" ? -1 : key === "ArrowUp" ? 1 : 0;
  if (chroma === 0 && light === 0) return null;
  // from what is shown, which may be less colourful than what was asked for
  const shownC = Math.min(position.c, maxChroma(position.l, position.h));
  return {
    h: position.h,
    c: chroma === 0 ? position.c : Math.min(chromaScale(position.h), Math.max(0, shownC + chroma * times * CHROMA_STEP)),
    l: Math.min(MAX_LIGHTNESS, Math.max(MIN_LIGHTNESS, position.l + light * times * LIGHT_STEP)),
  };
}

export interface AreaLabel {
  readonly text: string;
  readonly color: string;
  /** 0..1 from the left and from the top. */
  readonly x: number;
  readonly y: number;
}

export function hatchLevel(score: number): number {
  return HATCH_FROM.filter((from) => score >= from).length;
}

/** A label per region of most similar colour, where the region is widest; the biggest regions first, none
 * over another. `regions` is a grid of region numbers, -1 where no colour exists. A label of `before` stays
 * where it was while its region is still wide enough there, so that names don't jump about while the hue
 * slides. */
export function placeLabels(regions: ArrayLike<number>, columns: number,
    what: readonly { readonly text: string; readonly color: string }[],
    before: readonly AreaLabel[] = []): AreaLabel[] {
  const size = regions.length;
  const rows = size / columns;
  // how many steps each spot is from the edge of its region (the area's own sides count): two sweeps
  const depth = new Int16Array(size);
  const same = (at: number, other: number, inside: boolean): number =>
    inside && regions[other] === regions[at] ? depth[other]! + 1 : 0;
  for (let at = 0; at < size; at += 1) {
    depth[at] = Math.min(same(at, at - 1, at % columns > 0), same(at, at - columns, at >= columns));
  }
  for (let at = size - 1; at >= 0; at -= 1) {
    depth[at] = Math.min(depth[at]!, same(at, at + 1, at % columns < columns - 1),
      same(at, at + columns, at + columns < size));
  }
  const best = new Map<number, { at: number; size: number }>();
  for (let at = 0; at < size; at += 1) {
    const region = regions[at]!;
    if (region < 0) continue;
    const found = best.get(region) ?? { at, size: 0 };
    found.size += 1;
    if (depth[at]! > depth[found.at]!) found.at = at;
    best.set(region, found);
  }
  const earlier = new Map(before.map((label) => [label.text, label]));
  const labels: AreaLabel[] = [];
  const ordered = [...best].sort((one, two) => Number(earlier.has(what[two[0]]!.text))
    - Number(earlier.has(what[one[0]]!.text)) || two[1].size - one[1].size);
  for (const [region, { at }] of ordered) {
    if (labels.length >= MAX_LABELS) break;
    const old = earlier.get(what[region]!.text);
    let x = (at % columns + 0.5) / columns;
    let y = (Math.floor(at / columns) + 0.5) / rows;
    if (old !== undefined) {
      const spot = Math.min(rows - 1, Math.floor(old.y * rows)) * columns
        + Math.min(columns - 1, Math.floor(old.x * columns));
      if (regions[spot] === region && depth[spot]! * 2 >= depth[at]!) ({ x, y } = old);
      else if (depth[at]! < 1 && best.get(region)!.size < 4) continue;
    } else if (depth[at]! < 1) {
      continue;
    }
    // kept far enough from the sides that the text fits
    x = Math.min(0.8, Math.max(0.2, x));
    y = Math.min(0.94, Math.max(0.06, y));
    if (labels.some((other) => Math.abs(other.x - x) < 0.34 && Math.abs(other.y - y) < 0.1)) continue;
    labels.push({ ...what[region]!, x, y });
  }
  return labels;
}

/** What one hue's slice is before anything is compared with it: per cell whether a screen has a colour
 * there, and that colour as judged (colorMath `samples`). Kept for every hue once worked out (some 30 KB
 * each), whatever the checks and the other colours are. */
export interface HueTable {
  readonly spots: Samples;
  /** 0: no colour anywhere in the cell; 1: at its edge only; 2: at its middle too. */
  readonly exists: Uint8Array;
}

const tables = new Map<number, HueTable>();

/** The spot a cell is judged at: its middle, or the most colourful one a screen has in that row. */
export function cellColor(column: number, row: number, hue: number): Lch {
  const spot = areaColor((column + 0.5) / COLUMNS, (row + 0.5) / ROWS, hue);
  return { ...spot, c: Math.min(spot.c, maxChroma(spot.l, hue)) };
}

export function hueTable(hue: number): HueTable {
  const known = tables.get(hue);
  if (known !== undefined) return known;
  const spots = samples(COLUMNS * ROWS);
  const exists = new Uint8Array(COLUMNS * ROWS);
  const scale = chromaScale(hue);
  for (let row = 0; row < ROWS; row += 1) {
    const { l } = areaColor(0, (row + 0.5) / ROWS, hue);
    // the most the row's top or bottom reaches
    const widest = Math.max(maxChroma(areaColor(0, row / ROWS, hue).l, hue), maxChroma(l, hue),
      maxChroma(areaColor(0, (row + 1) / ROWS, hue).l, hue));
    for (let column = 0; column < COLUMNS; column += 1) {
      const left = column / COLUMNS * scale;
      if (left > widest) continue;
      const at = row * COLUMNS + column;
      exists[at] = (column + 0.5) / COLUMNS * scale <= maxChroma(l, hue) ? 2 : 1;
      sample(cellColor(column, row, hue), spots, at);
    }
  }
  const table = { spots, exists };
  tables.set(hue, table);
  return table;
}

/** What the area shows over the colours: per cell how dense the hatching is (0: none) and which of the
 * compared colours is the most similar (-1: none), and how much each of them differs. */
export interface Overlay {
  readonly levels: Uint8Array;
  readonly regions: Int8Array;
  readonly distances: Float32Array;
}

export function overlay(hue: number, rules: Judge): Overlay {
  const { spots, exists } = hueTable(hue);
  const count = rules.against.length;
  const levels = new Uint8Array(exists.length);
  const regions = new Int8Array(exists.length).fill(-1);
  const distances = new Float32Array(exists.length * count);
  const scores = new Float32Array(exists.length);
  const shownScores = new Float32Array(exists.length);
  let shownCells = 0;
  for (let at = 0; at < exists.length; at += 1) {
    if (exists[at] === 0) continue;
    // past the densest hatching nothing changes any more
    scores[at] = rules.score(spots, at, HATCH_FROM[2]);
    if (exists[at] === 2) shownScores[shownCells++] = scores[at]!;
    if (count > 1) regions[at] = rules.nearest(spots, at, distances, at * count);
  }
  const ranked = shownScores.subarray(0, shownCells).sort();
  const free = ranked[Math.floor(shownCells * BEST_SHARE)] ?? 0;
  for (let at = 0; at < exists.length; at += 1) {
    const score = scores[at]!;
    levels[at] = exists[at] === 0 || (score <= free && score < FREE_BELOW) ? 0 : hatchLevel(score);
  }
  return { levels, regions, distances };
}

/** The borders between the regions of the most similar colour, as line pieces x1, y1, x2, y2 in the area's
 * pixels: between the middles of neighbouring cells, where the two are equally similar. */
export function borders({ regions, distances }: Overlay, count: number): number[] {
  const lines: number[] = [];
  // the middles of the cells, and the area's own sides as copies of the outermost ones
  const place = (step: number, last: number): number => Math.min(last * CELL, Math.max(0, (step - 0.5) * CELL));
  const corner = [0, 0, 0, 0];
  const crossing: number[] = [];
  for (let row = 0; row <= ROWS; row += 1) {
    for (let column = 0; column <= COLUMNS; column += 1) {
      const top = Math.max(0, row - 1) * COLUMNS;
      const bottom = Math.min(ROWS - 1, row) * COLUMNS;
      const west = Math.max(0, column - 1);
      const east = Math.min(COLUMNS - 1, column);
      corner[0] = top + west;
      corner[1] = top + east;
      corner[2] = bottom + east;
      corner[3] = bottom + west;
      const first = regions[corner[0]]!;
      if (first === regions[corner[1]] && first === regions[corner[2]] && first === regions[corner[3]]) continue;
      const xs = [place(column, COLUMNS), place(column + 1, COLUMNS)];
      const ys = [place(row, ROWS), place(row + 1, ROWS)];
      crossing.length = 0;
      for (let side = 0; side < 4; side += 1) {
        const from = corner[side]!;
        const to = corner[(side + 1) % 4]!;
        const one = regions[from]!;
        const two = regions[to]!;
        if (one === two || one < 0 || two < 0) continue;
        // how much nearer the first corner's colour is than the second's, at both ends
        const before = distances[from * count + one]! - distances[from * count + two]!;
        const after = distances[to * count + one]! - distances[to * count + two]!;
        const at = before === after ? 0.5 : before / (before - after);
        const ax = xs[side === 1 || side === 2 ? 1 : 0]!;
        const ay = ys[side >> 1]!;
        const bx = xs[side === 0 || side === 1 ? 1 : 0]!;
        const by = ys[side === 1 || side === 2 ? 1 : 0]!;
        crossing.push(ax + (bx - ax) * at, ay + (by - ay) * at);
      }
      if (crossing.length === 4) {
        lines.push(crossing[0]!, crossing[1]!, crossing[2]!, crossing[3]!);
      } else if (crossing.length > 4) {
        const x = (xs[0]! + xs[1]!) / 2;
        const y = (ys[0]! + ys[1]!) / 2;
        for (let at = 0; at < crossing.length; at += 2) lines.push(crossing[at]!, crossing[at + 1]!, x, y);
      }
    }
  }
  return lines;
}

/** A slice as drawn: the overlay with its borders' line pieces, small enough to keep for every hue. */
export interface Slice {
  readonly levels: Uint8Array;
  readonly regions: Int8Array;
  readonly lines: readonly number[];
}

export function slice(hue: number, rules: Judge): Slice {
  const over = overlay(hue, rules);
  return { levels: over.levels, regions: over.regions, lines: borders(over, rules.against.length) };
}

/** The slices compared with the colours and checks of the moment: a hue the slider comes back to, or that was
 * worked out ahead, costs nothing. */
let kept: { readonly key: string; readonly slices: Map<number, Slice> } = { key: "", slices: new Map() };

function keptSlice(key: string, hue: number, rules: Judge): Slice {
  if (kept.key !== key) kept = { key, slices: new Map() };
  let found = kept.slices.get(hue);
  if (found === undefined) {
    found = slice(hue, rules);
    kept.slices.set(hue, found);
  }
  return found;
}

/** The names on the slice: a label per region, only where a screen has the colour at the cell's middle. */
export function areaLabels(hue: number, mode: Mode, rules: Judge, { regions }: Pick<Overlay, "regions">,
    before: readonly AreaLabel[] = []): AreaLabel[] {
  if (rules.against.length === 0) return [];
  const { exists } = hueTable(hue);
  return placeLabels(regions.map((region, at) => exists[at] === 2 ? Math.max(0, region) : -1), COLUMNS,
    rules.against.map((other) => ({ text: other.label, color: other.shade[mode] })), before);
}

/** The colours of the slice as a look draws them, RGBA, COLOR_COLUMNS by COLOR_ROWS, and per row how far in pixels a screen has the colour. */
export function colorRows(hue: number, mode: Mode, out: Uint8ClampedArray): number[] {
  const scale = chromaScale(hue);
  const widths: number[] = [];
  for (let row = 0; row < COLOR_ROWS; row += 1) {
    const { l } = areaColor(0, (row + 0.5) / COLOR_ROWS, hue);
    const drawnL = adjustedL(l, mode);
    const drawnMax = maxChroma(drawnL, hue);
    widths.push(maxChroma(l, hue) / scale * AREA_WIDTH);
    for (let column = 0; column < COLOR_COLUMNS; column += 1) {
      const rgb = lchToRgb({ l: drawnL, c: Math.min((column + 0.5) / COLOR_COLUMNS * scale, drawnMax), h: hue });
      const at = 4 * (row * COLOR_COLUMNS + column);
      out[at] = toByte(rgb[0]);
      out[at + 1] = toByte(rgb[1]);
      out[at + 2] = toByte(rgb[2]);
      out[at + 3] = 255;
    }
  }
  return widths;
}

/** What drawing the colours and the stripes needs and is made once per canvas. */
export interface Brushes {
  readonly colors: HTMLCanvasElement;
  readonly image: ImageData;
  /** Per density its stripes in white (for dark colours) and in black. */
  readonly stripes: readonly (readonly CanvasPattern[])[];
}

export function brushes(context: CanvasRenderingContext2D, makeCanvas: () => HTMLCanvasElement): Brushes {
  const surface = (width: number, height: number): [HTMLCanvasElement, CanvasRenderingContext2D] => {
    const canvas = makeCanvas();
    canvas.width = width;
    canvas.height = height;
    const own = canvas.getContext("2d");
    if (own === null) throw new Error("the browser gave no 2d canvas for the colour area");
    return [canvas, own];
  };
  const [colors, own] = surface(COLOR_COLUMNS, COLOR_ROWS);
  const stripes = HATCH.map(({ period, width, ink }) => [255, 0].map((shade) => {
    const [tile, pen] = surface(period, period);
    pen.fillStyle = `rgba(${shade}, ${shade}, ${shade}, ${ink})`;
    for (let y = 0; y < period; y += 1) {
      for (let x = 0; x < period; x += 1) if ((x + y) % period < width) pen.fillRect(x, y, 1, 1);
    }
    const pattern = context.createPattern(tile, "repeat");
    if (pattern === null) throw new Error("the browser gave no pattern for the colour area's stripes");
    return pattern;
  }));
  return { colors, image: own.createImageData(COLOR_COLUMNS, COLOR_ROWS), stripes };
}

/** The whole slice onto the canvas in one go, so that colours, stripes and borders always belong to the
 * same hue. Without `shade` the colours alone. */
export function drawSlice(context: CanvasRenderingContext2D, brush: Brushes, hue: number, mode: Mode,
    shade: Pick<Slice, "levels" | "lines"> | null): void {
  const widths = colorRows(hue, mode, brush.image.data);
  brush.colors.getContext("2d")!.putImageData(brush.image, 0, 0);
  context.clearRect(0, 0, AREA_WIDTH, AREA_HEIGHT);
  context.save();
  // only where a screen has the colour
  context.beginPath();
  context.moveTo(0, 0);
  widths.forEach((width, row) => context.lineTo(width, (row + 0.5) * COLOR_ROW));
  context.lineTo(widths.at(-1)!, AREA_HEIGHT);
  context.lineTo(0, AREA_HEIGHT);
  context.clip();
  context.drawImage(brush.colors, 0, 0, AREA_WIDTH, AREA_HEIGHT);
  if (shade !== null) {
    const { levels, lines } = shade;
    HATCH.forEach((_, density) => {
      // on dark colours the stripes are light
      for (const tone of [0, 1] as const) {
        context.beginPath();
        let any = false;
        for (let row = 0; row < ROWS; row += 1) {
          const dark = areaColor(0, (row + 0.5) / ROWS, hue).l < 0.55;
          if (dark !== (tone === 0)) continue;
          for (let column = 0, start = -1; column <= COLUMNS; column += 1) {
            const on = column < COLUMNS && levels[row * COLUMNS + column] === density + 1;
            if (on && start < 0) start = column;
            if (!on && start >= 0) {
              context.rect(start * CELL, row * CELL, (column - start) * CELL, CELL);
              start = -1;
              any = true;
            }
          }
        }
        if (!any) continue;
        context.fillStyle = brush.stripes[density]![tone]!;
        context.fill();
      }
    });
    // a light line with a dark one beside it: seen on any colour
    for (const [offset, color] of [[1, "rgba(0, 0, 0, 0.7)"], [0, "rgba(255, 255, 255, 0.7)"]] as const) {
      context.beginPath();
      for (let at = 0; at < lines.length; at += 4) {
        context.moveTo(lines[at]! + offset, lines[at + 1]! + offset);
        context.lineTo(lines[at + 2]! + offset, lines[at + 3]! + offset);
      }
      context.lineWidth = 1.2;
      context.strokeStyle = color;
      context.stroke();
    }
  }
  context.restore();
}

/** Works out the hues' slices ahead, one at a time between the page's own work, the nearest to `from` first:
 * after a moment no hue costs anything while the slider is dragged. Returns how to stop it. */
function ahead(from: number, key: string, rules: Judge, busy: () => boolean): () => void {
  let step = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const next = (): void => {
    // a finger's frames come first
    if (busy()) {
      timer = setTimeout(next, AHEAD_WAIT_MS);
      return;
    }
    for (; step < 180; step += 1) {
      const hue = (from + (step % 2 === 0 ? step : 360 - step - 1)) % 360 & ~1;
      if (kept.key !== key || !kept.slices.has(hue)) {
        keptSlice(key, hue, rules);
        timer = setTimeout(next, AHEAD_MS);
        return;
      }
    }
  };
  // not at once: the checks and colours may still be changing
  timer = setTimeout(next, AHEAD_WAIT_MS);
  return () => clearTimeout(timer);
}

/** Why a spot of the area is empty, and which way there is colour. */
export function notOnScreen({ l, c, h }: Lch): string {
  let darker = false;
  let lighter = false;
  for (let step = 0.01; !darker && !lighter && step <= MAX_LIGHTNESS - MIN_LIGHTNESS; step += 0.01) {
    darker = l - step >= MIN_LIGHTNESS && maxChroma(l - step, h) >= c;
    lighter = l + step <= MAX_LIGHTNESS && maxChroma(l + step, h) >= c;
  }
  if (!darker && !lighter) return "No screen shows this hue this colourful. Go left, or move the hue slider.";
  return `No screen shows a colour this strong this ${darker ? "light" : "dark"}. Go ${darker ? "down" : "up"} `
    + "or left.";
}

/** The first, strongest reason, and how many more there are. */
export function shortReasons(reasons: readonly string[]): string {
  const more = reasons.length - 1;
  return `${reasons[0] ?? ""}${more > 0 ? ` (and ${more} more)` : ""}`;
}

const readMode = (): Mode =>
  globalThis.document?.documentElement?.getAttribute?.("data-theme") === "light" ? "light" : "dark";

/** The look the page has now; theme.ts switches it on the root element. */
export function useMode(): Mode {
  const [mode, setMode] = useState<Mode>(readMode);
  useEffect(() => {
    if (typeof MutationObserver === "undefined") return undefined;
    const observer = new MutationObserver(() => setMode(readMode()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    setMode(readMode());
    return () => observer.disconnect();
  }, []);
  return mode;
}

/** A dot for each other colour of about this hue, and a ring at the chosen spot. */
function drawMarks(context: CanvasRenderingContext2D, marks: readonly { color: string; shade: string }[],
    position: Lch): void {
  const ring = (x: number, y: number, radius: number, outlines: readonly (readonly [number, string])[]): void => {
    context.beginPath();
    context.arc(x * AREA_WIDTH, y * AREA_HEIGHT, radius, 0, 2 * Math.PI);
    for (const [width, color] of outlines) {
      context.lineWidth = width;
      context.strokeStyle = color;
      context.stroke();
    }
  };
  for (const mark of marks) {
    const own = hexToLch(mark.color);
    if (Math.abs((own.h - position.h + 540) % 360 - 180) > SAME_HUE) continue;
    const { x, y } = areaPoint(own, position.h);
    ring(x, y, 6, [[5, "#000000"], [3, "#ffffff"]]);
    context.fillStyle = mark.shade;
    context.fill();
  }
  const spot = areaPoint({ ...position, c: Math.min(position.c, maxChroma(position.l, position.h)) }, position.h);
  ring(spot.x, spot.y, 11, [[5, "#000000"], [2.5, "#ffffff"]]);
}

/** Sets custom properties through the DOM: the page's CSP forbids style attributes. */
function useColors<T extends Element>(colors: Readonly<Record<string, string>>): { current: T | null } {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const style = (ref.current as unknown as ElementCSSInlineStyle | null)?.style;
    for (const [name, value] of Object.entries(colors)) style?.setProperty(name, value);
  });
  return ref;
}

/** A colour darkened until white can be read on it. */
export function underWhite(color: string): string {
  let shade = color;
  for (let share = 0.9; share > 0 && contrast(shade, "#ffffff") < 4.5; share -= 0.1) {
    shade = mix(color, "#000000", share);
  }
  return shade;
}

/** A button in the colour, and a line, as one look shows them. */
function Example({ color, mode }: { readonly color: string; readonly mode: Mode }) {
  const { fill, line } = shown(color, mode);
  const ink = contrast(fill, "#000000") > contrast(fill, "#ffffff") ? "#000000" : "#ffffff";
  const ref = useColors<HTMLDivElement>({ "--cp-fill": fill, "--cp-line": line, "--cp-ink": ink,
    "--cp-bg": BACKGROUNDS[mode] });
  const tip = `The colour as the ${mode} look draws it: a little ${mode === "dark" ? "darker" : "lighter"}, so that `
    + "it looks the same there.";
  return h("div", { ref, className: `cp-mode cp-mode--${mode}`, "data-color": fill },
    h(Tooltip, { short: tip, verbose: `${tip} Lines and edges may differ a little, where they would be hard to see.`,
      className: "cp-part", children: [
        h("span", { className: "cp-mode-name" }, mode === "dark" ? "Dark" : "Light"),
        h("span", { className: "cp-line" }),
        h("span", { className: "cp-button" }, "Button"),
      ] }));
}

/** A check as a button, filled while on: its colours stand for what it checks. */
function CheckButton(props: { readonly id: string; readonly label: string; readonly on: boolean;
  readonly short: string; readonly verbose: string; readonly press: () => void;
  readonly colors?: Readonly<Record<string, string>> }) {
  return h(Tooltip, { control: true, short: props.short, verbose: props.verbose, className: "cp-check-tip",
    children: h("button", {
      type: "button",
      name: props.id,
      className: `cp-check cp-check--${props.id}`,
      "aria-pressed": props.on ? "true" : "false",
      onClick: props.press,
      ...(props.colors === undefined ? {} : { style: props.colors }),
    }, props.label) });
}

/** The "others" button is split into the other projects' own colours. */
function otherStripes(others: readonly NamedColor[]): Record<string, string> {
  const colors = (others.length === 0 ? ["#6e6e88"] : others.slice(0, 4).map((other) => other.color))
    .map(underWhite);
  const part = 100 / colors.length;
  const stops = colors.map((color, at) => `${color} ${at * part}% ${(at + 1) * part}%`);
  return { "--a": colors[0]!, "--b": colors.at(-1)!, "--fill": `linear-gradient(105deg, ${stops.join(", ")})` };
}

export interface ColorPickerProps {
  /** "#rrggbb" */
  readonly value: string;
  /** The other projects' colours. */
  readonly others: readonly NamedColor[];
  /** The chosen colour: of a drag only where it ended. */
  readonly onChange: (color: string) => void;
  /** Every step of a drag, for what should show it at once without the page being redrawn. */
  readonly onPreview?: (color: string) => void;
  /** A new change begins (a press, a drag, a key): what undo goes back over. */
  readonly onGesture?: () => void;
  /** What else not to look like; the dashboard's status colours if left out. */
  readonly status?: readonly FixedColor[];
  /** The checks that are on, as remembered by the caller; without it the picker holds them itself. */
  readonly checks?: readonly CheckId[];
  readonly onChecksChange?: (checks: CheckId[]) => void;
}

export function ColorPicker(props: ColorPickerProps) {
  const { value, others, onChange, status = STATUS_COLORS } = props;
  const [own, setOwn] = useState<readonly CheckId[]>(DEFAULT_CHECKS);
  const checks = props.checks ?? own;
  const mode = useMode();
  // the position keeps the asked-for colourfulness and the hue of greys, which the hex would lose. `from` is
  // the caller's colour it stems from: while a finger drags, `color` is ahead of it
  const [held, setHeld] = useState(() => ({ from: value, color: value, position: hexToLch(value) }));
  const fresh = held.from === value ? held : { from: value, color: value, position: hexToLch(value) };
  if (fresh !== held) setHeld(fresh);
  const { color, position } = fresh;
  /** What the pointer is over, while it is over the area. */
  const [told, setTold] = useState<string | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const brush = useRef<Brushes | null>(null);
  const shade = useRef<{ key: string; slice: Slice; labels: AreaLabel[] } | null>(null);
  const dragging = useRef(false);
  const sliding = useRef(false);
  const slider = useRef<HTMLInputElement>(null);
  /** The newest step of a drag, and the frame that will draw it: one drawing per frame, however many the
   * pointer's events. */
  const latest = useRef<{ color: string; position: Lch } | null>(null);
  const frame = useRef<number | null>(null);
  const whyId = useId();

  const rulesKey = JSON.stringify([others, checks, status]);
  // judging the others once per change of them, not once per step of a drag
  const rules = useMemo(() => judge(others, checks, status), [rulesKey]);
  const assessed = rules.assess(hexToRgb(color));
  const hue = Math.round(position.h / 2) * 2 % 360;
  const key = JSON.stringify([hue, mode, rulesKey]);
  // worked out while rendering, so that names, stripes and colours reach the screen in the same frame
  if (shade.current?.key !== key) {
    const now = keptSlice(rulesKey, hue, rules);
    shade.current = { key, slice: now, labels: areaLabels(hue, mode, rules, now, shade.current?.labels) };
  }
  const { slice: drawn, labels } = shade.current;
  // as `rules.against` is ordered: the projects, then the fixed colours
  const marks = [...others.map((other) => other.color), ...status.map((spot) => spot[mode])]
    .map((color, at) => ({ color, shade: rules.against[at]!.shade[mode], project: rules.against[at]!.project,
      name: rules.against[at]!.name }));

  const show = (): void => {
    frame.current = null;
    const next = latest.current;
    if (next === null) return;
    setHeld({ from: value, ...next });
    props.onPreview?.(next.color);
  };
  /** A step of a drag: shown with the next frame, told to the caller when the drag ends. */
  const follow = (next: Lch): void => {
    latest.current = { color: positionHex(next), position: next };
    if (typeof requestAnimationFrame !== "function") show();
    else frame.current ??= requestAnimationFrame(show);
  };
  const tell = (chosen: string, at: Lch): void => {
    setHeld({ from: chosen, color: chosen, position: at });
    if (chosen !== value) onChange(chosen);
  };
  const choose = (next: Lch): void => tell(positionHex(next), next);
  /** The drag is over: its last step counts. */
  const release = (): void => {
    dragging.current = false;
    sliding.current = false;
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    const last = latest.current;
    latest.current = null;
    if (last !== null) {
      props.onPreview?.(last.color);
      tell(last.color, last.position);
    }
  };
  const setChecks = (next: CheckId[]): void => {
    setOwn(next);
    props.onChecksChange?.(next);
  };

  useLayoutEffect(() => {
    const element = canvas.current;
    // the tests' DOM draws nothing
    if (element === null || typeof element.getContext !== "function") return;
    const context = element.getContext("2d");
    if (context === null) throw new Error("the browser gave no 2d canvas for the colour area");
    brush.current ??= brushes(context, () => element.ownerDocument.createElement("canvas"));
    drawSlice(context, brush.current, hue, mode, drawn);
    drawMarks(context, marks, position);
  }, [key, position.l, position.c, position.h]);
  // the browser moves the thumb itself while it is slid: writing to it then would pull it back
  useLayoutEffect(() => {
    const element = slider.current;
    if (element !== null && !sliding.current) element.value = String(Math.round(position.h) % 360);
  }, [position.h]);
  useEffect(() => (typeof canvas.current?.getContext === "function" ? ahead(hue, rulesKey, rules,
    () => dragging.current || sliding.current) : undefined),
    [rulesKey]);

  /** The most similar colour of a spot, in words. */
  const likeness = (spot: Lch): string => {
    const distances = rules.distances(lchToRgb(spot));
    const found = rules.against[distances.indexOf(Math.min(...distances))];
    if (found === undefined) return "";
    return `Most similar: ${found.project ? `the colour of ${found.name}` : found.name}. `;
  };
  const verdict = (score: number, reasons: readonly string[]): string => {
    if (reasons.length === 0) return "No clashes.";
    return `${score < SMALL_CLASH ? "Small clash" : "Clashes"}: ${shortReasons(reasons)}.`;
  };
  const describe = (x: number, y: number): string => {
    const spot = areaColor(x, y, position.h);
    const rgb = lchToRgb(spot);
    if (!inGamut(rgb)) return notOnScreen(spot);
    const here = rules.assess(rgb);
    return `${likeness(spot)}${verdict(here.score, here.reasons)}`;
  };

  const pointer = (event: PointerEvent): void => {
    const box = (event.currentTarget as Element).getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width;
    const y = (event.clientY - box.top) / box.height;
    if (dragging.current) {
      const next = areaColor(x, y, position.h);
      // an unavailable spot leaves the colour as it is, and the line below says why
      if (inGamut(lchToRgb(next))) {
        follow(next);
        setTold(null);
        return;
      }
    }
    setTold(describe(x, y));
  };

  const why = told ?? `${likeness(position)}${verdict(assessed.score, assessed.reasons)}`;
  const all = checks.length === CHECKS.length;

  return h("div", { className: "cp" },
    h("div", { className: "cp-pick" },
      h("div", {
        className: "cp-area",
        tabIndex: 0,
        role: "application",
        "aria-label": "Colour area of one hue. Left and right arrows change how colourful, up and down how light, "
          + "Page up and Page down the hue; with Shift in bigger steps.",
        "aria-describedby": whyId,
        onKeyDown: (event: KeyboardEvent) => {
          const next = keyStep(position, event.key, event.shiftKey);
          if (next === null) return;
          event.preventDefault();
          if (!event.repeat) props.onGesture?.();
          setTold(null);
          choose(next);
        },
        onPointerDown: (event: PointerEvent) => {
          dragging.current = true;
          props.onGesture?.();
          (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
          pointer(event);
        },
        onPointerMove: pointer,
        onPointerUp: release,
        onPointerCancel: release,
        // a finger that lifts "leaves" too: what it was told stays
        onPointerLeave: (event: PointerEvent) => { if (event.pointerType === "mouse") setTold(null); },
      },
      h("canvas", { ref: canvas, className: "cp-canvas", width: AREA_WIDTH, height: AREA_HEIGHT,
        "aria-hidden": "true" }),
      labels.map((label) => h(AreaName, { key: label.text, label }))),
      h("div", { className: "cp-hue" },
        h(Tooltip, { control: true, short: "Which hue: the area above shows all colours of it.",
          verbose: "Slide through the hues. The marks below show where the other colours lie: dots for projects, "
            + "squares for the fixed ones.", className: "cp-range", children: h("input", {
            ref: slider,
            type: "range",
            min: 0,
            max: 359,
            step: 1,
            "aria-label": "Hue",
            "aria-valuetext": `${Math.round(position.h)} degrees, ${colorName(color)}`,
            onPointerDown: (event: PointerEvent) => {
              sliding.current = true;
              props.onGesture?.();
              (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
            },
            onPointerUp: release,
            onPointerCancel: release,
            // fires when the slider is let go, also where the pointer's end is not told
            onChange: release,
            onKeyDown: (event: KeyboardEvent) => { if (!event.repeat) props.onGesture?.(); },
            onInput: (event: Event) => {
              setTold(null);
              const next = { ...(latest.current?.position ?? position),
                h: Number((event.currentTarget as HTMLInputElement).value) };
              if (sliding.current) follow(next);
              else choose(next);
            },
          }) }),
        h("svg", { className: "cp-marks", "aria-hidden": "true" }, marks.map((mark) => {
          const x = `${hexToLch(mark.color).h / 3.6}%`;
          return mark.project
            ? h("circle", { key: mark.name, cx: x, cy: "8", r: "6", fill: mark.shade })
            : h("rect", { key: mark.name, x, y: "4", width: "8", height: "8", transform: "translate(-4 0)",
              fill: mark.shade });
        }))),
      h("p", { id: whyId, "aria-live": "polite",
        className: told === null && assessed.score >= SMALL_CLASH ? "cp-why cp-why--clash" : "cp-why" },
        h(Tooltip, {
          short: assessed.reasons.length === 0 ? "No clashes with the checks that are on."
            : `All clashes of the chosen colour: ${assessed.reasons.join("; ")}.`,
          verbose: "Touch a spot of the area to hear what is most similar there and what would clash. A clash only "
            + "warns: any colour can be taken.",
          children: why })),
      h("div", { className: "cp-chosen" },
        h(Tooltip, { short: "The chosen colour's code.", verbose: "The colour as picked; each look draws it a little "
          + "lighter or darker so that it looks the same.", children: h("code", null, color) }),
        h(Tooltip, { control: true, short: "Picks the colour with the fewest clashes.",
          verbose: "Takes the colour with the least and weakest clashes under the checks that are on, and the most "
            + "room to the others. A new project gets its colour the same way.",
          children: h("button", { type: "button", className: "button button--quiet", onClick: () => {
            const free = suggest(others, checks, status);
            props.onGesture?.();
            setTold(null);
            tell(free, hexToLch(free));
          } }, "Suggest a colour") }))),
    h("div", { className: "cp-side" },
      h("div", { className: "cp-checks", role: "group", "aria-label": "Checks" },
        h("h3", null, h(Tooltip, { short: "What the chosen colour is checked against.",
          verbose: "Filled checks are on. Each one hatches the spots of the area that fail it.", children: "Checks" })),
        h(CheckButton, { id: "all", label: "All", on: all,
          short: all ? "Switch every check off." : "Switch every check on.",
          verbose: "A check that is on hatches the spots that fail it and says why. Clashes only warn.",
          press: () => setChecks(all ? [] : CHECKS.map((check) => check.id)) }),
        CHECKS.map((check) => h(CheckButton, {
          key: check.id, id: check.id, label: check.label, on: checks.includes(check.id), short: check.help,
          verbose: `${check.help} ${check.term}`,
          ...(check.id === "others" ? { colors: otherStripes(others) } : {}),
          press: () => setChecks(CHECKS.map((other) => other.id)
            .filter((id) => id === check.id ? !checks.includes(id) : checks.includes(id))),
        }))),
      h("div", { className: "cp-example" }, h(Example, { color, mode: "dark" }),
        h(Example, { color, mode: "light" }))));
}

/** A region's name on the area, at its place. */
function AreaName({ label }: { readonly label: AreaLabel }) {
  const ref = useColors<HTMLSpanElement>({ "--x": `${label.x * 100}%`, "--y": `${label.y * 100}%`,
    "--dot": label.color });
  return h("span", { ref, className: "cp-label", "aria-hidden": "true" }, label.text);
}
