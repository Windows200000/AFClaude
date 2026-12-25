// A sliding switch (On / Paused, dark mode, "Only for me"): the knob slides like a drop and the track's colour
// pours in behind it while the old one drains (slide.ts). Only the looks: the button around it does the
// switching and says the state. Each colour is a face of its own with the word on it, so the word changes with
// the paint; the old face is hidden except while it drains.
import { h } from "preact";
import { useLayoutEffect, useRef } from "preact/hooks";
import { Icon, type IconName } from "./icons.ts";
import { slideSwitch } from "./slide.ts";

export type SwitchLevel = "ok" | "warn" | "error" | "dark" | "light";

interface Face {
  readonly level: SwitchLevel;
  readonly side: "left" | "right";
  readonly word: string | undefined;
}

function face(className: string, key: string, shown: Face) {
  return h("span", { key, className, "data-level": shown.level, "data-side": shown.side,
    "aria-hidden": className === "sw-old" ? "true" : undefined },
  shown.word === undefined ? null : h("span", { className: "sw-word" }, shown.word));
}

export function SlideTrack(props: { readonly level: SwitchLevel; readonly knob: "left" | "right";
  readonly word?: string; readonly icon?: IconName }) {
  const track = useRef<HTMLSpanElement>(null);
  const now: Face = { level: props.level, side: props.knob, word: props.word };
  const kept = useRef<{ now: Face; before: Face | null }>({ now, before: null });
  if (kept.current.now.level !== now.level || kept.current.now.side !== now.side) {
    kept.current = { now, before: kept.current.now };
  }
  const { before } = kept.current;
  // after the redraw and before it is painted
  useLayoutEffect(() => {
    if (kept.current.before !== null && track.current !== null) {
      slideSwitch(track.current, kept.current.before, kept.current.now);
    }
  }, [props.level, props.knob]);
  return h("span", { ref: track, className: "sw-track", "data-level": props.level, "data-side": props.knob }, [
    h("span", { key: "glass", className: "sw-glass", "aria-hidden": "true" }),
    before === null ? null : face("sw-old", "old", before),
    face("sw-liquid", "liquid", now),
    h("span", { key: "knob", className: "sw-knob", "aria-hidden": "true" },
      props.icon === undefined ? null : h(Icon, { name: props.icon })),
  ]);
}
