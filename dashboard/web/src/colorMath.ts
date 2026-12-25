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

/** What a project colour must not be mistaken for: the status colours and the app's purple, each as both
 * looks show it (styles.css). The names are what a clash says. */
export const STATUS_COLORS: readonly NamedColor[] = [
  { name: "the green for done", color: "#22c55e" }, { name: "the green for done", color: "#15803d" },
  { name: "the amber for warnings", color: "#f59e0b" }, { name: "the amber for warnings", color: "#b45309" },
  { name: "the red for errors", color: "#ef4444" }, { name: "the red for errors", color: "#d32020" },
  { name: "the app's purple", color: "#7654ff" }, { name: "the app's purple", color: "#6a45ef" },
];

export type CheckId = "others" | "status" | "deutan" | "protan" | "tritan" | "mono" | "contrast" | "high";

export const CHECKS: readonly { readonly id: CheckId; readonly label: string; readonly help: string }[] = [
  { id: "others", label: "Other projects", help: "Too close to another project's colour." },
  { id: "status", label: "Status colours", help: "Looks like green, amber, red or the app's purple." },
  { id: "deutan", label: "Red-green: deutan", help: "The most common colour blindness: compared as seen with weak green." },
  { id: "protan", label: "Red-green: protan", help: "Red-green colour blindness with weak red." },
  { id: "tritan", label: "Blue-yellow", help: "Tritan colour blindness, rare." },
  { id: "mono", label: "No colour vision", help: "Only light and dark left to tell colours apart." },
  { id: "contrast", label: "Contrast", help: "Text 4.5:1 and lines 3:1 on the dark and the light background." },
  { id: "high", label: "High contrast", help: "7:1 on the dark and the light background." },
];

export const DEFAULT_CHECKS: readonly CheckId[] = ["others", "status", "contrast"];

/** Projects nearer than this look alike in a small mark: about four times a just visible difference, and
 * some 40 degrees of hue at a medium colourfulness, which still leaves room for about nine projects. */
export const PROJECT_DISTANCE = 0.08;
/** Somewhat tighter for status colours: they always come with their place and shape, and four of them at
 * the project distance would take most of the hue circle. */
export const STATUS_DISTANCE = 0.07;
/** Under colour blindness every difference shrinks; below this two colours are practically the same. */
export const BLIND_DISTANCE = 0.06;
/** Lightness counts half when two colours are compared with full colour vision: the app shifts it per
 * look (tint), so hue and colourfulness have to carry a project's identity. */
export const LIGHTNESS_WEIGHT = 0.5;
/** How far the app may make a project's colour lighter (dark look) or darker (light look) before it is no
 * longer that colour. Without a limit every colour would pass any contrast check; without any shift none
 * could pass 4.5:1 on both backgrounds. */
export const TINT_MAX_SHIFT = 0.18;
/** WCAG 2.2: 1.4.3 text, 1.4.11 lines and marks, 1.4.6 enhanced text. */
export const TEXT_CONTRAST = 4.5;
export const LINE_CONTRAST = 3;
export const HIGH_CONTRAST = 7;

export function hexToRgb(hex: string): Rgb {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
  if (match === null) throw new Error(`not a #rrggbb colour: ${hex}`);
  const channel = (part: string | undefined): number => {
    const value = parseInt(part ?? "", 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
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

/** The most colourful an sRGB screen shows at this lightness and hue. */
export function maxChroma(l: number, h: number): number {
  let low = 0;
  let high = 0.4;
  for (let step = 0; step < 16; step += 1) {
    const mid = (low + high) / 2;
    if (inGamut(lchToRgb({ l, c: mid, h }))) low = mid;
    else high = mid;
  }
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

/** A project colour as a look shows it: itself if it reads on that background, else only as much lighter
 * or darker as it takes, up to TINT_MAX_SHIFT. */
export function tint(hex: string, mode: Mode, target = TEXT_CONTRAST): string {
  const background = hexToRgb(BACKGROUNDS[mode]);
  const lch = hexToLch(hex);
  let rgb = hexToRgb(hex);
  for (let step = 1; step <= 18 && contrast(rgb, background) < target; step += 1) {
    rgb = shifted(lch, mode, TINT_MAX_SHIFT * step / 18);
  }
  return rgbToHex(rgb);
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

function apart(one: Lab, other: Lab, lightnessWeight: number): number {
  return Math.hypot(lightnessWeight * (one[0] - other[0]), one[1] - other[1], one[2] - other[2]);
}

const BLIND: readonly { readonly id: Vision; readonly words: string }[] = [
  { id: "deutan", words: "with red-green colour blindness (deutan)" },
  { id: "protan", words: "with red-green colour blindness (protan)" },
  { id: "tritan", words: "with blue-yellow colour blindness" },
  { id: "mono", words: "without colour vision" },
];

/** "a", "a and b", "a, b and c" */
function listed(names: readonly string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

export interface Judge {
  /** Why the colour clashes, in plain words; empty if it doesn't. A colour is named once. */
  readonly reasons: (rgb: Rgb) => string[];
  /** How far it is from the nearest other colour, as the active checks see it. */
  readonly room: (rgb: Rgb) => number;
}

/** The active checks against these colours. The others are converted once, so that a whole area of
 * colours can be judged while a finger drags. */
export function judge(others: readonly NamedColor[], checks: readonly CheckId[],
    status: readonly NamedColor[] = STATUS_COLORS): Judge {
  const on = new Set(checks);
  const against = [
    ...others.map((other) => ({ ...other, project: true })),
    ...status.map((other) => ({ ...other, project: false })),
  ].map((other) => {
    const rgb = hexToRgb(other.color);
    return { name: other.name, project: other.project, lab: rgbToLab(rgb),
      seen: BLIND.map(({ id }) => rgbToLab(simulate(rgb, id))) };
  });
  const active = BLIND.map((vision, at) => ({ ...vision, at })).filter((vision) => on.has(vision.id));
  const backgrounds = (["dark", "light"] as const)
    .map((mode) => ({ mode, rgb: hexToRgb(BACKGROUNDS[mode]) }));
  // blindness alone compares with everything; with "others"/"status" off, their plain likeness is not asked
  const compared = (project: boolean): boolean => on.has(project ? "others" : "status") || active.length > 0;

  const reasons = (rgb: Rgb): string[] => {
    const found = new Set<string>();
    const lab = rgbToLab(rgb);
    const near = new Set<string>();
    for (const other of against) {
      if (!on.has(other.project ? "others" : "status")) continue;
      const limit = other.project ? PROJECT_DISTANCE : STATUS_DISTANCE;
      if (apart(lab, other.lab, LIGHTNESS_WEIGHT) >= limit) continue;
      near.add(other.name);
      found.add(other.project ? `too close to ${other.name}` : `looks like ${other.name}`);
    }
    for (const vision of active) {
      const seen = rgbToLab(simulate(rgb, vision.id));
      const alike: string[] = [];
      for (const other of against) {
        if (near.has(other.name) || apart(seen, other.seen[vision.at]!, 1) >= BLIND_DISTANCE) continue;
        near.add(other.name);
        alike.push(other.name);
      }
      if (alike.length > 0) found.add(`looks like ${listed(alike)} ${vision.words}`);
    }
    if (on.has("contrast") || on.has("high")) {
      const [l, a, b] = lab;
      const lch = { l, c: Math.hypot(a, b), h: Math.atan2(b, a) * 180 / Math.PI };
      for (const background of backgrounds) {
        const best = contrast(shifted(lch, background.mode, TINT_MAX_SHIFT), background.rgb);
        if (on.has("contrast") && best < LINE_CONTRAST) found.add(`hard to see on ${background.mode}`);
        else if (on.has("contrast") && best < TEXT_CONTRAST) found.add(`hard to read on ${background.mode}`);
        else if (on.has("high") && best < HIGH_CONTRAST) found.add(`not high contrast on ${background.mode}`);
      }
    }
    return [...found];
  };

  const room = (rgb: Rgb): number => {
    const lab = rgbToLab(rgb);
    const seen = active.map((vision) => ({ at: vision.at, lab: rgbToLab(simulate(rgb, vision.id)) }));
    let least = Infinity;
    for (const other of against) {
      if (!compared(other.project)) continue;
      least = Math.min(least, apart(lab, other.lab, LIGHTNESS_WEIGHT),
        ...seen.map((view) => apart(view.lab, other.seen[view.at]!, 1)));
    }
    return least;
  };

  return { reasons, room };
}

/** The free colour that is told apart best under the active checks: fewest clashes first, then the most
 * room to the nearest other colour, then the nearest to a medium, lively one. */
export function suggest(others: readonly NamedColor[], checks: readonly CheckId[] = DEFAULT_CHECKS,
    status: readonly NamedColor[] = STATUS_COLORS): string {
  const { reasons, room } = judge(others, checks, status);
  let best = { color: "", clashes: Infinity, room: -1, off: Infinity };
  for (let l = 0.46; l <= 0.73; l += 0.03) {
    for (let c = 0.07; c <= 0.2; c += 0.02) {
      for (let h = 0; h < 360; h += 5) {
        if (!inGamut(lchToRgb({ l, c, h }))) continue;
        const color = rgbToHex(lchToRgb({ l, c, h }));
        const rgb = hexToRgb(color);
        const clashes = reasons(rgb).length;
        if (clashes > best.clashes) continue;
        // capped: beyond three times the limit a colour is not told apart any better
        const free = Math.min(room(rgb), 3 * PROJECT_DISTANCE);
        const off = Math.abs(l - 0.62) + Math.abs(c - 0.15);
        if (clashes < best.clashes || free > best.room + 0.002 || (free > best.room - 0.002 && off < best.off)) {
          best = { color, clashes, room: free, off };
        }
      }
    }
  }
  return best.color;
}
