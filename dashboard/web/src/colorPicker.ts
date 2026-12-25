// The project colour picker (D-460): one hue's slice of the colour space (colourfulness across, lightness
// up), with a slider through the hues. On the slice: what clashes is hatched, the more the denser, and thin
// borders part the spots by which other colour is the most similar there. Colours are drawn as the current
// look shows them (colorMath `shades`). A clash warns and never locks. Spots no sRGB screen shows stay dark.
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import {
  adjustedL, CHECKS, DEFAULT_CHECKS, STATUS_COLORS, BACKGROUNDS, hexToLch, hexToRgb, inGamut, judge, lchToRgb,
  maxChroma, rgbToHex, shown, suggest, toByte, type CheckId, type FixedColor, type Judge, type Lch, type Mode,
  type NamedColor,
} from "./colorMath.ts";
import { Tooltip } from "./components/tooltip.ts";
import { colorName, contrast, mix } from "./projectColor.ts";

/** The area's own pixels; the style sheet stretches it to the page. */
export const AREA_WIDTH = 360;
export const AREA_HEIGHT = 264;
/** Clashes are judged once per this many pixels in each direction, similarity on a grid this much coarser
 * (and interpolated, for smooth borders): a new hue has to be drawn while a finger drags the slider. */
export const CELL = 8;
export const GRID = 12;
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
/** Other colours within this hue of the slice are dotted on it. */
const SAME_HUE = 15;
const MAX_LABELS = 5;
const CACHED_SLICES = 40;
/** A new slice gets its overlay once it has stayed this long: judging it takes longer than a frame. */
const OVERLAY_MS = 90;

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
 * over another. `regions` is a grid of region numbers, -1 where no colour exists. */
export function placeLabels(regions: readonly number[], columns: number,
    what: readonly { readonly text: string; readonly color: string }[]): AreaLabel[] {
  const rows = regions.length / columns;
  // how many steps each spot is from the edge of its region
  const depth = regions.map(() => Infinity);
  const near = (at: number): number[] => [at % columns > 0 ? at - 1 : -1,
    at % columns < columns - 1 ? at + 1 : -1, at - columns, at + columns];
  let front = regions.flatMap((region, at) => near(at).some((other) => regions[other] !== region) ? [at] : []);
  for (const at of front) depth[at] = 0;
  for (let step = 1; front.length > 0; step += 1) {
    const next: number[] = [];
    for (const at of front) {
      for (const other of near(at)) {
        if (regions[other] === regions[at] && depth[other]! > step) {
          depth[other] = step;
          next.push(other);
        }
      }
    }
    front = next;
  }
  const best = new Map<number, { at: number; size: number }>();
  regions.forEach((region, at) => {
    if (region < 0) return;
    const found = best.get(region) ?? { at, size: 0 };
    found.size += 1;
    if (depth[at]! > depth[found.at]!) found.at = at;
    best.set(region, found);
  });
  const labels: AreaLabel[] = [];
  for (const [region, { at }] of [...best].sort((one, two) => two[1].size - one[1].size)) {
    if (labels.length >= MAX_LABELS || depth[at]! < 2) continue;
    // kept far enough from the sides that the text fits
    const x = Math.min(0.8, Math.max(0.2, (at % columns + 0.5) / columns));
    const y = Math.min(0.94, Math.max(0.06, (Math.floor(at / columns) + 0.5) / rows));
    if (labels.some((other) => Math.abs(other.x - x) < 0.34 && Math.abs(other.y - y) < 0.1)) continue;
    labels.push({ ...what[region]!, x, y });
  }
  return labels;
}

/** One hue's slice as RGBA into `out` (clear where no screen colour exists, hatched where it clashes, with
 * the borders between the regions of the most similar colour), and the regions' labels. Without `rules` the
 * colours alone, which is quick enough to follow a finger. */
export function areaPixels(hue: number, mode: Mode, rules: Judge | null, out: Uint8ClampedArray): AreaLabel[] {
  const picked = (x: number, y: number): Lch => {
    const spot = areaColor(x / AREA_WIDTH, y / AREA_HEIGHT, hue);
    return { ...spot, c: Math.min(spot.c, maxChroma(spot.l, hue)) };
  };
  const columns = AREA_WIDTH / GRID + 1;
  const grid: number[][] = [];
  if (rules !== null && rules.against.length > 1) {
    for (let y = 0; y <= AREA_HEIGHT / GRID; y += 1) {
      for (let x = 0; x < columns; x += 1) {
        grid[y * columns + x] = rules.distances(lchToRgb(picked(x * GRID, y * GRID)));
      }
    }
  }
  /** The most similar colour of a spot, by the four grid points around it. */
  const region = (x: number, y: number): number => {
    if (rules === null || grid.length === 0) return 0;
    const column = Math.min(columns - 2, Math.floor(x / GRID));
    const row = Math.min(AREA_HEIGHT / GRID - 1, Math.floor(y / GRID));
    const fx = x / GRID - column;
    const fy = y / GRID - row;
    const top = row * columns + column;
    let best = 0;
    let least = Infinity;
    for (let at = 0; at < rules.against.length; at += 1) {
      const distance = (grid[top]![at]! * (1 - fx) + grid[top + 1]![at]! * fx) * (1 - fy)
        + (grid[top + columns]![at]! * (1 - fx) + grid[top + columns + 1]![at]! * fx) * fy;
      if (distance < least) {
        least = distance;
        best = at;
      }
    }
    return best;
  };

  const levels: number[] = [];
  const regions = new Int8Array(AREA_WIDTH * AREA_HEIGHT).fill(-1);
  for (let y = 0; y < AREA_HEIGHT; y += 1) {
    const { l } = areaColor(0, (y + 0.5) / AREA_HEIGHT, hue);
    // the whole row has one lightness: the edges of what exists are searched once
    const exists = maxChroma(l, hue);
    const drawnL = adjustedL(l, mode);
    const drawnMax = maxChroma(drawnL, hue);
    const shade = l < 0.55 ? 255 : 0;
    for (let x = 0; x < AREA_WIDTH; x += 1) {
      const c = (x + 0.5) / AREA_WIDTH * chromaScale(hue);
      const at = 4 * (y * AREA_WIDTH + x);
      if (c > exists) {
        out[at + 3] = 0;
        continue;
      }
      const rgb = lchToRgb({ l: drawnL, c: Math.min(c, drawnMax), h: hue });
      const cell = Math.floor(y / CELL) * (AREA_WIDTH / CELL) + Math.floor(x / CELL);
      const level = levels[cell] ??= rules === null ? 0 : hatchLevel(rules.assess(lchToRgb(picked(
        x - x % CELL + CELL / 2, y - y % CELL + CELL / 2))).score);
      const hatch = level === 0 ? null : HATCH[level - 1]!;
      const stripe = hatch !== null && (x + y) % hatch.period < hatch.width;
      for (let channel = 0; channel < 3; channel += 1) {
        const value = toByte(rgb[channel]!);
        // between the stripes the colour stays as it is; on dark colours the stripes are light
        out[at + channel] = stripe ? value * (1 - hatch.ink) + shade * hatch.ink : value;
      }
      out[at + 3] = 255;
      regions[y * AREA_WIDTH + x] = region(x + 0.5, y + 0.5);
    }
  }
  for (let y = 0; y < AREA_HEIGHT - 1; y += 1) {
    for (let x = 0; x < AREA_WIDTH - 1; x += 1) {
      const at = y * AREA_WIDTH + x;
      const own = regions[at]!;
      const other = [regions[at + 1]!, regions[at + AREA_WIDTH]!].find((next) => next >= 0 && next !== own);
      if (own < 0 || other === undefined) continue;
      // a light line with a dark one beside it: seen on any colour
      for (const [pixel, value] of [[at, 255], [at + 1, 0]] as const) {
        for (let channel = 0; channel < 3; channel += 1) {
          out[4 * pixel + channel] = out[4 * pixel + channel]! * 0.3 + value * 0.7;
        }
      }
    }
  }
  if (rules === null || rules.against.length === 0) return [];
  const coarse = 4;
  const sampled: number[] = [];
  for (let y = coarse / 2; y < AREA_HEIGHT; y += coarse) {
    for (let x = coarse / 2; x < AREA_WIDTH; x += coarse) sampled.push(regions[y * AREA_WIDTH + x]!);
  }
  return placeLabels(sampled, AREA_WIDTH / coarse,
    rules.against.map((other) => ({ text: other.label, color: other.shade[mode] })));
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

interface Slice {
  readonly image: ImageData;
  readonly labels: AreaLabel[];
}

export interface ColorPickerProps {
  /** "#rrggbb" */
  readonly value: string;
  /** The other projects' colours. */
  readonly others: readonly NamedColor[];
  readonly onChange: (color: string) => void;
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
  // the position keeps the asked-for colourfulness and the hue of greys, which the hex would lose
  const [held, setHeld] = useState(() => ({ value, position: hexToLch(value) }));
  const position = held.value === value ? held.position : hexToLch(value);
  if (held.value !== value) setHeld({ value, position });
  /** What the pointer is over, while it is over the area. */
  const [over, setOver] = useState<string | null>(null);
  const [labels, setLabels] = useState<readonly AreaLabel[]>([]);
  const canvas = useRef<HTMLCanvasElement>(null);
  const slices = useRef(new Map<string, Slice>());
  const dragging = useRef(false);
  const whyId = useId();

  const rules = judge(others, checks, status);
  const assessed = rules.assess(hexToRgb(value));
  const hue = Math.round(position.h / 2) * 2 % 360;
  const key = JSON.stringify([hue, mode, others, checks, status]);
  // as `rules.against` is ordered: the projects, then the fixed colours
  const marks = [...others.map((other) => other.color), ...status.map((spot) => spot[mode])]
    .map((color, at) => ({ color, shade: rules.against[at]!.shade[mode], project: rules.against[at]!.project,
      name: rules.against[at]!.name }));

  const choose = (next: Lch): void => {
    const color = positionHex(next);
    setHeld({ value: color, position: next });
    if (color !== value) onChange(color);
  };
  const setChecks = (next: CheckId[]): void => {
    setOwn(next);
    props.onChecksChange?.(next);
  };

  useEffect(() => {
    const element = canvas.current;
    // the tests' DOM draws nothing
    if (element === null || typeof element.getContext !== "function") return undefined;
    let pause: ReturnType<typeof setTimeout> | undefined;
    const frame = requestAnimationFrame(() => {
      const context = element.getContext("2d");
      if (context === null) throw new Error("the browser gave no 2d canvas for the colour area");
      const draw = (slice: Slice): void => {
        context.putImageData(slice.image, 0, 0);
        drawMarks(context, marks, position);
        setLabels(slice.labels);
      };
      const paint = (overlay: Judge | null): Slice => {
        const image = context.createImageData(AREA_WIDTH, AREA_HEIGHT);
        return { image, labels: areaPixels(hue, mode, overlay, image.data) };
      };
      const known = slices.current.get(key);
      if (known !== undefined) {
        draw(known);
        return;
      }
      draw(paint(null));
      pause = setTimeout(() => {
        const slice = paint(rules);
        const oldest = slices.current.keys().next().value;
        if (slices.current.size >= CACHED_SLICES && oldest !== undefined) slices.current.delete(oldest);
        slices.current.set(key, slice);
        draw(slice);
      }, OVERLAY_MS);
    });
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(pause);
    };
    // only when what is drawn changes: setting the labels redraws the page, which must not restart the wait
  }, [key, position.l, position.c, position.h]);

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
        choose(next);
        setOver(null);
        return;
      }
    }
    setOver(describe(x, y));
  };

  const why = over ?? `${likeness(position)}${verdict(assessed.score, assessed.reasons)}`;
  const all = checks.length === CHECKS.length;
  const lift = (): void => { dragging.current = false; };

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
          setOver(null);
          choose(next);
        },
        onPointerDown: (event: PointerEvent) => {
          dragging.current = true;
          props.onGesture?.();
          (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
          pointer(event);
        },
        onPointerMove: pointer,
        onPointerUp: lift,
        onPointerCancel: lift,
        // a finger that lifts "leaves" too: what it was told stays
        onPointerLeave: (event: PointerEvent) => { if (event.pointerType === "mouse") setOver(null); },
      },
      h("canvas", { ref: canvas, className: "cp-canvas", width: AREA_WIDTH, height: AREA_HEIGHT,
        "aria-hidden": "true" }),
      labels.map((label) => h(AreaName, { key: label.text, label }))),
      h("div", { className: "cp-hue" },
        h(Tooltip, { control: true, short: "Which hue: the area above shows all colours of it.",
          verbose: "Slide through the hues. The marks below show where the other colours lie: dots for projects, "
            + "squares for the fixed ones.", className: "cp-range", children: h("input", {
            type: "range",
            min: 0,
            max: 359,
            step: 1,
            value: String(Math.round(position.h) % 360),
            "aria-label": "Hue",
            "aria-valuetext": `${Math.round(position.h)} degrees, ${colorName(value)}`,
            onPointerDown: () => props.onGesture?.(),
            onKeyDown: (event: KeyboardEvent) => { if (!event.repeat) props.onGesture?.(); },
            onInput: (event: Event) => {
              setOver(null);
              choose({ ...position, h: Number((event.currentTarget as HTMLInputElement).value) });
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
        className: over === null && assessed.score >= SMALL_CLASH ? "cp-why cp-why--clash" : "cp-why" },
        h(Tooltip, {
          short: assessed.reasons.length === 0 ? "No clashes with the checks that are on."
            : `All clashes of the chosen colour: ${assessed.reasons.join("; ")}.`,
          verbose: "Touch a spot of the area to hear what is most similar there and what would clash. A clash only "
            + "warns: any colour can be taken.",
          children: why })),
      h("div", { className: "cp-chosen" },
        h(Tooltip, { short: "The chosen colour's code.", verbose: "The colour as picked; each look draws it a little "
          + "lighter or darker so that it looks the same.", children: h("code", null, value) }),
        h(Tooltip, { control: true, short: "Picks the colour with the fewest clashes.",
          verbose: "Takes the colour with the least and weakest clashes under the checks that are on, and the most "
            + "room to the others. A new project gets its colour the same way.",
          children: h("button", { type: "button", className: "button button--quiet", onClick: () => {
            const color = suggest(others, checks, status);
            props.onGesture?.();
            setOver(null);
            setHeld({ value: color, position: hexToLch(color) });
            onChange(color);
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
      h("div", { className: "cp-example" }, h(Example, { color: value, mode: "dark" }),
        h(Example, { color: value, mode: "light" }))));
}

/** A region's name on the area, at its place. */
function AreaName({ label }: { readonly label: AreaLabel }) {
  const ref = useColors<HTMLSpanElement>({ "--x": `${label.x * 100}%`, "--y": `${label.y * 100}%`,
    "--dot": label.color });
  return h("span", { ref, className: "cp-label", "aria-hidden": "true" }, label.text);
}
