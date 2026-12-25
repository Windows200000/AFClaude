// A colour per project (D-457): the main way a project is recognised, and the accent of everything that
// belongs to it. A project's colour is always a "#rrggbb" string (shared with the colour picker, D-460).
// The colours that tell something (status, usage, errors) are never taken from it.
//
// Text and lines in the colour are worked out here and not with color-mix(): the picker allows any colour,
// and only a calculation can promise the contrast for every one of them.

export interface NamedColor {
  readonly name: string;
  readonly color: string;
}

/** Far enough from each other, from the status colours and from the app's purple (projectColor.test.ts). */
export const PALETTE: readonly NamedColor[] = [
  { name: "Teal", color: "#14c7b4" },
  { name: "Pink", color: "#f0459b" },
  { name: "Blue", color: "#2f7cf6" },
  { name: "Sand", color: "#d9bf94" },
  { name: "Magenta", color: "#d146ef" },
  { name: "Olive", color: "#7f8c2e" },
  { name: "Rose", color: "#ffa8b8" },
  { name: "Brown", color: "#a9744f" },
  { name: "Navy", color: "#2650a8" },
  { name: "Plum", color: "#9d3d74" },
];

/** What a project's colour is drawn on, the darkest dark and the lightest light aside: styles.css
 * `--surface-2` per theme (the worst case for text), and the share of the colour in `--p-soft`. */
export const BEHIND = { dark: "#1f1f2a", light: "#efeff5" } as const;
export const SOFT_SHARE = 0.15;

type Rgb = readonly [number, number, number];

const rgb = (hex: string): Rgb => {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error(`not a colour: ${hex}`);
  return [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255) as unknown as Rgb;
};
const hex = (color: Rgb): string =>
  `#${color.map((part) => Math.round(Math.max(0, Math.min(1, part)) * 255).toString(16).padStart(2, "0")).join("")}`;
const linear = (part: number): number => part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
const gamma = (part: number): number => part <= 0.0031308 ? part * 12.92 : 1.055 * part ** (1 / 2.4) - 0.055;

/** Lightness, green–red and blue–yellow (OKLab): distances in it are about what the eye sees. */
function oklab(color: string): Rgb {
  const [r, g, b] = rgb(color).map(linear) as unknown as Rgb;
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
}

function fromOklab([light, a, b]: Rgb): Rgb {
  const l = (light + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (light - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (light - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s].map(gamma) as unknown as Rgb;
}

export function distance(one: string, other: string): number {
  const [a, b] = [oklab(one), oklab(other)];
  return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

export function contrast(one: string, other: string): number {
  const luminance = (color: string): number => {
    const [r, g, b] = rgb(color).map(linear) as unknown as Rgb;
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [first, second] = [luminance(one), luminance(other)];
  return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
}

/** `share` of `color` over `behind`, as `color-mix(in srgb, …)` draws it. */
export function mix(color: string, behind: string, share: number): string {
  const under = rgb(behind);
  return hex(rgb(color).map((part, index) => part * share + (under[index] ?? 0) * (1 - share)) as unknown as Rgb);
}

/** The colour itself where it can be read on `theme`'s backgrounds, plain and tinted; else the same hue,
 * lighter or darker until it can. */
function readable(color: string, theme: "dark" | "light", wanted: number): string {
  const behind = [BEHIND[theme], mix(color, BEHIND[theme], SOFT_SHARE)];
  const reads = (candidate: string): boolean => behind.every((back) => contrast(candidate, back) >= wanted);
  const [light, a, b] = oklab(color);
  const step = theme === "dark" ? 0.01 : -0.01;
  let candidate = color.toLowerCase();
  for (let at = light + step; !reads(candidate) && at >= 0 && at <= 1; at += step) {
    candidate = hex(fromOklab([at, a, b]));
  }
  // a very strong colour can leave what a screen shows before it is light enough: grey out towards the end
  for (let share = 0.9; !reads(candidate) && share >= 0; share -= 0.1) {
    candidate = mix(candidate, theme === "dark" ? "#ffffff" : "#000000", share);
  }
  return candidate;
}

/** The custom properties that make an element the project's: the colour as it is (`--p`), black or white to
 * write on it, and per theme one for text (4.5:1) and one for lines and edges (3:1). styles.css `.themed`
 * derives the rest and picks the theme's. Set through Preact's `style` object, which goes through the CSSOM:
 * the CSP's style-src 'self' refuses a `style` attribute in the markup, not this. */
export function projectVars(color: string): Readonly<Record<`--${string}`, string>> {
  return {
    "--p": color,
    "--p-on": contrast(color, "#000000") >= contrast(color, "#ffffff") ? "#000000" : "#ffffff",
    "--p-ink-dark": readable(color, "dark", 4.5),
    "--p-ink-light": readable(color, "light", 4.5),
    "--p-mark-dark": readable(color, "dark", 3),
    "--p-mark-light": readable(color, "light", 3),
  };
}

/** A new project's colour: of the palette colours used least so far, the one farthest from all in use. */
export function nextColor(used: readonly string[]): string {
  const times = (color: string): number => used.filter((other) => other.toLowerCase() === color).length;
  const fewest = Math.min(...PALETTE.map((entry) => times(entry.color)));
  const far = (color: string): number => Math.min(Number.POSITIVE_INFINITY, ...used.map((o) => distance(color, o)));
  const free = PALETTE.filter((entry) => times(entry.color) === fewest).map((entry) => entry.color);
  return free.reduce((best, color) => far(color) > far(best) ? color : best);
}

/** The palette's name for a colour; one picked freely is named by its code. */
export function colorName(color: string): string {
  return PALETTE.find((entry) => entry.color === color.toLowerCase())?.name ?? color.toLowerCase();
}
