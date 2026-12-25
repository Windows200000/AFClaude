// The theme switch's picture (D-580): a light bulb, its glass full of the app's purple in the dark look and empty
// with white behind it in the light one. The paint is the buttons' liquid (ooze.ts): it rises from the screw base
// and drains back into it, for as long as the page's paint takes, and a press in the middle turns it round as it
// does the page's (themeTurn.ts). Only the looks: the button around it does the switching and says the state.
import { h } from "preact";
import { useLayoutEffect, useRef } from "preact/hooks";
import { motionLevel } from "../motion.ts";
import { empty, flowWay, full, liquid, shapes, STEP_MS } from "../ooze.ts";
import type { Theme } from "../theme.ts";
import { TURN_MS } from "../themeTurn.ts";

/** The box the liquid moves in: the glass, without the screw base below it. */
const GLASS_BOX = { w: 22, h: 22 };
const GLASS = "M11 1.5C5.5 1.5 1.5 5.6 1.5 10.6c0 3.4 1.9 5.4 3.5 7.2 1.2 1.4 1.8 2.4 2 3.7h8"
  + "c0.2-1.3 0.8-2.3 2-3.7 1.6-1.8 3.5-3.8 3.5-7.2 0-5-4-9.1-9.5-9.1Z";
const BASE = "M7.5 24.2h7M8.5 26.8h5";
const FADE_MS = 200;

let seed = 1;

/** The keyframes of the glass filling (to dark) or draining (to light). */
export function bulbFrames(to: Theme, level: "vivid" | "minimal", seed: number): Keyframe[] {
  if (level === "minimal") {
    const [from, goal] = to === "dark" ? [0, 1] : [1, 0];
    return [{ clipPath: "none", opacity: from }, { clipPath: "none", opacity: goal }];
  }
  const of = liquid(GLASS_BOX, "bottom", seed);
  const [from, goal] = to === "dark" ? [empty(of), full(of)] : [full(of), empty(of)];
  return shapes(of, flowWay(of, from, goal, TURN_MS, seed)).map((clipPath) => ({ clipPath }));
}

export function ThemeBulb(props: { readonly theme: Theme }) {
  const paint = useRef<HTMLSpanElement>(null);
  const kept = useRef<{ theme: Theme; movement: Animation | null }>({ theme: props.theme, movement: null });
  // after the redraw and before it is painted
  useLayoutEffect(() => {
    const last = kept.current;
    if (last.theme === props.theme) return;
    last.theme = props.theme;
    const level = motionLevel();
    if (level === "off" || paint.current === null) return last.movement?.cancel();
    if (last.movement?.playState === "running") return last.movement.reverse();
    last.movement?.cancel();
    seed += 1;
    const frames = bulbFrames(props.theme, level, seed);
    last.movement = paint.current.animate(frames,
      { duration: level === "minimal" ? FADE_MS : (frames.length - 1) * STEP_MS });
  }, [props.theme]);
  return h("span", { className: "bulb", "data-level": props.theme, "aria-hidden": "true" }, [
    h("span", { key: "glass", className: "bulb-glass", style: `clip-path: path("${GLASS}")` },
      h("span", { ref: paint, className: "bulb-paint" })),
    h("svg", { key: "line", className: "bulb-line", viewBox: "0 0 22 28", width: 22, height: 28 }, [
      h("path", { key: "glass", d: GLASS }), h("path", { key: "base", d: BASE })]),
  ]);
}
