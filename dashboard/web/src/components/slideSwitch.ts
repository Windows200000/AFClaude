// A sliding switch (On / Paused, dark mode): the knob slides like a drop and the track's colour flows after it
// (flow.ts watches data-level). Only the looks: the button around it does the switching and says the state.
import { h } from "preact";
import { Icon, type IconName } from "./icons.ts";

export type SwitchLevel = "ok" | "warn" | "error" | "dark" | "light";

export function SlideTrack(props: { readonly level: SwitchLevel; readonly knob: "left" | "right";
  readonly word?: string; readonly icon?: IconName }) {
  return h("span", { className: "sw-track", "data-level": props.level, "data-side": props.knob }, [
    h("span", { key: "liquid", className: "sw-liquid", "aria-hidden": "true" }),
    props.word === undefined ? null : h("span", { key: "word", className: "sw-word" }, props.word),
    h("span", { key: "knob", className: "sw-knob", "aria-hidden": "true" },
      props.icon === undefined ? null : h(Icon, { name: props.icon })),
  ]);
}
