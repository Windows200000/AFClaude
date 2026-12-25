// The colour math of the project colour picker (D-460): OKLCH (Björn Ottosson's OKLab), WCAG 2 contrast,
// colour blindness simulation and the clash checks. Own code instead of a library: culori, the smallest
// fit, is some 6 KB gzipped even tree-shaken, for what is a few matrices here (D-292).

/** A colour in OKLCH: lightness 0..1, colourfulness (chroma) 0..about 0.32, hue in degrees. */
export interface Lch {
  readonly l: number;
  readonly c: number;
  readonly h: number;
}

/** Linear-light sRGB, each 0..1 inside the gamut. */
export type Rgb = readonly [number, number, number];

type Lab = readonly [number, number, number];

export interface NamedColor {
  readonly name: string;
  readonly color: string;
}

export type Mode = "dark" | "light";

/** The page backgrounds of the two looks (styles.css `--bg`; theme.ts THEME_COLORS). */
export const BACKGROUNDS: Readonly<Record<Mode, string>> = { dark: "#0d0d12", light: "#f4f4f8" };

/** A colour that carries a meaning and is not picked: as each look draws it (styles.css). `name` is what a
 * clash says, `label` what the colour is for. */
export interface FixedColor extends Readonly<Record<Mode, string>> {
  readonly name: string;
  readonly label: string;
}

/** What a project colour must not be mistaken for: the status colours and the app's purple. */
export const STATUS_COLORS: readonly FixedColor[] = [
  { name: "the green for done", label: "done", dark: "#22c55e", light: "#15803d" },
  { name: "the amber for warnings", label: "warnings", dark: "#f59e0b", light: "#b45309" },
  { name: "the red for errors", label: "errors", dark: "#ef4444", light: "#d32020" },
  { name: "AFClaude's own purple", label: "AFClaude itself", dark: "#7654ff", light: "#6a45ef" },
];

export type CheckId = "others" | "status" | "deutan" | "protan" | "tritan" | "mono" | "contrast" | "high";

/** `weight`: how much a failure of the check counts when colours are ranked, by how many readers it
 * concerns (red-green with weak green about 6 % of men, with weak red 2 %, blue-yellow and no colour vision
 * very few). */
export const CHECKS: readonly { readonly id: CheckId; readonly label: string; readonly weight: number;
  readonly help: string; readonly term: string }[] = [
  { id: "others", label: "Other projects", weight: 1, help: "Too close to another project's colour.",
    term: "Compared in OKLab, lightness counting half." },
  { id: "status", label: "Status colours", weight: 1, help: "Looks like a colour that tells a state, or like the app's own.",
    term: "The colours that carry a meaning." },
  { id: "deutan", label: "Red-green, weak green", weight: 0.8, help: "The most common colour blindness: compared "
    + "as seen with weak green.", term: "Deutan (deuteranopia), simulated after Machado et al. 2009." },
  { id: "protan", label: "Red-green, weak red", weight: 0.5, help: "Red-green colour blindness with weak red.",
    term: "Protan (protanopia), simulated after Machado et al. 2009." },
  { id: "tritan", label: "Blue-yellow", weight: 0.25, help: "Blue and yellow get confused. Rare.",
    term: "Tritan (tritanopia), simulated after Machado et al. 2009." },
  { id: "mono", label: "No colour vision", weight: 0.15, help: "Only light and dark left to tell projects apart.",
    term: "Monochromacy (achromatopsia): luminance only." },
  { id: "contrast", label: "Contrast", weight: 1.5, help: "Readable for most people: text 4.5:1 and lines 3:1 "
    + "on the dark and the light background.", term: "WCAG 2.2, 1.4.3 and 1.4.11." },
  { id: "high", label: "High contrast", weight: 0.3, help: "Clearly stronger, 7:1, for people who see poorly or "
    + "in bright sunlight.",
    term: "WCAG 2.2, 1.4.6." },
];

/** Every check is on until switched off. */
export const DEFAULT_CHECKS: readonly CheckId[] = CHECKS.map((check) => check.id);

/** Projects nearer than this look alike in a small mark: about four times a just visible difference, and
 * some 40 degrees of hue at a medium colourfulness, which still leaves room for about nine projects. */
export const PROJECT_DISTANCE = 0.08;
/** Somewhat tighter for status colours: they always come with their place and shape, and four of them at
 * the project distance would take most of the hue circle. */
export const STATUS_DISTANCE = 0.07;
/** Under colour blindness every difference shrinks; below this two colours are practically the same. */
export const BLIND_DISTANCE = 0.06;
/** Lightness counts half when two colours are compared with full colour vision: the app shifts it per
 * look (shades), so hue and colourfulness have to carry a project's identity. */
export const LIGHTNESS_WEIGHT = 0.5;
/** How far a project's colour may be made lighter (dark look) or darker (light look) and still count as that
 * colour: the contrast checks flag what would need more. Without a limit every colour would pass any check;
 * without any shift none could pass 4.5:1 on both backgrounds. */
export const TINT_MAX_SHIFT = 0.18;
/** WCAG 2.2: 1.4.3 text, 1.4.11 lines and marks, 1.4.6 enhanced text. */
export const TEXT_CONTRAST = 4.5;
export const LINE_CONTRAST = 3;
export const HIGH_CONTRAST = 7;

/** The linear value of each of the screen's 256 steps. */
const LINEAR = Float64Array.from({ length: 256 }, (_, byte) => {
  const value = byte / 255;
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
});

export function hexToRgb(hex: string): Rgb {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
  if (match === null) throw new Error(`not a #rrggbb colour: ${hex}`);
  const channel = (part: string | undefined): number => LINEAR[parseInt(part ?? "", 16)]!;
  return [channel(match[1]), channel(match[2]), channel(match[3])];
}

const STEPS = 4095;
/** The sRGB curve as a table: a power per channel and pixel is too slow while a finger drags. */
const BYTES = Uint8Array.from({ length: STEPS + 1 }, (_, at) => {
  const value = at / STEPS;
  return Math.round(255 * (value <= 0.0031308 ? 12.92 * value : 1.055 * value ** (1 / 2.4) - 0.055));
});

/** 0..255, the nearest a screen can show. */
export function toByte(linear: number): number {
  return BYTES[Math.round(Math.min(1, Math.max(0, linear)) * STEPS)]!;
}

export function rgbToHex(rgb: Rgb): string {
  return `#${rgb.map((v) => toByte(v).toString(16).padStart(2, "0")).join("")}`;
}

export function rgbToLab([r, g, b]: Rgb): Lab {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
}

/** May lie outside 0..1: then no sRGB screen can show the colour. */
export function lchToRgb({ l, c, h }: Lch): Rgb {
  const a = c * Math.cos(h * Math.PI / 180);
  const b = c * Math.sin(h * Math.PI / 180);
  const lms0 = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const lms1 = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const lms2 = (l - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * lms0 - 3.3077115913 * lms1 + 0.2309699292 * lms2,
    -1.2684380046 * lms0 + 2.6097574011 * lms1 - 0.3413193965 * lms2,
    -0.0041960863 * lms0 - 0.7034186147 * lms1 + 1.707614701 * lms2];
}

export function hexToLch(hex: string): Lch {
  const [l, a, b] = rgbToLab(hexToRgb(hex));
  return { l, c: Math.hypot(a, b), h: (Math.atan2(b, a) * 180 / Math.PI + 360) % 360 };
}

/** Half a step of the 8-bit screen at the edge, so that a colour read from a hex stays inside. */
const EDGE = 0.0005;

export function inGamut(rgb: Rgb): boolean {
  return rgb[0] >= -EDGE && rgb[0] <= 1 + EDGE && rgb[1] >= -EDGE && rgb[1] <= 1 + EDGE
    && rgb[2] >= -EDGE && rgb[2] <= 1 + EDGE;
}

/** The last hue's answers: a slice of the picker asks for the same few lightnesses again and again. */
const edges = new Map<number, number>();
let edgeHue = NaN;

/** The most colourful an sRGB screen shows at this lightness and hue. */
export function maxChroma(l: number, h: number): number {
  if (h !== edgeHue || edges.size > 4000) {
    edges.clear();
    edgeHue = h;
  }
  const known = edges.get(l);
  if (known !== undefined) return known;
  let low = 0;
  let high = 0.4;
  for (let step = 0; step < 16; step += 1) {
    const mid = (low + high) / 2;
    if (inGamut(lchToRgb({ l, c: mid, h }))) low = mid;
    else high = mid;
  }
  edges.set(l, low);
  return low;
}

export function luminance([r, g, b]: Rgb): number {
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(one: Rgb, other: Rgb): number {
  const a = luminance(one) + 0.05;
  const b = luminance(other) + 0.05;
  return a > b ? a / b : b / a;
}

/** The colour moved `shift` towards what reads better on that look's background, as colourful as the
 * screen still allows there. */
function shifted(lch: Lch, mode: Mode, shift: number): Rgb {
  const l = Math.min(1, Math.max(0, lch.l + (mode === "dark" ? shift : -shift)));
  const rgb = lchToRgb({ l, c: lch.c, h: lch.h });
  // the search only when it is needed: this runs for every spot of the picker's area
  return inGamut(rgb) ? rgb : lchToRgb({ l, c: maxChroma(l, lch.h), h: lch.h });
}

// Simultaneous contrast: the same colour looks darker on a light background and lighter on a dark one.
// Model: CIECAM02's background term (CIE 159:2004; Moroney et al., "The CIECAM02 Color Appearance Model",
// CIC10, 2002): lightness J = 100 (A/Aw)^(c z) with z = 1.48 + sqrt(Yb/Yw). Keeping J equal to what the
// colour has on the model's usual mid grey gives A' = A^(z_reference/z_background). The surround c stays (the
// same screen in the same room), and OKLab's L stands in for A/Aw, which is why only a share of it is taken.
const GREY_BACKGROUND = 0.2; // Yb/Yw of the reference viewing condition
const Z_BASE = 1.48;
/** The share of the modelled shift that is applied: the full one (made for patches on a surround the eye has
 * adapted to) overdoes it for a few buttons and lines on a page. About 0.03 in L for a medium colour. */
export const ADJUST_STRENGTH = 0.5;

/** The exponent for OKLab lightness that makes a colour look the same on this look's background: above 1
 * (darker) on the dark one, below 1 (lighter) on the light one. */
export function adjustExponent(mode: Mode): number {
  const z = (background: number): number => Z_BASE + Math.sqrt(background);
  const full = z(GREY_BACKGROUND) / z(luminance(hexToRgb(BACKGROUNDS[mode])));
  return 1 + ADJUST_STRENGTH * (full - 1);
}

/** The lines and marks of a look are measured against its page and its raised surface (styles.css
 * `--surface-2`). */
export const SURFACES: Readonly<Record<Mode, string>> = { dark: "#1f1f2a", light: "#efeff5" };

/** As colourful as asked, or as the screen still allows at that lightness. */
function reachable(l: number, c: number, h: number): Rgb {
  const rgb = lchToRgb({ l, c, h });
  // the search only when it is needed: this runs for every spot of the picker's area
  return inGamut(rgb) ? rgb : lchToRgb({ l, c: maxChroma(l, h), h });
}

export interface Shades {
  /** For fills and large areas: looks like the picked colour on this look's background. Black or white
   * reads on it at 4.5:1 or more, whatever it is. */
  readonly fill: Rgb;
  /** For lines, edges and marks: the same, but legibility wins: moved until it is 3:1 on the look's
   * backgrounds. */
  readonly line: Rgb;
}

/** The lightness a look draws a picked lightness with. */
export function adjustedL(l: number, mode: Mode): number {
  return Math.min(1, Math.max(0, l)) ** adjustExponent(mode);
}

const BACKS: Readonly<Record<Mode, readonly Rgb[]>> = {
  dark: [hexToRgb(BACKGROUNDS.dark), hexToRgb(SURFACES.dark)],
  light: [hexToRgb(BACKGROUNDS.light), hexToRgb(SURFACES.light)],
};

/** A picked colour as a look shows it: the one place every screen and every check gets it from. */
export function shades(lch: Lch, mode: Mode): Shades {
  const start = adjustedL(lch.l, mode);
  const fill = reachable(start, lch.c, lch.h);
  const backs = BACKS[mode];
  // judged as the screen gets it: rounding to 8 bits can take the last hundredth of the 3:1
  const reads = (rgb: Rgb): boolean => {
    const whole: Rgb = [LINEAR[toByte(rgb[0])]!, LINEAR[toByte(rgb[1])]!, LINEAR[toByte(rgb[2])]!];
    return backs.every((back) => contrast(whole, back) >= LINE_CONTRAST);
  };
  let line = fill;
  const way = mode === "dark" ? 1 : -1;
  // as far as it takes: whether that is still the picked colour is the contrast check's to say
  for (let l = start + way * 0.01; !reads(line) && l > 0 && l < 1; l += way * 0.01) {
    line = reachable(l, lch.c, lch.h);
  }
  return { fill, line };
}

/** `shades` of a "#rrggbb", as "#rrggbb". */
export function shown(hex: string, mode: Mode): { readonly fill: string; readonly line: string } {
  const { fill, line } = shades(hexToLch(hex), mode);
  return { fill: rgbToHex(fill), line: rgbToHex(line) };
}

// Machado, Oliveira and Fernandes, "A Physiologically-based Model for Simulation of Color Vision
// Deficiency", IEEE TVCG 15(6), 2009: the matrices for severity 1.0, applied to linear sRGB.
const MACHADO = {
  protan: [0.152286, 1.052583, -0.204868, 0.114503, 0.786281, 0.099216, -0.003882, -0.048116, 1.051998],
  deutan: [0.367322, 0.860646, -0.227968, 0.280085, 0.672501, 0.047413, -0.01182, 0.04294, 0.968881],
  tritan: [1.255528, -0.076749, -0.178779, -0.078411, 0.930809, 0.147602, 0.004733, 0.691367, 0.3039],
} as const;

export type Vision = "protan" | "deutan" | "tritan" | "mono";

/** How the colour looks with that condition; "mono" keeps the luminance only. */
export function simulate(rgb: Rgb, vision: Vision): Rgb {
  const clamp = (v: number): number => Math.min(1, Math.max(0, v));
  if (vision === "mono") {
    const y = clamp(luminance(rgb));
    return [y, y, y];
  }
  const m = MACHADO[vision];
  const row = (at: 0 | 3 | 6): number => clamp(m[at] * rgb[0] + m[at + 1]! * rgb[1] + m[at + 2]! * rgb[2]);
  return [row(0), row(3), row(6)];
}

const BLIND: readonly { readonly id: Vision; readonly words: string }[] = [
  { id: "deutan", words: "with red-green colour blindness, weak green" },
  { id: "protan", words: "with red-green colour blindness, weak red" },
  { id: "tritan", words: "with blue-yellow colour blindness" },
  { id: "mono", words: "without colour vision" },
];

/** "a", "a and b", "a, b and c" */
function listed(names: readonly string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

export const MODES: readonly Mode[] = ["dark", "light"];

/** What is known about colours before anything is compared with them, `count` spots side by side, so that
 * the picker can work it out once per hue: per spot the colours the looks draw (dark fill, dark line, light
 * fill, light line; 8 bits, as the screen gets them) and the best contrast on each background. */
export interface Samples {
  readonly rgb: Uint8Array;
  readonly best: Float32Array;
}

const DRAWN = 4;

export function samples(count: number): Samples {
  return { rgb: new Uint8Array(count * DRAWN * 3), best: new Float32Array(count * 2) };
}

export function sample(lch: Lch, into: Samples, at: number): void {
  let to = at * DRAWN * 3;
  for (let mode = 0; mode < 2; mode += 1) {
    const look = MODES[mode]!;
    const { fill, line } = shades(lch, look);
    for (const rgb of [fill, line]) {
      into.rgb[to] = toByte(rgb[0]);
      into.rgb[to + 1] = toByte(rgb[1]);
      into.rgb[to + 2] = toByte(rgb[2]);
      to += 3;
    }
    const l = Math.min(1, Math.max(0, lch.l + (mode === 0 ? TINT_MAX_SHIFT : -TINT_MAX_SHIFT)));
    into.best[at * 2 + mode] = contrast(reachable(l, lch.c, lch.h), BACKS[look][0]!);
  }
}

/** The ways a colour is seen: with full colour vision, then as BLIND lists them. */
const SEEN = BLIND.length + 1;
const MATRICES = BLIND.map(({ id }) => id === "mono" ? null : MACHADO[id]);

/** Writes the OKLab of a linear colour as seen in way `seen` (0: full vision) to `out` at `to`. */
function see(r: number, g: number, b: number, seen: number, out: Float64Array, to: number): void {
  if (seen > 0) {
    const m = MATRICES[seen - 1];
    if (m === null || m === undefined) {
      const y = Math.min(1, Math.max(0, 0.2126 * r + 0.7152 * g + 0.0722 * b));
      r = g = b = y;
    } else {
      const x = m[0] * r + m[1] * g + m[2] * b;
      const y = m[3] * r + m[4] * g + m[5] * b;
      const z = m[6] * r + m[7] * g + m[8] * b;
      r = x < 0 ? 0 : x > 1 ? 1 : x;
      g = y < 0 ? 0 : y > 1 ? 1 : y;
      b = z < 0 ? 0 : z > 1 ? 1 : z;
    }
  }
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  out[to] = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  out[to + 1] = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  out[to + 2] = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
}

/** A colour as both looks draw it, ready to be compared: per look one or two drawn colours (fill and line),
 * each in every way of seeing, worked out when first asked for. */
class Seen {
  readonly labs = new Float64Array(DRAWN * SEEN * 3);
  private readonly linear = new Float64Array(DRAWN * 3);
  /** Per look: its first drawn colour and how many differ. */
  readonly count = [1, 1];
  private have = 0;

  load(rgb: Uint8Array, from: number): void {
    for (let at = 0; at < DRAWN * 3; at += 1) this.linear[at] = LINEAR[rgb[from + at]!]!;
    for (let mode = 0; mode < 2; mode += 1) {
      const fill = from + mode * 6;
      this.count[mode] = rgb[fill] === rgb[fill + 3] && rgb[fill + 1] === rgb[fill + 4]
        && rgb[fill + 2] === rgb[fill + 5] ? 1 : 2;
    }
    this.have = 0;
    this.need(0);
  }

  need(seen: number): void {
    if ((this.have & (1 << seen)) !== 0) return;
    this.have |= 1 << seen;
    const linear = this.linear;
    for (let mode = 0; mode < 2; mode += 1) {
      for (let one = 0; one < this.count[mode]!; one += 1) {
        const at = mode * 2 + one;
        see(linear[at * 3]!, linear[at * 3 + 1]!, linear[at * 3 + 2]!, seen, this.labs, (at * SEEN + seen) * 3);
      }
    }
  }
}

/** The least squared distance between any way the one is drawn in a look and any way the other is, as seen
 * in way `seen` (0: full colour vision, lightness counting half). */
function between(mine: Seen, theirs: Seen, mode: number, seen: number): number {
  const weight = seen === 0 ? LIGHTNESS_WEIGHT : 1;
  const a = mine.labs;
  const b = theirs.labs;
  let least = Infinity;
  for (let one = 0; one < mine.count[mode]!; one += 1) {
    const i = ((mode * 2 + one) * SEEN + seen) * 3;
    for (let two = 0; two < theirs.count[mode]!; two += 1) {
      const j = ((mode * 2 + two) * SEEN + seen) * 3;
      const dl = weight * (a[i]! - b[j]!);
      const da = a[i + 1]! - b[j + 1]!;
      const db = a[i + 2]! - b[j + 2]!;
      const squared = dl * dl + da * da + db * db;
      if (squared < least) least = squared;
    }
  }
  return least;
}

/** A colour that others are compared with: what it is for and the colour each look draws it with. */
export interface Compared {
  readonly name: string;
  readonly label: string;
  readonly project: boolean;
  readonly shade: Readonly<Record<Mode, string>>;
}

export interface Assessment {
  /** Why the colour clashes, in plain words, the strongest first; empty if it doesn't. A reason that holds
   * in one look only says which. */
  readonly reasons: readonly string[];
  /** How much clashes: 0 for none, more for more and for stronger ones. */
  readonly score: number;
}

export interface Judge {
  readonly assess: (rgb: Rgb) => Assessment;
  readonly reasons: (rgb: Rgb) => readonly string[];
  /** `assess`'s score of a sampled spot, without the words. From `enough` on it may stop counting. */
  readonly score: (spots: Samples, at: number, enough?: number) => number;
  /** How far it is from the nearest other colour, as the active checks see it. */
  readonly room: (rgb: Rgb) => number;
  /** The colours it is compared with, the projects first. */
  readonly against: readonly Compared[];
  /** How unlike each of them it is, in the look where the two are closest (with full colour vision). */
  readonly distances: (rgb: Rgb) => number[];
  /** The same of a sampled spot, into `out` from `to` on; returns which of them is the nearest (-1: none). */
  readonly nearest: (spots: Samples, at: number, out: Float32Array, to: number) => number;
}

/** How much a pair within `limit` of each other counts: even a near miss a third, the same colour fully. */
const strength = (distance: number, limit: number): number => 0.35 + 0.65 * (1 - distance / limit);

/** The active checks against these colours, each compared as each look shows it. The others are converted
 * once, so that a whole area of colours can be judged while a finger drags. */
export function judge(others: readonly NamedColor[], checks: readonly CheckId[],
    status: readonly FixedColor[] = STATUS_COLORS): Judge {
  const on = new Set(checks);
  const weight = new Map(CHECKS.map((check) => [check.id, check.weight]));
  /** A score counts against the strongest check that is on, so that a check alone, however rare what it is
   * about, is as loud as the others. */
  const scale = Math.min(1, Math.max(0, ...checks.map((id) => weight.get(id)!))) || 1;

  const seenAll = (rgb: Uint8Array): Seen => {
    const seen = new Seen();
    seen.load(rgb, 0);
    for (let way = 1; way < SEEN; way += 1) seen.need(way);
    return seen;
  };
  const spot = samples(1);
  const against = [
    ...others.map((other) => {
      sample(hexToLch(other.color), spot, 0);
      return { name: other.name, label: other.name, project: true,
        shade: { dark: shown(other.color, "dark").fill, light: shown(other.color, "light").fill },
        seen: seenAll(spot.rgb) };
    }),
    ...status.map((other) => {
      const bytes = new Uint8Array(DRAWN * 3);
      [other.dark, other.dark, other.light, other.light].forEach((hex, at) => {
        for (let channel = 0; channel < 3; channel += 1) {
          bytes[at * 3 + channel] = parseInt(hex.slice(1 + channel * 2, 3 + channel * 2), 16);
        }
      });
      return { name: other.name, label: other.label, project: false,
        shade: { dark: other.dark, light: other.light }, seen: seenAll(bytes) };
    }),
  ];
  const active = BLIND.map((vision, at) => ({ ...vision, way: at + 1 })).filter((vision) => on.has(vision.id));
  // blindness alone compares with everything; with "others"/"status" off, their plain likeness is not asked
  const compared = (project: boolean): boolean => on.has(project ? "others" : "status") || active.length > 0;

  const mine = new Seen();
  /** Which colours already clash with full colour vision: not told again as a blindness's. */
  const near = new Uint8Array(against.length);
  const projects = on.has("others");
  const fixed = on.has("status");
  const groups = new Float64Array(4);
  const names: string[][] = [[], [], [], []];
  const looks = (mask: number): string => mask === 3 ? "" : ` in ${mask === 1 ? "dark" : "light"} mode`;

  const contrasts = on.has("contrast") || on.has("high");
  /** Per look how much its contrast falls short, and whether that is the high contrast's only. */
  const poor = new Float64Array(2);
  const onlyHigh = [false, false];

  /** The score of a sampled spot, and into `found` the reasons. Without `found` it stops counting once
   * `enough` is reached: this runs for every cell of the picker's area while a finger drags, so it allocates
   * nothing then. */
  const evaluate = (spots: Samples, at: number, enough: number,
      found: { text: string; severity: number }[] | null): number => {
    let short = 0;
    for (let mode = 0; mode < 2; mode += 1) {
      poor[mode] = 0;
      if (!contrasts) continue;
      const best = spots.best[at * 2 + mode]!;
      if (on.has("contrast") && best < TEXT_CONTRAST) {
        onlyHigh[mode] = false;
        poor[mode] = weight.get("contrast")! * strength(best - 1, TEXT_CONTRAST - 1);
      } else if (on.has("high") && best < HIGH_CONTRAST) {
        onlyHigh[mode] = true;
        poor[mode] = weight.get("high")! * strength(best - 1, HIGH_CONTRAST - 1);
      }
      short += poor[mode]! / scale;
    }
    const stop = found === null ? enough : Infinity;
    if (short >= stop) return short;
    let score = 0;
    mine.load(spots.rgb, at * DRAWN * 3);
    near.fill(0);
    for (let index = 0; index < against.length; index += 1) {
      const other = against[index]!;
      if (!(other.project ? projects : fixed)) continue;
      const limit = other.project ? PROJECT_DISTANCE : STATUS_DISTANCE;
      let mask = 0;
      let least = Infinity;
      for (let mode = 0; mode < 2; mode += 1) {
        const squared = between(mine, other.seen, mode, 0);
        if (squared >= limit * limit) continue;
        mask |= 1 << mode;
        if (squared < least) least = squared;
      }
      if (mask === 0) continue;
      near[index] = 1;
      const severity = weight.get(other.project ? "others" : "status")! * strength(Math.sqrt(least), limit);
      score += severity / scale;
      found?.push({ text: `${other.project ? "too close to" : "looks like"} ${other.name}${looks(mask)}`,
        severity });
      if (score + short >= stop) return score + short;
    }
    for (const vision of active) {
      mine.need(vision.way);
      const heavy = weight.get(vision.id)!;
      // grouped by the looks it holds in, so that one reason names them all
      groups[1] = groups[2] = groups[3] = 0;
      let order = 0;
      let so = score + short;
      for (let index = 0; index < against.length; index += 1) {
        const other = against[index]!;
        // without any colour vision the fixed colours are a handful of greys over the whole usable range,
        // which no project could keep clear of; they always come with a word or a shape (STATUS_DISTANCE)
        if (near[index] === 1 || (vision.id === "mono" && !other.project)) continue;
        let mask = 0;
        let least = Infinity;
        for (let mode = 0; mode < 2; mode += 1) {
          const squared = between(mine, other.seen, mode, vision.way);
          if (squared >= BLIND_DISTANCE * BLIND_DISTANCE) continue;
          mask |= 1 << mode;
          if (squared < least) least = squared;
        }
        if (mask === 0) continue;
        const strongest = strength(Math.sqrt(least), BLIND_DISTANCE);
        // the groups in the order they were found in, two bits each
        if (groups[mask] === 0) order = order * 4 + mask;
        groups[mask]! += strongest;
        so += heavy * strongest / scale;
        if (so >= stop) return so;
        if (found !== null) names[mask]!.push(other.name);
      }
      for (let shift = 4; shift >= 0; shift -= 2) {
        const mask = (order >> shift) & 3;
        if (mask === 0) continue;
        const severity = heavy * groups[mask]!;
        score += severity / scale;
        if (found === null) continue;
        found.push({ text: `looks like ${listed(names[mask]!)} ${vision.words}${looks(mask)}`, severity });
        names[mask]!.length = 0;
      }
    }
    for (let mode = 0; mode < 2; mode += 1) {
      const severity = poor[mode]!;
      if (severity === 0) continue;
      score += severity / scale;
      found?.push({ text: onlyHigh[mode] ? `not high contrast on ${MODES[mode]}`
        : `hard to ${spots.best[at * 2 + mode]! < LINE_CONTRAST ? "see" : "read"} on ${MODES[mode]}`, severity });
    }
    return score;
  };

  const of = (rgb: Rgb): void => {
    const [l, a, b] = rgbToLab(rgb);
    sample({ l, c: Math.hypot(a, b), h: Math.atan2(b, a) * 180 / Math.PI }, spot, 0);
  };
  const assess = (rgb: Rgb): Assessment => {
    of(rgb);
    const found: { text: string; severity: number }[] = [];
    const score = evaluate(spot, 0, Infinity, found);
    found.sort((one, two) => two.severity - one.severity);
    return { reasons: found.map((reason) => reason.text), score };
  };

  const room = (rgb: Rgb): number => {
    of(rgb);
    mine.load(spot.rgb, 0);
    for (const vision of active) mine.need(vision.way);
    let least = Infinity;
    for (const other of against) {
      if (!compared(other.project)) continue;
      for (let mode = 0; mode < 2; mode += 1) {
        least = Math.min(least, between(mine, other.seen, mode, 0));
        for (const vision of active) {
          if (other.project || vision.id !== "mono") {
            least = Math.min(least, between(mine, other.seen, mode, vision.way));
          }
        }
      }
    }
    return Math.sqrt(least);
  };

  const nearest = (spots: Samples, at: number, out: Float32Array, to: number): number => {
    mine.load(spots.rgb, at * DRAWN * 3);
    let best = -1;
    let least = Infinity;
    for (let index = 0; index < against.length; index += 1) {
      const other = against[index]!;
      const squared = Math.min(between(mine, other.seen, 0, 0), between(mine, other.seen, 1, 0));
      out[to + index] = Math.sqrt(squared);
      if (squared < least) {
        least = squared;
        best = index;
      }
    }
    return best;
  };
  const distances = (rgb: Rgb): number[] => {
    of(rgb);
    const out = new Float32Array(against.length);
    nearest(spot, 0, out, 0);
    return Array.from(out);
  };

  return { assess, reasons: (rgb) => assess(rgb).reasons, room, against, distances, nearest,
    score: (spots, at, enough = Infinity) => evaluate(spots, at, enough, null) };
}

/** The colour that clashes least under the active checks (none where one is free), then the most room to
 * the nearest other colour, then the nearest to a medium, lively one. There is always one. */
export function suggest(others: readonly NamedColor[], checks: readonly CheckId[] = DEFAULT_CHECKS,
    status: readonly FixedColor[] = STATUS_COLORS): string {
  const { assess, room } = judge(others, checks, status);
  let best = { color: "#7654ff", score: Infinity, room: -1, off: Infinity };
  for (let l = 0.46; l <= 0.74; l += 0.03) {
    for (let c = 0.07; c <= 0.2; c += 0.03) {
      for (let h = 0; h < 360; h += 6) {
        if (!inGamut(lchToRgb({ l, c, h }))) continue;
        const color = rgbToHex(lchToRgb({ l, c, h }));
        const rgb = hexToRgb(color);
        const { score } = assess(rgb);
        if (score > best.score + 0.001) continue;
        // capped: beyond three times the limit a colour is not told apart any better
        const free = Math.min(room(rgb), 3 * PROJECT_DISTANCE);
        const off = Math.abs(l - 0.62) + Math.abs(c - 0.15);
        if (score < best.score - 0.001 || free > best.room + 0.002 || (free > best.room - 0.002 && off < best.off)) {
          best = { color, score, room: free, off };
        }
      }
    }
  }
  return best.color;
}
