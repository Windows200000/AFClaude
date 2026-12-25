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
  { id: "status", label: "Status colours", weight: 1, help: "Looks like green, amber, red or the app's purple.",
    term: "The colours that carry a meaning." },
  { id: "deutan", label: "Red-green, weak green", weight: 0.8, help: "The most common colour blindness: compared "
    + "as seen with weak green.", term: "Deutan (deuteranopia), simulated after Machado et al. 2009." },
  { id: "protan", label: "Red-green, weak red", weight: 0.5, help: "Red-green colour blindness with weak red.",
    term: "Protan (protanopia), simulated after Machado et al. 2009." },
  { id: "tritan", label: "Blue-yellow", weight: 0.25, help: "Blue and yellow get confused. Rare.",
    term: "Tritan (tritanopia), simulated after Machado et al. 2009." },
  { id: "mono", label: "No colour vision", weight: 0.15, help: "Only light and dark left to tell projects apart.",
    term: "Monochromacy (achromatopsia): luminance only." },
  { id: "contrast", label: "Contrast", weight: 1.5, help: "Text 4.5:1 and lines 3:1 on the dark and the light "
    + "background.", term: "WCAG 2.2, 1.4.3 and 1.4.11." },
  { id: "high", label: "High contrast", weight: 0.3, help: "7:1 on the dark and the light background.",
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

/** A picked colour as a look shows it: the one place every screen and every check gets it from. */
export function shades(lch: Lch, mode: Mode): Shades {
  const start = adjustedL(lch.l, mode);
  const fill = reachable(start, lch.c, lch.h);
  const backs = [hexToRgb(BACKGROUNDS[mode]), hexToRgb(SURFACES[mode])];
  const reads = (rgb: Rgb): boolean => backs.every((back) => contrast(rgb, back) >= LINE_CONTRAST);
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

function apart(one: Lab, other: Lab, lightnessWeight: number): number {
  return Math.hypot(lightnessWeight * (one[0] - other[0]), one[1] - other[1], one[2] - other[2]);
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
  /** How far it is from the nearest other colour, as the active checks see it. */
  readonly room: (rgb: Rgb) => number;
  /** The colours it is compared with, the projects first. */
  readonly against: readonly Compared[];
  /** How unlike each of them it is, in the look where the two are closest (with full colour vision). */
  readonly distances: (rgb: Rgb) => number[];
}

interface View {
  readonly lab: Lab;
  readonly seen: readonly Lab[];
}

function view(rgb: Rgb): View {
  // the 8-bit colour the screen gets
  const whole = hexToRgb(rgbToHex(rgb));
  return { lab: rgbToLab(whole), seen: BLIND.map(({ id }) => rgbToLab(simulate(whole, id))) };
}

/** The least distance between any way the one is drawn and any way the other is; `vision` null: full. */
function between(mine: readonly View[], theirs: readonly View[], vision: number | null): number {
  let least = Infinity;
  for (const one of mine) {
    for (const two of theirs) {
      least = Math.min(least, vision === null ? apart(one.lab, two.lab, LIGHTNESS_WEIGHT)
        : apart(one.seen[vision]!, two.seen[vision]!, 1));
    }
  }
  return least;
}

/** Both shades of a colour in a look, as views. */
function drawn(lch: Lch): Record<Mode, View[]> {
  const of = (mode: Mode): View[] => {
    const { fill, line } = shades(lch, mode);
    return fill === line ? [view(fill)] : [view(fill), view(line)];
  };
  return { dark: of("dark"), light: of("light") };
}

/** How much a pair within `limit` of each other counts: even a near miss a third, the same colour fully. */
const strength = (distance: number, limit: number): number => 0.35 + 0.65 * (1 - distance / limit);

/** The active checks against these colours, each compared as each look shows it. The others are converted
 * once, so that a whole area of colours can be judged while a finger drags. */
export function judge(others: readonly NamedColor[], checks: readonly CheckId[],
    status: readonly FixedColor[] = STATUS_COLORS): Judge {
  const on = new Set(checks);
  const weight = new Map(CHECKS.map((check) => [check.id, check.weight]));
  const against = [
    ...others.map((other) => ({ name: other.name, label: other.name, project: true,
      shade: { dark: shown(other.color, "dark").fill, light: shown(other.color, "light").fill },
      views: drawn(hexToLch(other.color)) })),
    ...status.map((other) => ({ name: other.name, label: other.label, project: false,
      shade: { dark: other.dark, light: other.light },
      views: { dark: [view(hexToRgb(other.dark))], light: [view(hexToRgb(other.light))] } })),
  ];
  type Other = (typeof against)[number];
  const active = BLIND.map((vision, at) => ({ ...vision, at })).filter((vision) => on.has(vision.id));
  const backgrounds = MODES.map((mode) => ({ mode, rgb: hexToRgb(BACKGROUNDS[mode]) }));
  // blindness alone compares with everything; with "others"/"status" off, their plain likeness is not asked
  const compared = (project: boolean): boolean => on.has(project ? "others" : "status") || active.length > 0;

  const lchOf = (rgb: Rgb): Lch => {
    const [l, a, b] = rgbToLab(rgb);
    return { l, c: Math.hypot(a, b), h: Math.atan2(b, a) * 180 / Math.PI };
  };
  /** The looks in which the two are within `limit`, and how much that counts. */
  const clash = (mine: Record<Mode, View[]>, other: Other, limit: number, vision: number | null) => {
    const distances = MODES.map((mode) => ({ mode, distance: between(mine[mode], other.views[mode], vision) }))
      .filter(({ distance }) => distance < limit);
    return distances.length === 0 ? null : { modes: distances.map(({ mode }) => mode),
      strength: Math.max(...distances.map(({ distance }) => strength(distance, limit))) };
  };
  const looks = (modes: readonly Mode[]): string => modes.length === 1 ? ` in ${modes[0]} mode` : "";

  const assess = (rgb: Rgb): Assessment => {
    const found: { text: string; severity: number }[] = [];
    let score = 0;
    const add = (text: string, severity: number): void => {
      found.push({ text, severity });
      score += severity;
    };
    const lch = lchOf(rgb);
    const mine = drawn(lch);
    const near = new Set<string>();
    for (const other of against) {
      const check = other.project ? "others" : "status";
      if (!on.has(check)) continue;
      const hit = clash(mine, other, other.project ? PROJECT_DISTANCE : STATUS_DISTANCE, null);
      if (hit === null) continue;
      near.add(other.name);
      add(`${other.project ? "too close to" : "looks like"} ${other.name}${looks(hit.modes)}`,
        weight.get(check)! * hit.strength);
    }
    for (const vision of active) {
      // grouped by the looks it holds in, so that one reason names them all
      const groups = new Map<string, { modes: Mode[]; names: string[]; strength: number }>();
      for (const other of against) {
        // without any colour vision the fixed colours are a handful of greys over the whole usable range,
        // which no project could keep clear of; they always come with a word or a shape (STATUS_DISTANCE)
        if (near.has(other.name) || (vision.id === "mono" && !other.project)) continue;
        const hit = clash(mine, other, BLIND_DISTANCE, vision.at);
        if (hit === null) continue;
        const group = groups.get(hit.modes.join()) ?? { modes: hit.modes, names: [], strength: 0 };
        group.names.push(other.name);
        group.strength += hit.strength;
        groups.set(hit.modes.join(), group);
      }
      for (const group of groups.values()) {
        add(`looks like ${listed(group.names)} ${vision.words}${looks(group.modes)}`,
          weight.get(vision.id)! * group.strength);
      }
    }
    if (on.has("contrast") || on.has("high")) {
      for (const background of backgrounds) {
        const way = background.mode === "dark" ? 1 : -1;
        const l = Math.min(1, Math.max(0, lch.l + way * TINT_MAX_SHIFT));
        const best = contrast(reachable(l, lch.c, lch.h), background.rgb);
        const short = (target: number): number => strength(best - 1, target - 1);
        if (on.has("contrast") && best < TEXT_CONTRAST) {
          add(`hard to ${best < LINE_CONTRAST ? "see" : "read"} on ${background.mode}`,
            weight.get("contrast")! * short(TEXT_CONTRAST));
        } else if (on.has("high") && best < HIGH_CONTRAST) {
          add(`not high contrast on ${background.mode}`, weight.get("high")! * short(HIGH_CONTRAST));
        }
      }
    }
    found.sort((one, two) => two.severity - one.severity);
    return { reasons: found.map((reason) => reason.text), score };
  };

  const room = (rgb: Rgb): number => {
    const mine = drawn(lchOf(rgb));
    let least = Infinity;
    for (const other of against) {
      if (!compared(other.project)) continue;
      for (const mode of MODES) {
        least = Math.min(least, between(mine[mode], other.views[mode], null));
        for (const vision of active.filter((one) => other.project || one.id !== "mono")) {
          least = Math.min(least, between(mine[mode], other.views[mode], vision.at));
        }
      }
    }
    return least;
  };

  const distances = (rgb: Rgb): number[] => {
    const mine = drawn(lchOf(rgb));
    return against.map((other) => Math.min(...MODES.map((mode) => between(mine[mode], other.views[mode], null))));
  };

  return { assess, reasons: (rgb) => assess(rgb).reasons, room, against, distances };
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
