// The picture the colour picker shows: across, how colourful a colour is among what its hue and lightness
// allow (0 to 1), up, how light. This is Okhsl by Björn Ottosson ("Okhsv and Okhsl", 2021,
// https://bottosson.github.io/posts/colorpicker/, code under the MIT licence), ported for what is needed here.
// Okhsl, not Okhsv: its upward axis is lightness (Okhsv's is "value"), and its colourfulness grows evenly
// through a softened middle (C_0, C_mid), where Okhsv and a plain share of the maximum follow the gamut's
// sharp corner and leave a crease across the picture.
import { maxChroma } from "./colorMath.ts";

const K1 = 0.206;
const K2 = 0.03;
const K3 = (1 + K1) / (1 + K2);

/** OKLab's L as evenly spaced as the eye sees it (close to CIELAB's L*), and back. */
export const toe = (x: number): number => 0.5 * (K3 * x - K1 + Math.sqrt((K3 * x - K1) ** 2 + 4 * K2 * K3 * x));
export const toeInverse = (x: number): number => (x * x + K1 * x) / (K3 * (x + K2));

/** Per hue: the lightness and colourfulness where an sRGB screen is the most colourful. */
const cusps = new Map<number, readonly [number, number]>();

function cusp(h: number): readonly [number, number] {
  let found = cusps.get(h);
  if (found === undefined) {
    let low = 0.3;
    let high = 0.98;
    for (let step = 0; step < 24; step += 1) {
      const one = low + (high - low) / 3;
      const two = high - (high - low) / 3;
      if (maxChroma(one, h) < maxChroma(two, h)) low = one;
      else high = two;
    }
    found = [low, maxChroma(low, h)];
    if (cusps.size > 2000) cusps.clear();
    cusps.set(h, found);
  }
  return found;
}

/** The colourfulness at saturation 0.8 and 1, and how fast it starts: what a row of the area is made of. */
export interface Stops {
  readonly start: number;
  readonly mid: number;
  readonly max: number;
}

export function stops(l: number, h: number): Stops {
  const a = Math.cos(h * Math.PI / 180);
  const b = Math.sin(h * Math.PI / 180);
  const [cuspL, cuspC] = cusp(h);
  const max = maxChroma(l, h);
  const k = max / Math.min(l * cuspC / cuspL, (1 - l) * cuspC / (1 - cuspL));
  const midS = 0.11516993 + 1 / (7.4477897 + 4.1590124 * b + a * (-2.19557347 + 1.75198401 * b
    + a * (-2.13704948 - 10.02301043 * b + a * (-4.24894561 + 5.38770819 * b + 4.69891013 * a))));
  const midT = 0.11239642 + 1 / (1.6132032 - 0.68124379 * b + a * (0.40370612 + 0.90148123 * b
    + a * (-0.27087943 + 0.6122399 * b + a * (0.00299215 - 0.45399568 * b - 0.14661872 * a))));
  const mid = 0.9 * k * (1 / (1 / (l * midS) ** 4 + 1 / ((1 - l) * midT) ** 4)) ** 0.25;
  const start = Math.sqrt(1 / (1 / (l * 0.4) ** 2 + 1 / ((1 - l) * 0.8) ** 2));
  return { start, mid: Math.min(mid, max), max };
}

/** The colourfulness at saturation `s`, 0..1. */
export function chromaAt(s: number, { start, mid, max }: Stops): number {
  if (!(max > 0)) return 0;
  if (s < 0.8) {
    const t = 1.25 * s;
    const k1 = 0.8 * start;
    return Math.min(max, t * k1 / (1 - (1 - k1 / mid) * t));
  }
  const t = 5 * (s - 0.8);
  const k1 = 0.2 * mid * mid * 1.25 * 1.25 / start;
  const k2 = 1 - k1 / (max - mid);
  return Math.min(max, mid === max ? max : mid + t * k1 / (1 - k2 * t));
}

/** The other way round: the saturation a colourfulness has, 0..1. */
export function saturationAt(c: number, { start, mid, max }: Stops): number {
  if (!(max > 0) || c <= 0) return 0;
  if (c >= max) return 1;
  if (c < mid) {
    const k1 = 0.8 * start;
    return 0.8 * c / (k1 + (1 - k1 / mid) * c);
  }
  const k1 = 0.2 * mid * mid * 1.25 * 1.25 / start;
  const k2 = 1 - k1 / (max - mid);
  return 0.8 + 0.2 * (c - mid) / (k1 + k2 * (c - mid));
}
