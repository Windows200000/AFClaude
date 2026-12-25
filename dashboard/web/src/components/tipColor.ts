// The colour of the thing a tooltip explains (D-457, D-459): its project's colour, its status colour, purple
// for the app, a neutral one for what has none. Read once from the computed styles when a tooltip opens.

import { hexToRgb, rgbToLab, simulate, type Rgb as LinearRgb } from "../colorMath.ts";

export type Rgb = readonly [number, number, number];

/** "rgb()", "rgba()", "#rrggbb" and "color(srgb …)", which is what color-mix computes to. */
export function parseColor(text: string): { readonly rgb: Rgb; readonly alpha: number } | null {
  const hex = /^#([0-9a-f]{6})$/i.exec(text.trim());
  if (hex !== null) {
    const value = parseInt(hex[1]!, 16);
    return { rgb: [value >> 16, (value >> 8) & 255, value & 255], alpha: 1 };
  }
  const srgb = text.startsWith("color(srgb");
  if (!srgb && !text.startsWith("rgb")) return null;
  const [r, g, b, alpha] = (text.slice(text.indexOf("(") + 1).match(/-?[\d.]+(e-?\d+)?/g) ?? []).map(Number);
  if (r === undefined || g === undefined || b === undefined) return null;
  const scale = srgb ? 255 : 1;
  return { rgb: [r * scale, g * scale, b * scale], alpha: alpha ?? 1 };
}

/** Far enough from grey to be a colour, and not only a faint wash. The page's greys are all below this. */
export function isColour(text: string): boolean {
  const color = parseColor(text);
  return color !== null && color.alpha >= 0.1 && Math.max(...color.rgb) - Math.min(...color.rgb) > 50;
}

function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((part) => {
    const value = part / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  }) as unknown as Rgb;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(one: Rgb, other: Rgb): number {
  const [high, low] = [luminance(one), luminance(other)].sort((a, b) => b - a) as [number, number];
  return (high + 0.05) / (low + 0.05);
}

export function mix(one: Rgb, other: Rgb, share: number): Rgb {
  return one.map((part, index) => part * share + other[index]! * (1 - share)) as unknown as Rgb;
}

/** The blobs behind a bubble's marked words (D-585): pale ones with dark words on the dark page, deep ones with
 * white words on the light page. All are real colours: a grey or an almost white isn't one of its own. */
const BLOBS = {
  dark: { words: "#0d0d12", fills: ["#ffd93d", "#4fd8ff", "#ff8ad4", "#9be15d", "#ffa24c", "#b9a0ff", "#ff7b7b", "#8ff0ff", "#6d8bff", "#4dff88"] },
  light: { words: "#ffffff", fills: ["#7a5c00", "#00667f", "#a3186c", "#2f6b12", "#a84300", "#5b3fd6", "#b3261e", "#4a1fb8", "#59208f"] },
} as const;
const SIGHTS = ["protan", "deutan", "tritan"] as const;

/** How unlike two colours are: with full colour vision, or with a colour blindness, whichever tells them apart
 * worst (a blindness counts for less, as fewer read with it). */
function apart(one: Rgb, other: Rgb): number {
  const [a, b] = [one, other].map((rgb) => hexToRgb(`#${rgb.map((part) =>
    Math.round(part).toString(16).padStart(2, "0")).join("")}`)) as [LinearRgb, LinearRgb];
  const far = (x: LinearRgb, y: LinearRgb) => {
    const [p, q] = [rgbToLab(x), rgbToLab(y)];
    return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
  };
  return Math.min(far(a, b), ...SIGHTS.map((sight) => far(simulate(a, sight), simulate(b, sight)) * 1.6));
}

/** `count` blob colours that are unlike the hint's own colour and each other: each next one is the one furthest
 * from all before it. */
export function blobsFor(tip: string, mode: "dark" | "light", count = 5):
  { readonly words: string; readonly fills: readonly string[] } {
  const { words, fills } = BLOBS[mode];
  const taken: Rgb[] = [parseColor(tip)?.rgb ?? [128, 128, 128]];
  const left = fills.map((hex) => ({ hex, rgb: parseColor(hex)!.rgb }));
  const out: string[] = [];
  while (out.length < count && left.length > 0) {
    const nearest = (rgb: Rgb) => Math.min(...taken.map((other) => apart(rgb, other)));
    const at = left.reduce((best, item, index) => nearest(item.rgb) > nearest(left[best]!.rgb) ? index : best, 0);
    const [found] = left.splice(at, 1);
    taken.push(found!.rgb);
    out.push(found!.hex);
  }
  return { words, fills: out };
}

/** The colour as text on the page: moved toward the page's text colour until it reads at 4.5:1. */
export function inkFor(color: string, page: string, text: string): string {
  const [from, on, to] = [parseColor(color), parseColor(page), parseColor(text)];
  if (from === null || on === null || to === null) return text;
  for (let share = 10; share > 0; share -= 1) {
    const ink = mix(from.rgb, to.rgb, share / 10).map(Math.round) as unknown as Rgb;
    if (contrast(ink, on.rgb) >= 4.5) return `rgb(${ink.join(", ")})`;
  }
  return text;
}

export interface Box {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

export interface Paint {
  readonly color: string;
  /** The coloured part, where the paint comes from. */
  readonly from: Box;
}

const MOST_PARTS = 24;

/** A coloured line at one side, and where it is. */
function line(style: CSSStyleDeclaration, box: DOMRect): Paint | null {
  for (const side of ["left", "top", "bottom", "right"] as const) {
    const width = parseFloat(style.getPropertyValue(`border-${side}-width`));
    const color = style.getPropertyValue(`border-${side}-color`);
    if (!(width > 0) || style.getPropertyValue(`border-${side}-style`) === "none" || !isColour(color)) continue;
    const from = side === "left" ? { left: box.left, top: box.top, width, height: box.height }
      : side === "right" ? { left: box.right - width, top: box.top, width, height: box.height }
      : side === "top" ? { left: box.left, top: box.top, width: box.width, height: width }
      : { left: box.left, top: box.bottom - width, width: box.width, height: width };
    return { color, from };
  }
  return null;
}

/** A dot or a mark: coloured text or a drawn shape. */
function mark(element: Element, style: CSSStyleDeclaration): string | null {
  if (element.namespaceURI === "http://www.w3.org/2000/svg") {
    return [style.fill, style.stroke].find((color) => isColour(color)) ?? null;
  }
  const words = [...element.childNodes].some((node) => node.nodeType === 3 && node.textContent?.trim() !== "");
  return words && isColour(style.color) ? style.color : null;
}

/** The thing's colour: first a filled part, then a coloured line, then coloured words or marks; else the
 * project it belongs to, the app's purple in its own bars, or the neutral one. */
export function paintOf(anchor: Element): Paint {
  const found = find(anchor);
  return { ...found, color: solid(found.color) };
}

/** A faint wash names its colour: the tooltip wears it in full. */
export function solid(color: string): string {
  const parsed = parseColor(color);
  return parsed === null ? color : `rgb(${parsed.rgb.map(Math.round).join(", ")})`;
}

function find(anchor: Element): Paint {
  // "tip-project": it explains a whole project, not the state or the step shown in it
  const parts = anchor.matches(".tip-project") ? [] : [anchor, ...anchor.querySelectorAll("*")]
    .filter((part) => part.closest(".tooltip-bubble, .attach-menu, .unseen") === null).slice(0, MOST_PARTS)
    .map((part) => ({ part, style: getComputedStyle(part), box: part.getBoundingClientRect() }))
    .filter(({ box }) => box.width > 0 && box.height > 0);
  for (const { style, box } of parts) {
    if (isColour(style.backgroundColor)) return { color: style.backgroundColor, from: box };
  }
  for (const { style, box } of parts) {
    const found = line(style, box);
    if (found !== null) return found;
  }
  for (const { part, style, box } of parts) {
    const color = mark(part, style);
    if (color !== null) return { color, from: box };
  }
  const project = anchor.closest(".themed");
  const name = project !== null ? "--p" : anchor.closest(".topbar, .nav") !== null ? "--accent" : "--neutral";
  const color = getComputedStyle(project ?? anchor).getPropertyValue(name).trim();
  // the project's line that runs beside it, if there is one
  const beside = project === null ? null : line(getComputedStyle(project), project.getBoundingClientRect());
  const box = anchor.getBoundingClientRect();
  return { color, from: beside === null ? box : { ...beside.from, top: box.top, height: box.height } };
}


/** "shake to close": about this wide and high. */
export const HINT_WIDTH = 92;
export const HINT_HEIGHT = 18;

/** Above the bubble, below it when the top has no room; pushed sideways so that it stays on the screen. */
export function hintPlace(bubble: Box, ceiling: number, width: number, edge = 8):
  { readonly side: "above" | "below"; readonly shift: number } {
  const middle = bubble.left + bubble.width / 2;
  const least = edge + HINT_WIDTH / 2;
  const shift = Math.max(least, Math.min(middle, width - least)) - middle;
  return { side: bubble.top - HINT_HEIGHT >= ceiling ? "above" : "below", shift: Math.round(shift) };
}
