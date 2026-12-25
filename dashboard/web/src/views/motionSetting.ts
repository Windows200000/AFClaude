// The "Animations" slider under Settings, General (D-459): three steps, pressed or dragged.
import { h } from "preact";
import { useRef } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { fanfare, type MotionSetting } from "../motion.ts";
import { note, tip } from "./explain.ts";

const CHOICES: readonly { readonly id: MotionSetting; readonly label: string; readonly help: string }[] = [
  { id: "off", label: "Off", help: "Nothing moves." },
  { id: "minimal", label: "Minimal", help: "Plain, short slides and fades." },
  { id: "vivid", label: "Vivid", help: "Flowing colour, splats and smears." },
];

/** The step under a point of the track. */
export function stepAt(x: number, left: number, width: number): number {
  return Math.max(0, Math.min(CHOICES.length - 1, Math.floor((x - left) / width * CHOICES.length)));
}

/** The colours thrown on arriving at "vivid": the app's own and those of the projects on the page. */
function paints(track: Element): string[] {
  const own = getComputedStyle(track).getPropertyValue("--accent").trim() || "#7654ff";
  const projects = [...document.querySelectorAll(".themed")]
    .map((element) => getComputedStyle(element).getPropertyValue("--p").trim()).filter((color) => color !== "");
  return [...new Set([own, ...projects])].slice(0, 6);
}

/** How much the dashboard moves. Until one is chosen here, a device set to reduce motion has it off. */
export function MotionSettingChoice(props: { readonly value: MotionSetting;
  readonly onChange: (next: MotionSetting) => void }) {
  const drag = useRef<{ x: number; pointer: number } | null>(null);
  const at = CHOICES.findIndex((choice) => choice.id === props.value);
  const pick = (next: number, track: Element): void => {
    const choice = CHOICES[next];
    if (choice === undefined || choice.id === props.value) return;
    props.onChange(choice.id);
    if (choice.id !== "vivid") return;
    const box = track.getBoundingClientRect();
    const middle = (step: number): readonly [number, number] =>
      [box.left + box.width * (step + 0.5) / CHOICES.length, box.top + box.height / 2];
    fanfare(middle(at), middle(next), paints(track));
  };
  return h("fieldset", { className: "motion-setting" },
    note("legend", tip("How much the dashboard moves.", "It counts at once, on every page."), {}, "Animations"),
    h("div", { className: "ms", "data-value": props.value,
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
      h("span", { key: "knob", className: "ms-knob", "aria-hidden": "true" }),
      ...CHOICES.map((choice, index) => h(Tooltip, { key: choice.id, control: true, short: choice.help,
        verbose: `${choice.help} Until you choose here, a phone or computer set to reduce motion has it off.`,
        children: h("button", { type: "button", className: "motion-choice", name: "motion", value: choice.id,
          "aria-pressed": props.value === choice.id ? "true" : "false",
          onClick: (event: Event) => pick(index, (event.currentTarget as Element).closest(".ms")!) }, choice.label) })),
    ]));
}
