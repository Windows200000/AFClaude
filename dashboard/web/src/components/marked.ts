// The look of a marked (highlighted) project (D-503): its colour area leaks. Straight edges with a swell here
// and there, a few runs from the lower one, a splat at a corner, round drops beside it. It stands still; only the change between plain and marked
// moves (styles.css "marked": vivid grows it out of the edges, minimal fades, off jumps).
//
// Use: give any element that has a project's colour (`themed()`) the class MARKED_HOST and put
// `h(Splatter, { on, seed: name })` in it as a child (`small` for a chip). Keep it there while the thing can be marked and switch `on`,
// so that the change can move. It is drawn behind the element's content and outside its box: no text is
// covered and no layout moves. The element must not clip (no overflow: hidden) and is best filled solid.
import { h } from "preact";
import { useId } from "preact/hooks";

export const MARKED_HOST = "marked-host";

export type Edge = "top" | "right" | "bottom" | "left";
const EVERY: readonly Edge[] = ["top", "right", "bottom", "left"];

/** A small thing of a project's that only is there once (a tag, a chip): its class and its mark, both empty
 * while the project is not highlighted. */
export interface Lit {
  readonly name: string;
  readonly highlighted?: boolean;
}

export const litClass = (project: Lit | null): string => project?.highlighted === true ? ` ${MARKED_HOST}` : "";

export const litMark = (project: Lit | null) => project?.highlighted === true
  ? h(Splatter, { key: "mark", on: true, seed: project.name, small: true }) : null;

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

/** A run of paint `long` deep and `wide`: it widens where it leaves the edge and ends in a heavy round bead. */
function run(long: number, wide: number): readonly [string, number] {
  const bead = wide / 2 + 1.6;
  const [left, right] = [14 - wide / 2, 14 + wide / 2];
  const stop = long - bead;
  return [`M${left - 7} 0Q${left} 1 ${left} 8C${left} ${stop * 0.6} ${left + 0.8} ${stop * 0.8} ${14 - bead} ${stop}`
    + `A${bead} ${bead} 0 1 0 ${14 + bead} ${stop}C${right - 0.8} ${stop * 0.8} ${right} ${stop * 0.6} ${right} 8`
    + `Q${right} 1 ${right + 7} 0Z`, bead];
}

/** A low, long swell of an edge: flat where it joins it, fatter to one side. `upright` for a side's edge,
 * with its joint on the right. */
function swell(random: () => number, upright: boolean): string {
  const peak = 30 + Math.round(random() * 40);
  const at = (along: number, up: number): string => upright ? `${up} ${along}` : `${along} ${up}`;
  return `M${at(0, 10)}C${at(peak * 0.4, 10)} ${at(peak * 0.5, 0)} ${at(peak, 0)}`
    + `C${at(peak + (100 - peak) * 0.55, 0)} ${at(peak + (100 - peak) * 0.5, 10)} ${at(100, 10)}Z`;
}

export interface SplatterProps {
  readonly on: boolean;
  /** The thing's name: its own shape, the same every time. */
  readonly seed: string;
  readonly edges?: readonly Edge[];
  /** A chip: one run and a drop or two. */
  readonly small?: boolean;
  /** It has just been marked and was not here before: grow in all the same. */
  readonly fresh?: boolean;
}

export function Splatter(props: SplatterProps) {
  const edges = props.edges ?? EVERY;
  const small = props.small === true;
  const random = seeded(props.seed);
  const between = (low: number, high: number): number => Math.round(low + random() * (high - low));
  const px = (value: number): string => `${value}px`;

  // the edges stay mostly straight: a swell here and there
  const swells = edges.filter((edge) => !small && (edge === "bottom" || random() < 0.7)).map((edge) => {
    const flat = edge === "top" || edge === "bottom";
    const length = between(22, flat ? 40 : 60);
    const at = between(6, 94 - length);
    const deep = between(3, flat ? 5 : 4);
    return h("svg", { key: `swell-${edge}`, className: `mk-swell mk-swell--${edge}`,
      viewBox: flat ? "0 0 100 10" : "0 0 10 100", preserveAspectRatio: "none", focusable: "false",
      style: flat ? { left: `${at}%`, width: `${length}%`, height: px(deep) }
        : { top: `${at}%`, height: `${length}%`, width: px(deep) } },
    h("path", { d: swell(random, !flat) }));
  });

  // runs of clearly different lengths, apart from each other; which lane has the long one differs
  const lanes = small ? [between(18, 70)] : [between(10, 22), between(40, 56), between(72, 86)];
  const from = between(0, lanes.length - 1);
  const longs = small ? [between(9, 12)] : [between(18, 22), between(8, 11), between(12, 15)];
  const runs = edges.includes("bottom") ? longs.slice(0, small ? 1 : between(2, 3)).map((long, index) => {
    const left = lanes[(from + index) % lanes.length]!;
    const [d] = run(long, small ? 4 : index === 0 ? between(5, 6) : 4);
    return h("svg", { key: `run${index}`, className: "mk-run", width: "28", height: long, focusable: "false",
      style: { left: `calc(${left}% - 14px)` } }, h("path", { d }));
  }) : [];

  // one splat at a top corner, with a few round drops of different sizes beside it
  const side = random() < 0.5 ? "left" : "right";
  const way = side === "left" ? 1 : -1;
  const splat = edges.includes("top") && !small
    ? h("svg", { className: `mk-splat mk-splat--${side}`, width: "44", height: "34", viewBox: "-22 -17 44 34",
      focusable: "false" }, [
      h("circle", { cx: 0, cy: 0, r: between(7, 9) }),
      h("ellipse", { cx: way * between(7, 10), cy: -between(1, 2), rx: between(6, 7), ry: between(4, 5) }),
      h("circle", { cx: -way * between(2, 4), cy: between(6, 7), r: between(4, 5) }),
    ]) : null;
  const sizes = small ? [5, 3] : [between(8, 9), between(4, 5), 3];
  // a small thing's drops stay at its side: above it stands other text
  const places = small
    ? [{ [side]: px(-between(6, 8)), top: px(-between(1, 3)) },
      { [side]: px(between(4, 10)), top: px(-4) }]
    : [{ [side]: px(between(32, 40)), top: px(-between(11, 13)) },
      { [side]: px(-between(10, 12)), top: px(between(24, 30)) },
      { [side]: px(between(54, 66)), top: px(-between(7, 9)) }];
  const drops = edges.includes("top") ? places.slice(0, between(small ? 1 : 2, places.length)).map((at, index) =>
    h("span", { key: `drop${index}`, className: "mk-drop",
      style: { ...at, width: px(sizes[index]!), height: px(sizes[index]!) } })) : [];

  return h("span", { className: `mk${props.fresh === true ? " mk--fresh" : ""}`,
    "data-on": props.on ? "true" : "false", "aria-hidden": "true" }, [...swells, splat, ...runs, ...drops]);
}

/** A piece of paint as a mask: drawn at its own size, so that no height stretches it. */
const shape = (width: number, height: number, inner: string): string => {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}">${inner}</svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
};

/** The project-coloured line at the left of a highlighted project's thing, as a stroke of paint (D-550): a rough
 * start, a middle of uneven width that repeats, a run with its drop at the end. The same for the same project,
 * and still. */
export function PaintedLine(props: { readonly seed: string }) {
  const random = seeded(`line ${props.seed}`);
  const between = (low: number, high: number): number => Math.round((low + random() * (high - low)) * 10) / 10;
  const mask = (image: string) => ({ maskImage: image, WebkitMaskImage: image });
  // every piece meets the next one between x = 2 and x = 7
  const start = shape(10, 8, `<path d="M2 8C${between(0, 2)} 3 3 ${between(0, 2)} ${between(4, 6)} 2`
    + `C7 0 ${between(8, 10)} 3 7 8Z"/>`);
  const along = shape(10, 64, `<path d="M2 0H7C${between(8, 10)} 14 ${between(5, 6)} 24 ${between(7, 9)} 34`
    + `S${between(5, 8)} 54 7 64H2C${between(0.5, 3)} 50 ${between(2, 4)} 40 ${between(0.5, 2)} 30`
    + `S${between(1, 3)} 10 2 0Z"/>`);
  const long = between(9, 12);
  const end = shape(10, 18, `<path d="M2 0H7C7 5 6 6 6 ${long}A2 2 0 1 1 2.6 ${long}C2.8 6 2 5 2 0Z"/>`
    + `<circle cx="${between(6.5, 8)}" cy="${between(15, 16)}" r="1.4"/>`);
  return h("span", { className: "mk-line", "aria-hidden": "true" }, [
    h("span", { key: "start", className: "mk-line-start", style: mask(start) }),
    h("span", { key: "along", className: "mk-line-along", style: mask(along) }),
    h("span", { key: "end", className: "mk-line-end", style: mask(end) }),
    h("span", { key: "drop", className: "mk-line-drop", style: { top: `${between(18, 62)}%` } }),
  ]);
}

/** An element with its project's line at the left: its class and the stroke, both empty while the project is not
 * highlighted. */
export const paintedClass = (project: Lit | null): string => project?.highlighted === true ? " painted" : "";

export const paintedLine = (project: Lit | null) => project?.highlighted === true
  ? h(PaintedLine, { key: "line", seed: project.name }) : null;
