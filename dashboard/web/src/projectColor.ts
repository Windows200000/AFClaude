// A colour per project (D-457): the main way a project is recognised, and the accent of everything that
// belongs to it. A project's colour is always a "#rrggbb" string, picked in the colour picker (D-460); a
// new project's is the picker's `suggest()`. The colours that tell something (status, usage, errors) are
// never taken from it.
//
// Each look shows the colour through the picker's own `tint()`, so that what its checks say is what the
// screen does.
import { contrast as ratio, hexToLch, hexToRgb, lchToRgb, maxChroma, rgbToHex, tint, type Mode }
  from "./colorMath.ts";

/** The darkest dark and the lightest light aside, what a project's text is drawn on: styles.css
 * `--surface-2` per look, and the share of the colour in `--p-soft`. */
export const BEHIND: Readonly<Record<Mode, string>> = { dark: "#1f1f2a", light: "#efeff5" };
export const SOFT_SHARE = 0.15;

export const contrast = (one: string, other: string): number => ratio(hexToRgb(one), hexToRgb(other));

/** `share` of `color` over `behind`, as `color-mix(in srgb, …)` draws it. */
export function mix(color: string, behind: string, share: number): string {
  const channel = (hex: string, at: number): number => Number.parseInt(hex.slice(at, at + 2), 16);
  return `#${[1, 3, 5].map((at) => Math.round(channel(color, at) * share + channel(behind, at) * (1 - share))
    .toString(16).padStart(2, "0")).join("")}`;
}

/** Text in the colour: the shade itself where it can be read, plain and on its own tint; else the same hue,
 * lighter or darker until it can. */
function readable(shade: string, mode: Mode): string {
  const behind = [BEHIND[mode], mix(shade, BEHIND[mode], SOFT_SHARE)];
  const reads = (candidate: string): boolean => behind.every((back) => contrast(candidate, back) >= 4.5);
  const { l, c, h } = hexToLch(shade);
  const step = mode === "dark" ? 0.01 : -0.01;
  let candidate = shade;
  for (let at = l + step; !reads(candidate) && at >= 0 && at <= 1; at += step) {
    candidate = rgbToHex(lchToRgb({ l: at, c: Math.min(c, maxChroma(at, h)), h }));
  }
  return candidate;
}

/** The custom properties that make an element the project's, per look: the shade for lines, edges and fills,
 * black or white to write on it, and the text shade. styles.css `.themed` picks the look's. Set through
 * Preact's `style` object, which goes through the CSSOM: the CSP's style-src 'self' refuses a `style`
 * attribute in the markup, not this. */
export function projectVars(color: string): Readonly<Record<`--${string}`, string>> {
  const of = (mode: Mode): Record<`--${string}`, string> => {
    const shade = tint(color, mode);
    return {
      [`--p-${mode}`]: shade,
      [`--p-on-${mode}`]: contrast(shade, "#000000") >= contrast(shade, "#ffffff") ? "#000000" : "#ffffff",
      [`--p-ink-${mode}`]: readable(shade, mode),
    };
  };
  return { ...of("dark"), ...of("light") };
}

/** A word for any colour, for the tooltips: the picker allows any. */
export function colorName(color: string): string {
  const { l, c, h } = hexToLch(color);
  if (c < 0.04) return "grey";
  if (h >= 345 || h < 20) return "pink";
  if (h < 40) return l > 0.72 ? "pink" : "red";
  if (h < 110 && c < 0.1 && l > 0.7) return "sand";
  if (h < 75) return l < 0.62 ? "brown" : "orange";
  if (h < 140) return l < 0.66 ? "olive" : h < 110 ? "yellow" : "lime";
  if (h < 170) return "green";
  if (h < 225) return "teal";
  if (h < 275) return "blue";
  return h < 310 ? "purple" : "magenta";
}
