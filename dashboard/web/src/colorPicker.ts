// The colour picker (D-460): one hue's slice of the colour space, always the same full rectangle (okhsl.ts:
// colourfulness across as a share of what the hue has there, lightness up), with a slider through the hues
// and the colour's code as a field. Nothing moves about while the hue slides: the chosen spot keeps its place,
// the other colours of about that hue fade in and out at places of their own, and what clashes is hatched
// softly, the more the denser, with faint borders between the spots by which other colour is the most similar
// there. What a hue's slice is by itself is worked out once (`hueTable`), a frame only compares that with the
// few other colours and lets the canvas paint. Colours are drawn as the current look shows them (colorMath
// `shades`). A clash warns and never locks.
import { Fragment, h, render } from "preact";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import { painting } from "./flow.ts";
import {
  adjustedL, CHECKS, DEFAULT_CHECKS, STATUS_COLORS, BACKGROUNDS, TEXT_CONTRAST, hexToLch, hexToRgb, judge, lchToRgb,
  maxChroma, rgbToHex, sample, samples, shown, suggest, toByte, type CheckId, type FixedColor, type Judge,
  type Lch, type Mode, type NamedColor, type Samples,
} from "./colorMath.ts";
import { Icon } from "./components/icons.ts";
import { useOwnLook } from "./components/pageCopy.ts";
import { Tooltip } from "./components/tooltip.ts";
import { chromaAt, saturationAt, stops, toe, toeInverse } from "./okhsl.ts";
import { colorName, contrast, mix } from "./projectColor.ts";
import { note } from "./views/explain.ts";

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
const SATURATION_STEP = 0.03;
const HUE_STEP = 10;
/** From these clash scores on the hatching gets denser; below the first it is left out. */
export const HATCH_FROM = [0.5, 1.1, 2] as const;
/** The two sets of stripes: the dense one adds a line between those of the sparse one. */
const HATCH = [{ period: 12, width: 1, ink: 0.4 }, { period: 6, width: 1, ink: 0.4 }] as const;
/** A chosen colour below this score has only small clashes. */
export const SMALL_CLASH = 0.5;
/** This share of a slice, its best spots, is left unhatched even where they clash a little (no more than the
 * sparsest hatching would say), so that the eye finds where to go. The words under the area still name it. */
export const BEST_SHARE = 0.1;
export const FREE_BELOW = HATCH_FROM[1];
/** Another colour is shown on the area while its hue is near the slice's: fully within MARK_NEAR degrees,
 * fading out to MARK_FAR, and at most MARKS of them. */
const MARK_NEAR = 10;
const MARK_FAR = 32;
export const MARKS = 3;
/** Between two of the hues worked ahead, the page gets to do its own work. */
const AHEAD_MS = 4;
const AHEAD_WAIT_MS = 150;

const clamp01 = (v: number): number => Math.min(1, Math.max(0, v));

const scales = new Map<number, number>();

const BOTTOM = toe(MIN_LIGHTNESS);
const TOP = toe(MAX_LIGHTNESS);

/** A place on the area as a colour: the hue, the saturation (0..1 across) and OKLab's lightness. */
export interface Spot {
  readonly h: number;
  readonly s: number;
  readonly l: number;
}

export const spotLch = ({ h, s, l }: Spot): Lch => ({ l, c: chromaAt(s, stops(l, h)), h });

export const spotOf = ({ l, c, h }: Lch): Spot => ({ h, s: saturationAt(c, stops(l, h)), l });

/** Where a point of the area (0..1 from the left and from the top) lies in colour, at the slider's hue. */
export function areaSpot(x: number, y: number, hue: number): Spot {
  return { h: hue, s: clamp01(x), l: toeInverse(TOP - clamp01(y) * (TOP - BOTTOM)) };
}

/** The other way round: where a spot sits on the area, 0..1. */
export function areaPoint({ s, l }: Spot): { readonly x: number; readonly y: number } {
  return { x: clamp01(s), y: clamp01((TOP - toe(l)) / (TOP - BOTTOM)) };
}

/** The colour a position stands for. */
export function positionHex(spot: Spot): string {
  return rgbToHex(lchToRgb(spotLch(spot)));
}

/** An arrow key's move on the slice, PageUp/PageDown through the hues; null for any other key. Shift takes
 * five steps at once. */
export function keyStep(position: Spot, key: string, shift: boolean): Spot | null {
  const times = shift ? 5 : 1;
  if (key === "PageUp" || key === "PageDown") {
    return { ...position, h: (position.h + (key === "PageUp" ? HUE_STEP : -HUE_STEP) + 360) % 360 };
  }
  const across = key === "ArrowLeft" ? -1 : key === "ArrowRight" ? 1 : 0;
  const light = key === "ArrowDown" ? -1 : key === "ArrowUp" ? 1 : 0;
  if (across === 0 && light === 0) return null;
  return {
    h: position.h,
    s: clamp01(position.s + across * times * SATURATION_STEP),
    l: light === 0 ? position.l
      : Math.min(MAX_LIGHTNESS, Math.max(MIN_LIGHTNESS, position.l + light * times * LIGHT_STEP)),
  };
}

export function hatchLevel(score: number): number {
  return HATCH_FROM.filter((from) => score >= from).length;
}

/** 0 up to `from`, 1 from `to` on, rising softly between. */
const ramp = (value: number, from: number, to: number): number => {
  const at = clamp01((value - from) / (to - from));
  return at * at * (3 - 2 * at);
};

/** What one hue's slice is before anything is compared with it: every cell's colour as judged (colorMath
 * `samples`). Kept for every hue once worked out (some 30 KB each), whatever the checks and the other
 * colours are. */
const tables = new Map<number, Samples>();

/** The colour a cell is judged at: its middle. */
export function cellColor(column: number, row: number, hue: number): Lch {
  return spotLch(areaSpot((column + 0.5) / COLUMNS, (row + 0.5) / ROWS, hue));
}

export function hueTable(hue: number): Samples {
  let spots = tables.get(hue);
  if (spots === undefined) {
    spots = samples(COLUMNS * ROWS);
    for (let row = 0; row < ROWS; row += 1) {
      const { l } = areaSpot(0, (row + 0.5) / ROWS, hue);
      const across = stops(l, hue);
      for (let column = 0; column < COLUMNS; column += 1) {
        sample({ l, c: chromaAt((column + 0.5) / COLUMNS, across), h: hue }, spots, row * COLUMNS + column);
      }
    }
    tables.set(hue, spots);
  }
  return spots;
}

/** What the area shows over the colours: per cell how much it clashes and how dense its two sets of stripes
 * are (0..255: they come and go gradually), which of the compared colours is the most similar (-1: none),
 * and how much each of them differs. */
export interface Overlay {
  readonly levels: Uint8Array;
  readonly sparse: Uint8Array;
  readonly dense: Uint8Array;
  readonly regions: Int8Array;
  readonly distances: Float32Array;
}

export function overlay(hue: number, rules: Judge): Overlay {
  const spots = hueTable(hue);
  const cells = COLUMNS * ROWS;
  const count = rules.against.length;
  const levels = new Uint8Array(cells);
  const sparse = new Uint8Array(cells);
  const dense = new Uint8Array(cells);
  const regions = new Int8Array(cells).fill(-1);
  const distances = new Float32Array(cells * count);
  const scores = new Float32Array(cells);
  for (let at = 0; at < cells; at += 1) {
    // past the densest hatching nothing changes any more
    scores[at] = rules.score(spots, at, HATCH_FROM[2]);
    if (count > 1) regions[at] = rules.nearest(spots, at, distances, at * count);
  }
  const free = scores.slice().sort()[Math.floor(cells * BEST_SHARE)]!;
  const floor = Math.min(free, FREE_BELOW);
  for (let at = 0; at < cells; at += 1) {
    const score = scores[at]!;
    if (score <= floor && score < FREE_BELOW) continue;
    levels[at] = hatchLevel(score);
    sparse[at] = Math.round(255 * ramp(score, HATCH_FROM[0] * 0.7, HATCH_FROM[1]));
    dense[at] = Math.round(255 * ramp(score, HATCH_FROM[1], HATCH_FROM[2]));
  }
  return { levels, sparse, dense, regions, distances };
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
  readonly sparse: Uint8Array;
  readonly dense: Uint8Array;
  readonly lines: readonly number[];
}

export function slice(hue: number, rules: Judge): Slice {
  const over = overlay(hue, rules);
  return { sparse: over.sparse, dense: over.dense, lines: borders(over, rules.against.length) };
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

/** The colours of the slice as a look draws them, RGBA, COLOR_COLUMNS by COLOR_ROWS. */
export function colorRows(hue: number, mode: Mode, out: Uint8ClampedArray): void {
  for (let row = 0; row < COLOR_ROWS; row += 1) {
    const { l } = areaSpot(0, (row + 0.5) / COLOR_ROWS, hue);
    const across = stops(l, hue);
    const drawnL = adjustedL(l, mode);
    const drawnMax = maxChroma(drawnL, hue);
    for (let column = 0; column < COLOR_COLUMNS; column += 1) {
      const c = Math.min(chromaAt((column + 0.5) / COLOR_COLUMNS, across), drawnMax);
      const rgb = lchToRgb({ l: drawnL, c, h: hue });
      const at = 4 * (row * COLOR_COLUMNS + column);
      out[at] = toByte(rgb[0]);
      out[at + 1] = toByte(rgb[1]);
      out[at + 2] = toByte(rgb[2]);
      out[at + 3] = 255;
    }
  }
}

interface Surface {
  readonly canvas: HTMLCanvasElement;
  readonly pen: CanvasRenderingContext2D;
}

/** What drawing the colours and the stripes needs and is made once per canvas. */
export interface Brushes {
  readonly colors: Surface;
  readonly image: ImageData;
  /** How strong the stripes are, cell by cell: stretched over the area it gives them soft edges. */
  readonly mask: Surface;
  readonly strength: ImageData;
  /** Where one set of stripes is cut to its mask. */
  readonly layer: Surface;
  /** The two sets, sparse and dense, each a light line beside a dark one: seen on any colour. */
  readonly stripes: readonly CanvasPattern[];
}

export function brushes(context: CanvasRenderingContext2D, makeCanvas: () => HTMLCanvasElement): Brushes {
  const surface = (width: number, height: number): Surface => {
    const canvas = makeCanvas();
    canvas.width = width;
    canvas.height = height;
    const pen = canvas.getContext("2d");
    if (pen === null) throw new Error("the browser gave no 2d canvas for the colour area");
    return { canvas, pen };
  };
  const colors = surface(COLOR_COLUMNS, COLOR_ROWS);
  const mask = surface(COLUMNS, ROWS);
  const layer = surface(AREA_WIDTH, AREA_HEIGHT);
  const stripes = HATCH.map(({ period, width, ink }) => {
    const tile = surface(period, period);
    for (let y = 0; y < period; y += 1) {
      for (let x = 0; x < period; x += 1) {
        const at = (x + y) % period;
        if (at >= 2 * width) continue;
        const shade = at < width ? 255 : 0;
        tile.pen.fillStyle = `rgba(${shade}, ${shade}, ${shade}, ${ink})`;
        tile.pen.fillRect(x, y, 1, 1);
      }
    }
    const pattern = context.createPattern(tile.canvas, "repeat");
    if (pattern === null) throw new Error("the browser gave no pattern for the colour area's stripes");
    return pattern;
  });
  return { colors, image: colors.pen.createImageData(COLOR_COLUMNS, COLOR_ROWS), mask,
    strength: mask.pen.createImageData(COLUMNS, ROWS), layer, stripes };
}

/** The whole slice onto the canvas in one go, so that colours, stripes and borders always belong to the
 * same hue. Without `shade` the colours alone. */
export function drawSlice(context: CanvasRenderingContext2D, brush: Brushes, hue: number, mode: Mode,
    shade: Slice | null): void {
  colorRows(hue, mode, brush.image.data);
  brush.colors.pen.putImageData(brush.image, 0, 0);
  context.clearRect(0, 0, AREA_WIDTH, AREA_HEIGHT);
  context.drawImage(brush.colors.canvas, 0, 0, AREA_WIDTH, AREA_HEIGHT);
  if (shade === null) return;
  const { pen } = brush.layer;
  [shade.sparse, shade.dense].forEach((alpha, density) => {
    const { data } = brush.strength;
    for (let cell = 0; cell < alpha.length; cell += 1) data[4 * cell + 3] = alpha[cell]!;
    brush.mask.pen.putImageData(brush.strength, 0, 0);
    pen.globalCompositeOperation = "copy";
    pen.fillStyle = brush.stripes[density]!;
    pen.fillRect(0, 0, AREA_WIDTH, AREA_HEIGHT);
    pen.globalCompositeOperation = "destination-in";
    pen.drawImage(brush.mask.canvas, 0, 0, AREA_WIDTH, AREA_HEIGHT);
    context.drawImage(brush.layer.canvas, 0, 0);
  });
  // a light line with a dark one beside it: seen on any colour, and faint
  context.lineCap = "round";
  for (const [offset, color] of [[1, "rgba(0, 0, 0, 0.4)"], [0, "rgba(255, 255, 255, 0.45)"]] as const) {
    context.beginPath();
    for (let at = 0; at < shade.lines.length; at += 4) {
      context.moveTo(shade.lines[at]! + offset, shade.lines[at + 1]! + offset);
      context.lineTo(shade.lines[at + 2]! + offset, shade.lines[at + 3]! + offset);
    }
    context.lineWidth = 1.2;
    context.strokeStyle = color;
    context.stroke();
  }
}

/** Works out the hues' slices ahead, one at a time between the page's own work, the nearest to `from` first:
 * after a moment no hue costs anything while the slider is dragged. Returns how to stop it. */
function ahead(from: number, key: string, rules: Judge, busy: () => boolean): () => void {
  let step = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const next = (): void => {
    // a finger's frames come first, and the paint's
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

/** The first, strongest reason, and how many more there are. */
export function shortReasons(reasons: readonly string[]): string {
  const more = reasons.length - 1;
  return `${reasons[0] ?? ""}${more > 0 ? ` (and ${more} more)` : ""}`;
}

const readMode = (): Mode =>
  globalThis.document?.documentElement?.getAttribute?.("data-theme") === "light" ? "light" : "dark";

/** The look the page has now; theme.ts switches it on the root element. `look`: that one instead (in the copy
 * a light/dark change lays over the page). */
export function useMode(look?: Mode): Mode {
  const [mode, setMode] = useState<Mode>(readMode);
  useEffect(() => {
    if (typeof MutationObserver === "undefined") return undefined;
    const observer = new MutationObserver(() => setMode(readMode()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    setMode(readMode());
    return () => observer.disconnect();
  }, []);
  return look ?? mode;
}

/** A ring at the chosen spot. */
function drawRing(context: CanvasRenderingContext2D, position: Spot): void {
  const { x, y } = areaPoint(position);
  context.beginPath();
  context.arc(x * AREA_WIDTH, y * AREA_HEIGHT, 11, 0, 2 * Math.PI);
  for (const [width, color] of [[5, "#000000"], [2.5, "#ffffff"]] as const) {
    context.lineWidth = width;
    context.strokeStyle = color;
    context.stroke();
  }
}

/** How strongly each colour of these hues shows on the slice of `hue`, 0..1: the nearest few only. */
export function markStrengths(hues: readonly number[], hue: number): number[] {
  const away = hues.map((other) => Math.abs((other - hue + 540) % 360 - 180));
  const near = away.map((distance, at) => ({ distance, at })).sort((one, two) => one.distance - two.distance)
    .slice(0, MARKS);
  const strengths = hues.map(() => 0);
  for (const { distance, at } of near) {
    strengths[at] = clamp01((MARK_FAR - distance) / (MARK_FAR - MARK_NEAR));
  }
  return strengths;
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

/** "#rrggbb" of what was typed or pasted (#rgb too, with or without the #), or null. */
export function parseColor(text: string): string | null {
  const found = /^\s*#?([0-9a-f]{3}|[0-9a-f]{6})\s*$/i.exec(text)?.[1]?.toLowerCase();
  if (found === undefined) return null;
  return `#${found.length === 3 ? [...found].map((digit) => digit + digit).join("") : found}`;
}

/** Typing that no further character can turn into a code. */
const hopeless = (text: string): boolean => !/^\s*#?[0-9a-f]{0,6}\s*$/i.test(text);

/** The colour's code, to read, copy and type. Six characters count at once; three, which may be the start of
 * six, when pasted or finished with Enter. */
function CodeField(props: { readonly color: string; readonly onCode: (color: string) => void }) {
  /** What is typed, while it stands for the colour it was typed at or led to. */
  const [typed, setTyped] = useState<{ text: string; of: string; done: boolean } | null>(null);
  const live = typed !== null && typed.of === props.color ? typed : null;
  const wrong = live !== null && parseColor(live.text) === null && (live.done || hopeless(live.text));
  const note = useId();
  const read = (text: string, done: boolean): void => {
    const code = parseColor(text);
    const takes = code !== null && (done || text.trim().replace("#", "").length === 6);
    setTyped({ text, of: takes ? code : props.color, done });
    if (takes && code !== props.color) props.onCode(code);
  };
  return h("span", { className: "cp-code-field" },
    h(Tooltip, { control: true, text: "So you can use an exact colour: type or paste its code, six characters 0-9 and a-f, or three.",
      children: h("input", { type: "text", className: "cp-input", "aria-label": "Colour code",
        "aria-describedby": note, "aria-invalid": wrong ? "true" : "false", spellcheck: false,
        autocomplete: "off", autocapitalize: "off", size: 9, value: live === null ? props.color : live.text,
        onInput: (event: Event) => {
          const element = event.currentTarget as HTMLInputElement;
          read(element.value, (event as InputEvent).inputType === "insertFromPaste");
        },
        onChange: (event: Event) => read((event.currentTarget as HTMLInputElement).value, true),
        onKeyDown: (event: KeyboardEvent) => {
          if (event.key === "Enter") read((event.currentTarget as HTMLInputElement).value, true);
        },
      }) }),
    h("span", { id: note, className: "cp-code-note", "aria-live": "polite" },
      wrong ? "Not a colour code, like #2a8fa8" : ""));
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
    h(Tooltip, { text: `${tip} Lines and edges may differ a little, so that they stay visible.`,
      className: "cp-part", children: [
        h("span", { className: "cp-mode-name" }, mode === "dark" ? "Dark" : "Light"),
        h("span", { className: "cp-line" }),
        h("span", { className: "cp-button" }, "Button"),
      ] }));
}

/** What a check's button shows where the colours are not the dashboard's own (D-497, D-510): the colours that
 * get confused, fading into each other; flat blocks of light and dark only; a button that stands from its
 * words exactly as far as the check asks for (black on purple), and as far as it can in colour (black on
 * yellow). */
export const CHECK_FADES = {
  deutan: ["#b0382c", "#3d7a28"],
  protan: ["#8a2f4a", "#5d6a1c"],
  tritan: ["#1f5cc0", "#85650a"],
} as const;
export const CHECK_BLOCKS = {
  all: ["#c62828", "#8f5f00", "#2e7d32", "#1565c0", "#6a1b9a"],
  mono: ["#ffffff", "#808080", "#000000"],
} as const;
/** The black block of "no colour vision" lies at the end, past the words, which the button keeps room for. */
const MONO_END = "calc(100% - 2.25rem)";
export const CHECK_CONTRASTS = {
  // about the least there may be between words and button: 4.5:1
  contrast: { ground: "#7755ff", text: "#000000" },
  // the high contrast yellow
  high: { ground: "#ffd400", text: "#000000" },
} as const;

const SLANT = "105deg";
/** How much of its colours a check that is off keeps, in percent. */
const WEAK = 28;

/** Blocks of equal width side by side with hard, slightly slanted edges, as a CSS image. */
export function blocks(colors: readonly string[]): string {
  const at = (index: number): string => `${Math.round(index * 1000 / colors.length) / 10}%`;
  return `linear-gradient(${SLANT}, ${colors.map((color, index) => `${color} ${at(index)} ${at(index + 1)}`).join(", ")})`;
}

const fade = ([a, b]: readonly [string, string]): string => `linear-gradient(${SLANT}, ${a} 30%, ${b} 70%)`;
const weak = (color: string): string => `color-mix(in srgb, ${color} ${WEAK}%, var(--surface))`;

/** Black or white for the words on blocks side by side: one of the two for all of them where it can be read
 * on each (4.5:1), and the other one only over the blocks where it cannot. `over` is `currentColor` there and
 * the other ink elsewhere, in the blocks' own places; left out where one ink does for all. */
export function inks(colors: readonly string[]): { readonly ink: string; readonly over?: string } {
  const reads = (ink: string, color: string): boolean => contrast(ink, color) >= TEXT_CONTRAST;
  const count = (ink: string): number => colors.filter((color) => reads(ink, color)).length;
  const [ink, other] = count("#ffffff") >= count("#000000") ? ["#ffffff", "#000000"] : ["#000000", "#ffffff"];
  return count(ink) === colors.length ? { ink }
    : { ink, over: blocks(colors.map((color) => reads(ink, color) ? "currentColor" : other)) };
}

/** What a check's button wears: its fill while on, the weaker one while off, its rim, and its words. */
export interface CheckLook {
  readonly fill: string;
  readonly off: string;
  readonly rim: string;
  readonly ink: string;
  readonly over?: string;
}

export function checkLook(id: CheckId | "all", colors: readonly string[] = []): CheckLook {
  if (id === "contrast" || id === "high") {
    const { ground, text } = CHECK_CONTRASTS[id];
    return { fill: ground, off: weak(ground), rim: ground, ink: text };
  }
  if (id === "deutan" || id === "protan" || id === "tritan") {
    const [a, b] = CHECK_FADES[id];
    const fill = fade([a, b]);
    return { fill, off: fade([weak(a), weak(b)]), rim: fill, ink: "#ffffff" };
  }
  if (id === "mono") {
    const [white, grey, black] = CHECK_BLOCKS.mono;
    const bands = (a: string, b: string, c: string): string =>
      `linear-gradient(${SLANT}, ${a} 0% 40%, ${b} 40% ${MONO_END}, ${c} ${MONO_END} 100%)`;
    const fill = bands(white, grey, black);
    return { fill, off: bands(weak(white), weak(grey), weak(black)), rim: fill, ink: black };
  }
  const list = id === "all" ? CHECK_BLOCKS.all : colors;
  const fill = blocks(list);
  return { fill, off: blocks(list.map(weak)), rim: fill, ...inks(list) };
}

/** A check as a button, filled while on: its look stands for what it checks. Nothing lies between the words
 * and the button (D-510): where one ink cannot be read on every block, the words take theirs block by block. */
function CheckButton(props: { readonly id: string; readonly label: string; readonly on: boolean;
  readonly text: string; readonly press: () => void; readonly look: CheckLook }) {
  const { look } = props;
  return h(Tooltip, { control: true, text: props.text, className: "cp-check-tip",
    children: h("button", {
      type: "button",
      name: props.id,
      className: `cp-check cp-check--${props.id} flow flow--edged${look.over === undefined ? "" : " cp-check--inked"}`,
      "aria-pressed": props.on ? "true" : "false",
      onClick: props.press,
      "data-fill": look.fill,
      style: { "--fill": look.fill, "--off": look.off, "--rim": look.rim, "--flow-ink": look.ink,
        "--over": look.over ?? "none" },
    }, h("span", { className: "cp-check-label" }, props.label)) });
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
  /** Whose checks these are, over the buttons, and what that means. */
  readonly checksTitle?: string;
  readonly checksTip?: string;
  /** The colour edited as another look has it, where that is not `value` (a meaning's default). */
  readonly valueIn?: (mode: Mode) => string;
  /** The picker is its own double in the other look's copy of the page, at this spot of the live one. */
  readonly inCopy?: { readonly mode: Mode; readonly position: Spot | undefined };
}

export function ColorPicker(props: ColorPickerProps) {
  const { value, others, onChange, status = STATUS_COLORS } = props;
  const [own, setOwn] = useState<readonly CheckId[]>(DEFAULT_CHECKS);
  const checks = props.checks ?? own;
  const mode = useMode(props.inCopy?.mode);
  // the position keeps the asked-for colourfulness and the hue of greys, which the hex would lose. `from` is
  // the caller's colour it stems from: while a finger drags, `color` is ahead of it
  const at = (hex: string) => ({ from: hex, color: hex, position: spotOf(hexToLch(hex)) });
  const [held, setHeld] = useState(() => {
    const spot = props.inCopy?.position;
    return spot === undefined ? at(value) : { from: value, color: value, position: spot };
  });
  const fresh = held.from === value ? held : at(value);
  if (fresh !== held) setHeld(fresh);
  const { color, position } = fresh;
  /** What the pointer is over, while it is over the area. */
  const [told, setTold] = useState<string | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const brush = useRef<Brushes | null>(null);
  const shade = useRef<{ key: string; slice: Slice } | null>(null);
  const dragging = useRef(false);
  const sliding = useRef(false);
  const slider = useRef<HTMLInputElement>(null);
  /** The newest step of a drag, and the frame that will draw it: one drawing per frame, however many the
   * pointer's events. */
  const latest = useRef<{ color: string; position: Spot } | null>(null);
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
    shade.current = { key, slice: keptSlice(rulesKey, hue, rules) };
  }
  const { slice: drawn } = shade.current;
  // as `rules.against` is ordered: the projects, then the fixed colours
  const marks = [...others.map((other) => other.color), ...status.map((spot) => spot[mode])]
    .map((color, at) => ({ color, shade: rules.against[at]!.shade[mode], project: rules.against[at]!.project,
      name: rules.against[at]!.name, label: rules.against[at]!.label, lch: hexToLch(color) }));
  // each at a place of its own, whatever the slider says: it only fades
  const strengths = markStrengths(marks.map((mark) => mark.lch.h), position.h);

  const show = (): void => {
    frame.current = null;
    const next = latest.current;
    if (next === null) return;
    setHeld({ from: value, ...next });
    props.onPreview?.(next.color);
  };
  /** A step of a drag: shown with the next frame, told to the caller when the drag ends. */
  const follow = (next: Spot): void => {
    latest.current = { color: positionHex(next), position: next };
    if (typeof requestAnimationFrame !== "function") show();
    else frame.current ??= requestAnimationFrame(show);
  };
  const tell = (chosen: string, position: Spot): void => {
    setHeld({ from: chosen, color: chosen, position });
    if (chosen !== value) onChange(chosen);
  };
  const choose = (next: Spot): void => tell(positionHex(next), next);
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
    drawRing(context, position);
  }, [key, position.l, position.s, position.h]);
  // the browser moves the thumb itself while it is slid: writing to it then would pull it back
  useLayoutEffect(() => {
    const element = slider.current;
    if (element !== null && !sliding.current) element.value = String(Math.round(position.h) % 360);
  }, [position.h]);
  useEffect(() => (props.inCopy === undefined && typeof canvas.current?.getContext === "function"
    ? ahead(hue, rulesKey, rules, () => dragging.current || sliding.current || painting()) : undefined),
    [rulesKey]);
  // the area, the marks, the checks' looks and the words are worked out for one look: a light/dark change's
  // copy of the page gets them for its own, so the paint shows what the page shows afterwards
  const root = useRef<HTMLDivElement>(null);
  useOwnLook(root, (double, look) => {
    const there = props.valueIn?.(look);
    const same = there === undefined || there === value;
    double.replaceChildren();
    render(h(ColorPicker, { ...props, value: same ? color : there, checks,
      inCopy: { mode: look, position: same ? position : undefined } }), double);
    return () => render(null, double);
  });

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
    const spot = spotLch(areaSpot(x, y, position.h));
    const here = rules.assess(lchToRgb(spot));
    return `${likeness(spot)}${verdict(here.score, here.reasons)}`;
  };

  const pointer = (event: PointerEvent): void => {
    const box = (event.currentTarget as Element).getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width;
    const y = (event.clientY - box.top) / box.height;
    if (dragging.current) {
      follow(areaSpot(x, y, position.h));
      setTold(null);
      return;
    }
    setTold(describe(x, y));
  };

  const why = told ?? `${likeness(spotLch(position))}${verdict(assessed.score, assessed.reasons)}`;
  const all = checks.length === CHECKS.length;
  // "Status colours" and "Other projects" show the very colours, as this look draws them
  const real = (list: readonly string[]): readonly string[] => (list.length === 0 ? ["#6e6e88"] : list);
  const lookOf = (id: CheckId): CheckLook => checkLook(id,
    id === "status" ? real(status.map((spot) => spot[mode]))
      : id === "others" ? real(others.map((other) => shown(other.color, mode).fill)) : []);

  const parts = [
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
      marks.map((mark, index) => h(AreaMark, { key: mark.name, label: mark.label, shade: mark.shade,
        spot: areaPoint(spotOf(mark.lch)), strength: strengths[index]! }))),
      h("div", { className: "cp-hue" },
        h(Tooltip, { control: true, text: "Picks the hue; the area above shows all its shades. The marks below show where your other colours lie.", className: "cp-range", children: h("input", {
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
          text: assessed.reasons.length === 0 ? "No clashes with the checks that are on. Touch the area to hear what is alike."
            : `So things stay easy to tell apart: ${assessed.reasons.join("; ")}. It only warns, any colour can be taken.`,
          children: why })),
      h("div", { className: "cp-chosen" },
        h(CodeField, { color, onCode: (code) => {
          props.onGesture?.();
          setTold(null);
          tell(code, spotOf(hexToLch(code)));
        } }),
        h(Tooltip, { control: true, text: "Saves you searching: takes the colour with the fewest clashes and the most room to the others.",
          children: h("button", { type: "button", className: "button button--quiet", onClick: () => {
            const free = suggest(others, checks, status);
            props.onGesture?.();
            setTold(null);
            tell(free, spotOf(hexToLch(free)));
          } }, "Suggest a colour") }))),
    h("div", { className: "cp-side" },
      h("div", { className: "cp-checks", role: "group", "aria-label": "Checks" },
        h("h3", null, h(Tooltip, { text: `So everyone can tell colours apart: what yours is checked against. Filled checks are on.${
          props.checksTip === undefined ? "" : ` ${props.checksTip}`}`, children: props.checksTitle ?? "Checks" })),
        h(CheckButton, { id: "all", label: "All", on: all, look: checkLook("all"),
          text: `${all ? "Switches every check off." : "Switches every check on."} A check that is on hatches what fails it.`,
          press: () => setChecks(all ? [] : CHECKS.map((check) => check.id)) }),
        CHECKS.map((check) => h(CheckButton, {
          key: check.id, id: check.id, label: check.label, on: checks.includes(check.id), text: check.help,
          look: lookOf(check.id),
          press: () => setChecks(CHECKS.map((other) => other.id)
            .filter((id) => id === check.id ? !checks.includes(id) : checks.includes(id))),
        })),
        // its room is always there, so that nothing moves when it says something
        h("div", { className: "cp-unadvised", "aria-live": "polite" }, all ? null
          : note("p", "So nobody is left out: a check that is off no longer warns you about its clashes.", {},
            [h(Icon, { name: "warn" }), h("span", null,
              "Not recommended: with a check off, some people may not tell the colours apart.")]))),
      h("div", { className: "cp-example" }, h(Example, { color, mode: "dark" }),
        h(Example, { color, mode: "light" })))];
  return props.inCopy === undefined ? h("div", { ref: root, className: "cp" }, parts) : h(Fragment, null, parts);
}

/** Another colour on the area: its dot and name, at the place it has in its own hue. */
function AreaMark(props: { readonly label: string; readonly shade: string; readonly strength: number;
  readonly spot: { readonly x: number; readonly y: number } }) {
  const ref = useColors<HTMLSpanElement>({ "--x": `${props.spot.x * 100}%`, "--y": `${props.spot.y * 100}%`,
    "--o": props.strength.toFixed(2), "--dot": props.shade });
  return h("span", { ref, "aria-hidden": "true", "data-shown": props.strength > 0 ? "true" : "false",
    className: `cp-mark${props.spot.x > 0.6 ? " cp-mark--left" : ""}` },
    h("span", { className: "cp-mark-name" }, props.label));
}
