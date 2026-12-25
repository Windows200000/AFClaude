// The colour of the thing a tooltip explains (D-457, D-459): its project's colour, its status colour, purple
// for the app, a neutral one for what has none. Read once from the computed styles when a tooltip opens.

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
  const parts = [anchor, ...anchor.querySelectorAll("*")]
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

/** Room the browser takes around selected text: its copy menu above, the handles below. */
const MENU_ABOVE = 64;
const HANDLES_BELOW = 36;

/** Where an open bubble goes so that it covers neither the selection nor what belongs to it: null where it is
 * already clear; else the upper or the lower end of the room, whichever is free (the freer one if neither). */
export function clearOf(bubble: Box, selected: Box, ceiling: number, floor: number): number | null {
  const [from, to] = [selected.top - MENU_ABOVE, selected.top + selected.height + HANDLES_BELOW];
  const covers = (top: number): number => Math.max(0, Math.min(top + bubble.height, to) - Math.max(top, from));
  if (covers(bubble.top) === 0) return null;
  const [high, low] = [ceiling + HINT_HEIGHT, floor - bubble.height];
  return covers(low) <= covers(high) ? low : high;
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
