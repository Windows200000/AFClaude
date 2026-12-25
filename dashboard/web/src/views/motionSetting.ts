// The "Animations" slider at the end of the Personalisation page (D-459): three steps, pressed or dragged, with its
// default and the way back to it (D-075).
import { h } from "preact";
import { useLayoutEffect, useRef } from "preact/hooks";
import { slideFill, slideKnob, type Running } from "../components/slide.ts";
import { Tooltip } from "../components/tooltip.ts";
import { droplets, type MotionSetting } from "../motion.ts";
import { motionFor } from "../theme.ts";
import { note } from "./explain.ts";

const CHOICES: readonly { readonly id: MotionSetting; readonly label: string; readonly help: string }[] = [
  { id: "off", label: "Off", help: "Nothing moves." },
  { id: "minimal", label: "Minimal", help: "Plain, short fades and slides, without paint." },
  { id: "vivid", label: "Vivid", help: "Flowing colour, splats and smears." },
];

/** The step under a point of the track. */
export function stepAt(x: number, left: number, width: number): number {
  return Math.max(0, Math.min(CHOICES.length - 1, Math.floor((x - left) / width * CHOICES.length)));
}

/** How much the dashboard moves. Until one is chosen here, a device set to reduce motion has it off. */
export function MotionSettingChoice(props: { readonly value: MotionSetting;
  readonly onChange: (next: MotionSetting) => void }) {
  const drag = useRef<{ x: number; pointer: number } | null>(null);
  const at = CHOICES.findIndex((choice) => choice.id === props.value);
  const knob = useRef<HTMLSpanElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  // what applies while nothing is chosen: the device may ask for less motion
  const standard = CHOICES.find((choice) => choice.id === motionFor(null))!;
  const moving = useRef<{ at: number; running?: Running | undefined }>({ at });
  // the knob is a drop: further to go, longer drawn out; a change on the way turns it from where it is
  useLayoutEffect(() => {
    const was = moving.current;
    const element = knob.current;
    if (element === null || was.at === at) return;
    const track = element.parentElement;
    if (track !== null) slideFill(track, CHOICES[was.at]!.id, at > was.at ? 1 : -1);
    moving.current = { at,
      running: slideKnob(element, was.running, was.at, at, element.offsetWidth, CHOICES.length - 1) };
  }, [at]);
  const pick = (next: number, track: Element): void => {
    const choice = CHOICES[next];
    if (choice === undefined || choice.id === props.value) return;
    props.onChange(choice.id);
    if (choice.id !== "vivid") return;
    const box = track.getBoundingClientRect();
    const middle = (step: number): readonly [number, number] =>
      [box.left + box.width * (step + 0.5) / CHOICES.length, box.top + box.height / 2];
    droplets(middle(at), middle(next),
      getComputedStyle(track).getPropertyValue("--accent").trim() || "#7654ff");
  };
  return h("fieldset", { className: "motion-setting" },
    note("legend", "How much the dashboard moves, at once on every page.", {}, "Animations"),
    h("div", { ref: bar, className: "ms", "data-value": props.value,
      onPointerDown: (event: PointerEvent) => { drag.current = { x: event.clientX, pointer: event.pointerId }; },
      onPointerMove: (event: PointerEvent) => {
        const from = drag.current;
        const track = event.currentTarget as Element;
        // a press that wobbles is still a press
        if (from === null || event.buttons === 0 || Math.abs(event.clientX - from.x) < 12) return;
        track.setPointerCapture?.(from.pointer);
        const box = track.getBoundingClientRect();
        pick(stepAt(event.clientX, box.left, box.width), track);
      },
      onPointerUp: () => { drag.current = null; },
      onPointerCancel: () => { drag.current = null; },
    }, [
      // the track's colour, and the one draining while it changes
      h("span", { key: "old", className: "ms-old", "aria-hidden": "true" }),
      h("span", { key: "paint", className: "ms-paint", "aria-hidden": "true" }),
      h("span", { key: "knob", ref: knob, className: "ms-knob", "aria-hidden": "true" }),
      ...CHOICES.map((choice, index) => h(Tooltip, { key: choice.id, control: true, text: `${choice.help} Until you choose here, a phone or computer set to reduce motion has it off.`,
        children: h("button", { type: "button", className: "motion-choice", name: "motion", value: choice.id,
          "aria-pressed": props.value === choice.id ? "true" : "false",
          onClick: (event: Event) => pick(index, (event.currentTarget as Element).closest(".ms")!) }, choice.label) })),
    ]),
    // the line is always there, so that nothing below moves
    h("div", { className: "ms-default" }, [
      h("span", { key: "text" }, props.value === standard.id ? `Default: ${standard.label}`
        : `Changed. Default: ${standard.label}`),
      props.value === standard.id ? null : h(Tooltip, { key: "back", control: true,
        text: "Sets the animations back to the default.",
        children: h("button", { type: "button", className: "link-button", name: "motion-default",
          onClick: () => pick(CHOICES.indexOf(standard), bar.current!) }, `Back to ${standard.label}`) }),
    ]));
}
