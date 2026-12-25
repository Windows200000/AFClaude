// How a tooltip comes out of what it explains (D-459): as liquid. The element's coloured part swells, a neck
// stretches, thins and tears, the drop shoots over, overshoots and divides into the bubble and the window
// above the finger. Plain rounded shapes under one filter that lets near ones run into each other ("goo");
// the real bubble and window are only faded in underneath, so no word is ever scaled. Gone after POUR_MS.

export const POUR_MS = 300;
/** From one explanation to the next the drop only travels. */
export const TRAVEL_MS = 240;
/** The share of the time at which what is underneath starts to show, and at which the paint has left it. */
const SHOWN = 0.42;
/** A thread thinner than this the filter swallows; the neck tears at this length. */
const NECK = 5.5;
const TEARS = 110;
const GONE = 0.64;

export interface Box {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

/** A rounded rectangle by its middle; a circle when `r` is half of both sides. */
export interface Shape {
  readonly x: number;
  readonly y: number;
  readonly w: number;
  readonly h: number;
  readonly r: number;
}

export interface Ends {
  /** The coloured part it comes out of. */
  readonly from: Box;
  readonly bubble: Box;
  readonly glass: Box | null;
  /** Where the one before it stood: the drop comes from there. */
  readonly last: Box | null;
}

const clamp = (value: number, least = 0, most = 1): number => Math.max(least, Math.min(most, value));
const lerp = (a: number, b: number, by: number): number => a + (b - a) * by;
/** The share of the way from `start` to `end` that `t` has gone. */
const span = (t: number, start: number, end: number): number => clamp((t - start) / (end - start));
const out = (by: number): number => 1 - (1 - by) ** 3;
/** Past the mark and back. */
const over = (by: number, far = 1.7): number => 1 + (far + 1) * (by - 1) ** 3 + far * (by - 1) ** 2;
const middle = (box: Box): readonly [number, number] => [box.left + box.width / 2, box.top + box.height / 2];

const circle = (x: number, y: number, radius: number): Shape => ({ x, y, w: 2 * radius, h: 2 * radius, r: radius });

/** The paint at a share `t` of its time. */
export function pourShapes(t: number, ends: Ends): Shape[] {
  const { from, bubble, glass, last } = ends;
  const [bx, by] = middle(bubble);
  // the point of the coloured part that looks at the bubble
  const sx = clamp(bx, from.left + Math.min(8, from.width / 2), from.left + from.width - Math.min(8, from.width / 2));
  const sy = clamp(by, from.top, from.top + from.height);
  const far = Math.max(1, Math.hypot(bx - sx, by - sy));
  const [ux, uy] = [(bx - sx) / far, (by - sy) / far];
  const root = clamp(Math.min(from.width, from.height) / 2 + 5, 10, 17);

  const shapes: Shape[] = [];
  // the drop: from the element, or on its way from the one before
  const shot = last === null ? over(span(t, 0.08, 0.45) ** 1.7, 1.2) : out(span(t, 0, 0.42));
  const [ox, oy] = last === null ? [sx, sy] : middle(last);
  const x = lerp(ox, bx, shot);
  const y = lerp(oy, by, shot);
  const size = last === null ? lerp(root * 0.7, root * 1.25, clamp(shot)) : lerp(18, root * 1.25, shot);

  // the bulge: it swells, gives the drop off, swings back and is gone
  const swell = out(span(t, 0, 0.12));
  const back = span(t, 0.24, 0.55);
  const lean = last === null ? swell * 6 * (1 - back) - Math.sin(back * Math.PI * 2) * 5 * (1 - back)
    : Math.sin(span(t, 0, 0.45) * Math.PI) * Math.min(far * 0.45, 46);
  const bulge = root * swell * (1 - span(t, 0.38, 0.58)) * (1 + 0.25 * Math.sin(span(t, 0, 0.2) * Math.PI));
  const [hx, hy] = [sx + ux * lean, sy + uy * lean];
  if (bulge > 1) {
    // small coloured parts (a dot, a line, a tag) swell as they are
    if (from.width <= 64 && from.height <= 30 && lean < 10) {
      const grow = 8 * swell * (1 - back);
      const [fx, fy] = middle(from);
      shapes.push({ x: fx, y: fy, w: from.width + grow, h: from.height + grow,
        r: Math.min(from.width, from.height) / 2 + grow / 2 });
    }
    shapes.push(circle(hx, hy, bulge));
  }
  // the neck between the two: thinner the longer it gets, and then it tears. Under NECK the filter would
  // swallow it, so it goes from that to nothing at once
  const length = Math.hypot(x - hx, y - hy);
  const thick = Math.min(bulge, size) * (1 - 0.5 * span(length, 20, TEARS));
  if (bulge > 1 && length < TEARS && t < 0.45) {
    const beads = Math.ceil(length / 5);
    for (let bead = 1; bead < beads; bead += 1) {
      const at = bead / beads;
      // waisted: thinnest in the middle
      const waist = 1 - 0.55 * Math.sin(at * Math.PI) * span(length, 12, TEARS);
      shapes.push(circle(lerp(hx, x, at), lerp(hy, y, at), Math.max(NECK, thick * waist)));
    }
  }

  // it divides: into the bubble, and into the window where there is one
  const open = span(t, 0.32, 0.54);
  if (open === 0) {
    // drawn out along its way while it flies
    shapes.push(circle(x, y, size));
    shapes.push(circle(x - ux * size * 0.7 * (1 - span(t, 0.2, 0.34)), y - uy * size * 0.7 * (1 - span(t, 0.2, 0.34)),
      size * 0.75));
    return shapes;
  }
  for (const into of glass === null ? [bubble] : [bubble, glass]) {
    const [tx, ty] = middle(into);
    const way = over(open, 1.1);
    const wide = lerp(2 * size, into.width - 2, way);
    const high = lerp(2 * size, into.height - 2, over(span(open, 0.1, 1), 1.4));
    shapes.push({ x: lerp(x, tx, out(open)), y: lerp(y, ty, out(open)), w: wide, h: high,
      // round as a drop for most of the way, square only as it lands
      r: lerp(Math.min(wide, high) / 2, 10, open ** 3) });
  }
  return shapes;
}

/** How much of the bubble (and window) shows, and of the paint over it. */
export function pourAlpha(t: number): { readonly under: number; readonly paint: number } {
  return { under: span(t, SHOWN, 0.53), paint: 1 - span(t, SHOWN + 0.04, GONE) };
}

const SVG = "http://www.w3.org/2000/svg";

function part(name: string, attributes: Readonly<Record<string, string | number>>): SVGElement {
  const element = document.createElementNS(SVG, name) as SVGElement;
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
}

let running: (() => void) | null = null;

/** Takes the paint away at once; what was under it shows as it is. */
export function stopPour(): void {
  running?.();
}

export interface Pour {
  readonly bubble: HTMLElement;
  /** The window above a finger, looked up at every frame: it moves and may be put away. */
  readonly glass: () => HTMLElement | null;
  readonly from: Box;
  readonly color: string;
  readonly last: { readonly box: Box; readonly color: string } | null;
}

/** Runs one pour over the window. Nothing waits for it: the bubble is in its place from the start. */
export function pour({ bubble, glass, from, color, last }: Pour): void {
  stopPour();
  if (typeof requestAnimationFrame !== "function" || typeof bubble.getBoundingClientRect !== "function") return;
  const layer = document.createElement("div");
  layer.className = "tip-pour";
  layer.setAttribute("aria-hidden", "true");
  layer.inert = true;
  const svg = part("svg", { width: "100%", height: "100%" });
  const filter = part("filter", { id: "tip-goo", x: "-25%", y: "-25%", width: "150%", height: "150%",
    "color-interpolation-filters": "sRGB" });
  filter.append(part("feGaussianBlur", { in: "SourceGraphic", stdDeviation: 5, result: "soft" }),
    part("feColorMatrix", { in: "soft", type: "matrix", values: "1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 24 -10" }));
  const paint = part("g", { filter: "url(#tip-goo)" });
  svg.append(filter, paint);
  layer.append(svg);
  document.body.append(layer);
  if (typeof layer.showPopover === "function") {
    layer.popover = "manual";
    layer.showPopover();
  }
  const rects: SVGElement[] = [];
  const hidden = new Set<HTMLElement>();
  const time = last === null ? POUR_MS : TRAVEL_MS;
  let start: number | null = null;
  let frame = 0;
  const end = (): void => {
    cancelAnimationFrame(frame);
    for (const element of hidden) element.style.opacity = "";
    layer.remove();
    running = null;
  };
  running = end;
  const draw = (): void => {
    const now = performance.now();
    start ??= now;
    const t = (now - start) / time;
    const box = bubble.getBoundingClientRect();
    if (t >= 1 || !bubble.isConnected || box.width === 0) {
      end();
      return;
    }
    const window_ = glass();
    const shapes = pourShapes(t, { from, bubble: box, last: last?.box ?? null,
      glass: window_ === null || window_.style.visibility === "hidden" ? null : window_.getBoundingClientRect() });
    while (rects.length < shapes.length) {
      const rect = part("rect", {});
      rects.push(rect);
      paint.append(rect);
    }
    rects.forEach((rect, index) => {
      const shape = shapes[index];
      rect.setAttribute("width", shape === undefined ? "0" : Math.max(0, shape.w).toFixed(1));
      if (shape === undefined) return;
      rect.setAttribute("x", (shape.x - shape.w / 2).toFixed(1));
      rect.setAttribute("y", (shape.y - shape.h / 2).toFixed(1));
      rect.setAttribute("height", Math.max(0, shape.h).toFixed(1));
      rect.setAttribute("rx", Math.max(0, shape.r).toFixed(1));
    });
    // on the way from the last one the paint takes the new colour
    const mixed = last === null ? color
      : `color-mix(in srgb, ${color} ${Math.round(span(t, 0, 0.45) * 100)}%, ${last.color})`;
    // spreading out, it thins to the tint of the bubble it becomes
    paint.style.fill = `color-mix(in srgb, ${mixed} ${Math.round(100 - 55 * span(t, 0.34, 0.55))}%, var(--surface-2))`;
    const alpha = pourAlpha(t);
    layer.style.opacity = alpha.paint.toFixed(3);
    for (const element of window_ === null ? [bubble] : [bubble, window_]) {
      hidden.add(element);
      // the one before is still there to travel from: the window stays, only the words change
      element.style.opacity = last !== null && element === window_ ? "" : alpha.under.toFixed(3);
    }
    frame = requestAnimationFrame(draw);
  };
  draw();
}
