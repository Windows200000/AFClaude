// The project colour picker (D-460): a colour area (hue across, colourfulness up and down) with a
// lightness slider, clashes hatched right on it, the checks switchable, and a small live example in both
// looks. A clash warns and never locks. Colours no sRGB screen shows are left blank, not clipped.
import { h, type ComponentChildren } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import {
  CHECKS, DEFAULT_CHECKS, STATUS_COLORS, BACKGROUNDS, contrast, hexToLch, hexToRgb, inGamut, judge, lchToRgb,
  maxChroma, rgbToHex, suggest, tint, toByte, type CheckId, type Judge, type Lch, type Mode, type NamedColor,
} from "./colorMath.ts";
import { Tooltip } from "./components/tooltip.ts";

/** The area's own pixels; the style sheet stretches it to the page. */
export const AREA_WIDTH = 360;
export const AREA_HEIGHT = 216;
/** Clashes are judged once per this many pixels in each direction, which keeps dragging smooth. */
export const CELL = 4;
/** The top of the area: all but the few most extreme colours a screen has lie below. */
export const MAX_AREA_CHROMA = 0.28;
export const MIN_LIGHTNESS = 0.3;
export const MAX_LIGHTNESS = 0.85;
const HUE_STEP = 3;
const CHROMA_STEP = 0.01;
const UNAVAILABLE = "Not available: screens can't show this colour.";

/** Where a point of the area (0..1 from the left and from the top) lies in colour. */
export function areaColor(x: number, y: number, l: number): Lch {
  const clamp = (v: number): number => Math.min(1, Math.max(0, v));
  return { l, c: (1 - clamp(y)) * MAX_AREA_CHROMA, h: clamp(x) * 360 };
}

/** The colour a position stands for: its own, or the most colourful one a screen has there. */
export function positionHex({ l, c, h }: Lch): string {
  return rgbToHex(lchToRgb({ l, c: Math.min(c, maxChroma(l, h)), h }));
}

/** An arrow key's move; null for any other key. Shift takes five steps at once. */
export function keyStep(position: Lch, key: string, shift: boolean): Lch | null {
  const times = shift ? 5 : 1;
  const hue = key === "ArrowLeft" ? -1 : key === "ArrowRight" ? 1 : 0;
  const chroma = key === "ArrowDown" ? -1 : key === "ArrowUp" ? 1 : 0;
  if (hue === 0 && chroma === 0) return null;
  // from what is shown, which may be less colourful than what was asked for
  const shown = Math.min(position.c, maxChroma(position.l, position.h));
  return {
    l: position.l,
    c: chroma === 0 ? position.c
      : Math.min(MAX_AREA_CHROMA, Math.max(0, shown + chroma * times * CHROMA_STEP)),
    h: (position.h + hue * times * HUE_STEP + 360) % 360,
  };
}

/** The area's picture at one lightness as RGBA: clear where no screen colour exists, hatched where a
 * clash is, the colour still to be seen between the stripes. */
export function areaPixels(l: number, rules: Judge, out: Uint8ClampedArray): void {
  const clashing: boolean[] = [];
  const shade = l < 0.5 ? 255 : 0;
  for (let y = 0; y < AREA_HEIGHT; y += 1) {
    for (let x = 0; x < AREA_WIDTH; x += 1) {
      const rgb = lchToRgb(areaColor((x + 0.5) / AREA_WIDTH, (y + 0.5) / AREA_HEIGHT, l));
      const at = 4 * (y * AREA_WIDTH + x);
      if (!inGamut(rgb)) {
        out[at + 3] = 0;
        continue;
      }
      const cell = Math.floor(y / CELL) * Math.ceil(AREA_WIDTH / CELL) + Math.floor(x / CELL);
      let clash = clashing[cell];
      if (clash === undefined) {
        const middle = lchToRgb(areaColor((x - x % CELL + CELL / 2) / AREA_WIDTH,
          (y - y % CELL + CELL / 2) / AREA_HEIGHT, l));
        // the edge cells' middles may lie outside: judged by the pixel then
        clash = clashing[cell] = rules.reasons(inGamut(middle) ? middle : rgb).length > 0;
      }
      const stripe = clash && (x + y) % 9 < 3;
      for (let channel = 0; channel < 3; channel += 1) {
        const value = toByte(rgb[channel]!);
        // between the stripes the colour stays as it is; on dark colours the stripes are light
        out[at + channel] = stripe ? value * 0.4 + shade * 0.6 : value;
      }
      out[at + 3] = 255;
    }
  }
}

interface Spot {
  readonly name: string;
  readonly color: string;
  readonly project: boolean;
}

function spotAt(color: string): { readonly x: number; readonly y: number } {
  const { c, h } = hexToLch(color);
  return { x: h / 360 * AREA_WIDTH, y: (1 - Math.min(c, MAX_AREA_CHROMA) / MAX_AREA_CHROMA) * AREA_HEIGHT };
}

/** A dot per other project, a smaller square per status colour, a ring at the chosen spot. */
function drawMarks(context: CanvasRenderingContext2D, spots: readonly Spot[], position: Lch): void {
  for (const spot of spots) {
    const { x, y } = spotAt(spot.color);
    const size = spot.project ? 6 : 4;
    context.beginPath();
    if (spot.project) context.arc(x, Math.min(AREA_HEIGHT - size, Math.max(size, y)), size, 0, 2 * Math.PI);
    else context.rect(x - size, Math.min(AREA_HEIGHT - 2 * size, Math.max(0, y - size)), 2 * size, 2 * size);
    // the outlines first, so that the fill covers their inner halves
    for (const [width, color] of [[6, "#000000"], [4, "#ffffff"]] as const) {
      context.lineWidth = width;
      context.strokeStyle = color;
      context.stroke();
    }
    context.fillStyle = spot.color;
    context.fill();
  }
  const x = position.h / 360 * AREA_WIDTH;
  const y = (1 - Math.min(position.c, maxChroma(position.l, position.h)) / MAX_AREA_CHROMA) * AREA_HEIGHT;
  for (const [width, color] of [[5, "#000000"], [2.5, "#ffffff"]] as const) {
    context.beginPath();
    context.arc(x, y, 10, 0, 2 * Math.PI);
    context.lineWidth = width;
    context.strokeStyle = color;
    context.stroke();
  }
}

/** Sets custom properties through the DOM: the page's CSP forbids style attributes. */
function useColors<T extends Element>(colors: Readonly<Record<string, string>>): { current: T | null } {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const style = (ref.current as unknown as ElementCSSInlineStyle | null)?.style;
    for (const [name, value] of Object.entries(colors)) style?.setProperty(name, value);
  });
  return ref;
}

/** A line, a button and a phase tile in the colour, as one look shows them. */
function Example({ color, mode }: { readonly color: string; readonly mode: Mode }) {
  const shown = tint(color, mode);
  const rgb = hexToRgb(shown);
  const ink = contrast(rgb, [0, 0, 0]) > contrast(rgb, [1, 1, 1]) ? "#000000" : "#ffffff";
  const ref = useColors<HTMLDivElement>({ "--cp-color": shown, "--cp-ink": ink, "--cp-bg": BACKGROUNDS[mode] });
  const tip = (short: string, child: ComponentChildren) => h(Tooltip, { short,
    verbose: `${short} Shown as the ${mode} look draws the colour: made ${mode === "dark" ? "lighter" : "darker"} `
      + "where it would be hard to read.",
    className: "cp-part", children: child });
  return h("div", { ref, className: `cp-mode cp-mode--${mode}`, "data-color": shown },
    h("span", { className: "cp-mode-name" }, mode === "dark" ? "Dark" : "Light"),
    tip("A line in the project's colour.", h("span", { className: "cp-line" })),
    tip("A button of this project (an example only).", h("span", { className: "cp-button" }, "Button")),
    tip("A phase of this project.", h("span", { className: "cp-phase" }, h("b", null, "2"), " Build")));
}

export interface ColorPickerProps {
  /** "#rrggbb" */
  readonly value: string;
  /** The other projects' colours. */
  readonly others: readonly NamedColor[];
  readonly onChange: (color: string) => void;
  /** What else not to look like; the dashboard's status colours if left out. */
  readonly status?: readonly NamedColor[];
  /** The checks that are on, as remembered by the caller; without it the picker holds them itself. */
  readonly checks?: readonly CheckId[];
  readonly onChecksChange?: (checks: CheckId[]) => void;
}

export function ColorPicker(props: ColorPickerProps) {
  const { value, others, onChange, status = STATUS_COLORS } = props;
  const [own, setOwn] = useState<readonly CheckId[]>(DEFAULT_CHECKS);
  const checks = props.checks ?? own;
  // the position keeps the asked-for colourfulness and the hue of greys, which the hex would lose
  const [held, setHeld] = useState(() => ({ value, position: hexToLch(value) }));
  const position = held.value === value ? held.position : hexToLch(value);
  if (held.value !== value) setHeld({ value, position });
  /** What the pointer is over, while it is over the area. */
  const [over, setOver] = useState<string | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const picture = useRef<{ key: string; image: ImageData } | null>(null);
  const dragging = useRef(false);
  const whyId = useId();

  const rules = judge(others, checks, status);
  const reasons = rules.reasons(hexToRgb(value));
  const reduced = position.c - maxChroma(position.l, position.h) > 0.005;

  const choose = (next: Lch): void => {
    const color = positionHex(next);
    setHeld({ value: color, position: next });
    if (color !== value) onChange(color);
  };
  const setChecks = (next: CheckId[]): void => {
    setOwn(next);
    props.onChecksChange?.(next);
  };

  useEffect(() => {
    const element = canvas.current;
    // the tests' DOM draws nothing
    if (element === null || typeof element.getContext !== "function") return undefined;
    const frame = requestAnimationFrame(() => {
      const context = element.getContext("2d");
      if (context === null) throw new Error("the browser gave no 2d canvas for the colour area");
      const key = JSON.stringify([position.l, others, checks, status]);
      if (picture.current?.key !== key) {
        const image = context.createImageData(AREA_WIDTH, AREA_HEIGHT);
        areaPixels(position.l, rules, image.data);
        picture.current = { key, image };
      }
      context.putImageData(picture.current.image, 0, 0);
      drawMarks(context, [...status.map((spot) => ({ ...spot, project: false })),
        ...others.map((spot) => ({ ...spot, project: true }))], position);
    });
    return () => cancelAnimationFrame(frame);
  });

  /** Why the point under the pointer is shaded, or whose marker it is. */
  const describe = (x: number, y: number, width: number, height: number): string => {
    const marked = [...others, ...status].find((spot) => {
      const at = spotAt(spot.color);
      return Math.hypot((at.x / AREA_WIDTH - x / width) * width, (at.y / AREA_HEIGHT - y / height) * height) < 10;
    });
    const name = marked === undefined ? "" : `Marker: ${marked.name}. `;
    const rgb = lchToRgb(areaColor(x / width, y / height, position.l));
    if (!inGamut(rgb)) return name + UNAVAILABLE;
    const why = rules.reasons(rgb);
    return name + (why.length === 0 ? "Free here." : `Here: ${why.join("; ")}.`);
  };

  const pointer = (event: PointerEvent): void => {
    const box = (event.currentTarget as Element).getBoundingClientRect();
    const x = event.clientX - box.left;
    const y = event.clientY - box.top;
    if (dragging.current) {
      const next = areaColor(x / box.width, y / box.height, position.l);
      // an unavailable spot leaves the colour as it is, and the line below says why
      if (inGamut(lchToRgb(next))) {
        choose(next);
        setOver(null);
        return;
      }
    }
    setOver(describe(x, y, box.width, box.height));
  };

  const why = over ?? (reasons.length === 0 ? "No clashes with the checks that are on."
    : `Clashes: ${reasons.join("; ")}. You can still take it.`);
  const tip = (short: string, verbose: string, child: ComponentChildren, className = "") =>
    h(Tooltip, { control: true, short, verbose, className, children: child });
  const button = (text: string, short: string, verbose: string, press: () => void) =>
    tip(short, verbose, h("button", { type: "button", className: "button button--quiet", onClick: press }, text));
  const lightness = Math.round(position.l * 100);

  return h("div", { className: "cp" },
    h("div", { className: "cp-main" },
      h("div", { className: "cp-pick" },
        h("div", {
          className: "cp-area",
          tabIndex: 0,
          role: "application",
          "aria-label": "Colour area. Left and right arrows change the hue, up and down how colourful it is; "
            + "with Shift in bigger steps.",
          "aria-describedby": whyId,
          onKeyDown: (event: KeyboardEvent) => {
            const next = keyStep(position, event.key, event.shiftKey);
            if (next === null) return;
            event.preventDefault();
            setOver(null);
            choose(next);
          },
          onPointerDown: (event: PointerEvent) => {
            dragging.current = true;
            (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
            pointer(event);
          },
          onPointerMove: pointer,
          onPointerUp: () => { dragging.current = false; },
          onPointerCancel: () => { dragging.current = false; },
          // a finger that lifts "leaves" too: what it was told stays
          onPointerLeave: (event: PointerEvent) => { if (event.pointerType === "mouse") setOver(null); },
        }, h("canvas", { ref: canvas, className: "cp-canvas", width: AREA_WIDTH, height: AREA_HEIGHT,
          "aria-hidden": "true" })),
        h("label", { className: "cp-light" }, h("span", null, "Lightness"),
          tip("How light or dark the colour is.", "Left is darker, right is lighter. The area above shows the "
            + "colours there are at this lightness.", h("input", {
            type: "range",
            min: MIN_LIGHTNESS * 100,
            max: MAX_LIGHTNESS * 100,
            step: 1,
            value: String(lightness),
            "aria-valuetext": `${lightness} percent`,
            onInput: (event: Event) => {
              setOver(null);
              choose({ ...position, l: Number((event.currentTarget as HTMLInputElement).value) / 100 });
            },
          }), "cp-range")),
        h("p", { id: whyId, className: reasons.length > 0 && over === null ? "cp-why cp-why--clash" : "cp-why",
          "aria-live": "polite" }, why),
        reduced && h("p", { className: "cp-note" },
          "Less colourful than asked: screens can't show more at this lightness."),
        h("div", { className: "cp-chosen" },
          h("code", null, value),
          button("Suggest a free one", "Picks the colour that is told apart best with the checks that are on.",
            "Takes the colour with the fewest clashes and the most room to the others. A new project gets its "
              + "colour the same way.", () => {
              const color = suggest(others, checks, status);
              setOver(null);
              setHeld({ value: color, position: hexToLch(color) });
              onChange(color);
            }))),
      h("div", { className: "cp-example" }, h(Example, { color: value, mode: "dark" }),
        h(Example, { color: value, mode: "light" }))),
    h("fieldset", { className: "cp-checks" },
      h("legend", null, "Checks"),
      h("div", { className: "cp-all" },
        button("All on", "Switches every check on.", "With every check on there may be little or nothing free. "
          + "A clash only warns.", () => setChecks(CHECKS.map((check) => check.id))),
        button("All off", "Switches every check off: nothing gets shaded.", "Any colour can be taken either way; "
          + "the checks only warn.", () => setChecks([]))),
      h("div", { className: "cp-list" }, CHECKS.map((check) =>
        h(Tooltip, { key: check.id, control: true, short: check.help,
          verbose: `${check.help} While on, the spots that fail it are hatched in the area, and the chosen colour `
            + "says why.", children:
          h("label", { className: "cp-check" },
            h("input", {
              type: "checkbox",
              name: check.id,
              checked: checks.includes(check.id),
              onChange: (event: Event) => {
                const on = (event.currentTarget as HTMLInputElement).checked;
                setChecks(CHECKS.map((other) => other.id)
                  .filter((id) => id === check.id ? on : checks.includes(id)));
              },
            }),
            h("span", null, check.label)) })))));
}
