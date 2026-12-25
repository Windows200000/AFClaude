// The "Animations" switch under Settings, General (D-459).
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import type { MotionSetting } from "../motion.ts";
import { note, tip } from "./explain.ts";

const CHOICES: readonly { readonly id: MotionSetting; readonly label: string; readonly help: string }[] = [
  { id: "vivid", label: "Vivid", help: "Movement, and now and then a splash of a project's colour." },
  { id: "minimal", label: "Minimal", help: "Movement only: no splats and smears." },
  { id: "off", label: "Off", help: "Nothing moves." },
];

/** How much the dashboard moves. A device set to reduce motion has it off whatever is chosen. */
export function MotionSettingChoice(props: { readonly value: MotionSetting;
  readonly onChange: (next: MotionSetting) => void }) {
  return h("fieldset", { className: "motion-setting" },
    note("legend", tip("How much the dashboard moves.", "It counts at once, on every page."), {}, "Animations"),
    CHOICES.map((choice) => h(Tooltip, { key: choice.id, control: true, short: choice.help,
      verbose: `${choice.help} If your phone or computer is set to reduce motion, nothing moves either way.`,
      children: h("button", { type: "button", className: "motion-choice", name: "motion", value: choice.id,
        "aria-pressed": props.value === choice.id ? "true" : "false",
        onClick: () => props.onChange(choice.id) }, choice.label) })));
}
