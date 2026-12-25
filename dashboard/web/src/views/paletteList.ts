// Stands where the colour picker goes (D-460), with its props: a plain list of the palette's colours.
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { PALETTE, type NamedColor } from "../projectColor.ts";
import { themed } from "./parts.ts";

export interface ColorPickerProps {
  /** "#rrggbb" */
  readonly value: string;
  /** The other projects' colours. */
  readonly others: readonly NamedColor[];
  readonly onChange: (color: string) => void;
}

export function ColorPicker(props: ColorPickerProps) {
  return h("div", { className: "swatches", role: "group", "aria-label": "Colours" }, PALETTE.map((entry) => {
    const taken = props.others.filter((other) => other.color === entry.color).map((other) => other.name);
    const note = taken.length === 0 ? "" : ` Also used by ${taken.join(", ")}.`;
    return h(Tooltip, {
      key: entry.color,
      short: `${entry.name}.${note}`,
      verbose: `${entry.name}, ${entry.color}.${note} Press to give the project this colour.`,
      control: true,
      children: h("button", {
        type: "button",
        ...themed("swatch", { id: entry.name, color: entry.color }),
        "aria-label": `${entry.name}${note}`,
        "aria-pressed": entry.color === props.value ? "true" : "false",
        onClick: () => props.onChange(entry.color),
      }),
    });
  }));
}
