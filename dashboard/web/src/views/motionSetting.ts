// The "Animations" switch under Settings, General (D-459).
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import type { MotionSetting } from "../motion.ts";
import { note, tip } from "./explain.ts";

const CHOICES: readonly { readonly id: MotionSetting; readonly label: string; readonly help: string }[] = [
  { id: "on", label: "On", help: "Movement, and now and then a splash of a project's colour." },
  { id: "calm", label: "Calm", help: "Movement only: no splats and smears." },
  { id: "off", label: "Off", help: "Nothing moves." },
];

/** How much the dashboard moves. A device set to reduce motion has it off whatever is chosen. */
export function MotionSettingChoice(props: { readonly value: MotionSetting;
  readonly onChange: (next: MotionSetting) => void }) {
  return h("fieldset", { className: "motion-setting" },
    note("legend", tip("How much the dashboard moves.", "This browser remembers the choice."), {}, "Animations"),
    CHOICES.map((choice) => h(Tooltip, { key: choice.id, control: true, short: choice.help,
      verbose: `${choice.help} If your phone or computer is set to reduce motion, nothing moves either way.`,
      children: h("label", { className: "motion-choice" },
        h("input", { type: "radio", name: "motion", value: choice.id, checked: props.value === choice.id,
          onChange: () => props.onChange(choice.id) }),
        h("span", null, choice.label)) })));
}
