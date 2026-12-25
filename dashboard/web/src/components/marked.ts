// The look of a marked (highlighted) project (D-503): its colour area leaks. An uneven paint edge, a run or
// two, a splat at a corner, a few drops outside. It stands still; only the change between plain and marked
// moves (styles.css "marked": vivid grows it out of the edges, minimal fades, off jumps).
//
// Use: give any element that has a project's colour (`themed()`) the class MARKED_HOST and put
// `h(Splatter, { on, seed })` in it as a child. Keep it there while the thing can be marked and switch `on`,
// so that the change can move. It is drawn behind the element's content and outside its box: no text is
// covered and no layout moves. The element must not clip (no overflow: hidden) and is best filled solid.
import { h } from "preact";
import { useId } from "preact/hooks";
import { splatShapes } from "../motion.ts";

export const MARKED_HOST = "marked-host";

export type Edge = "top" | "right" | "bottom" | "left";
const EVERY: readonly Edge[] = ["top", "right", "bottom", "left"];

/** The same numbers for the same seed: a thing looks the same every time it is drawn. */
export function seeded(seed: string): () => number {
  let state = 2166136261;
  for (const letter of seed) state = Math.imul(state ^ letter.charCodeAt(0), 16777619);
  return () => {
    state = Math.imul(state ^ (state >>> 15), 2246822519);
    state = Math.imul(state ^ (state >>> 13), 3266489917);
    return ((state ^= state >>> 16) >>> 0) / 4294967296;
  };
}

/** Half the thickness of an edge strip, and how long its pattern is before it repeats. */
const BAND = 6;
const PERIOD = 137;

/** Bumps along an edge: circles centred on it, so that half of each stands out. */
export function bumps(random: () => number): readonly (readonly [number, number])[] {
  const found: [number, number][] = [];
  for (let at = 5; at < PERIOD - 5;) {
    const r = 1.2 + random() ** 2 * (BAND - 1.4);
    found.push([Math.round(Math.min(at, PERIOD - r)), Math.round(r * 10) / 10]);
    at += r + 3 + random() * 9;
  }
  return found;
}

export function Splatter(props: { readonly on: boolean; readonly seed: string; readonly edges?: readonly Edge[] }) {
  const id = useId();
  const edges = props.edges ?? EVERY;
  const random = seeded(props.seed);
  const between = (low: number, high: number): number => Math.round(low + random() * (high - low));
  const strips = edges.map((edge) => {
    const flat = edge === "top" || edge === "bottom";
    const pattern = `${id}-${edge}`;
    return h("svg", { key: edge, className: `mk-edge mk-edge--${edge}`, focusable: "false" }, [
      h("pattern", { id: pattern, patternUnits: "userSpaceOnUse", x: flat ? between(0, PERIOD) : 0,
        y: flat ? 0 : between(0, PERIOD), width: flat ? PERIOD : 2 * BAND, height: flat ? 2 * BAND : PERIOD },
      bumps(random).map(([at, r]) => h("circle", { cx: flat ? at : BAND, cy: flat ? BAND : at, r }))),
      h("rect", { width: "100%", height: "100%", fill: `url(#${pattern})` }),
    ]);
  });
  const splat = splatShapes(random);
  const corner = edges.includes("top")
    ? h("svg", { className: "mk-splat", viewBox: "-70 -70 140 140", focusable: "false" },
      [h("path", { d: splat.pool }), ...splat.fingers.map((d, at) => h("path", { key: at, d }))])
    : null;
  const runs = edges.includes("bottom") ? [between(12, 34), between(62, 84)].map((left, at) => h("span", {
    key: `run${at}`, className: "mk-run", style: { left: `${left}%`, "--mk-long": `${between(8, 16) - at * 3}px` },
  })) : [];
  const drops = [
    edges.includes("top") ? { left: `${between(48, 74)}%`, top: `${-between(9, 11)}px`, size: between(4, 6) } : null,
    edges.includes("left") ? { left: `${-between(9, 11)}px`, top: `${between(48, 76)}%`, size: between(4, 5) } : null,
    edges.includes("right") ? { right: `${-between(9, 12)}px`, top: `${between(40, 70)}%`, size: between(4, 6) } : null,
  ].filter((drop) => drop !== null).map(({ size, ...at }, index) => h("span", { key: `drop${index}`,
    className: "mk-drop", style: { ...at, width: `${size}px`, height: `${size}px` } }));
  return h("span", { className: "mk", "data-on": props.on ? "true" : "false", "aria-hidden": "true" },
    [...strips, corner, ...runs, ...drops]);
}
