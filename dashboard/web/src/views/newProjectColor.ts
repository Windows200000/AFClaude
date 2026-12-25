// With "Only for me" on, a new project has no colour of the reader's yet: it asks, with the colour furthest
// from all of theirs already chosen.
import { h } from "preact";
import { useState } from "preact/hooks";
import { suggest, type CheckId, type FixedColor, type NamedColor } from "../colorMath.ts";
import { ColorPicker } from "../colorPicker.ts";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { projectVars } from "../projectColor.ts";

export function NewProjectColor(props: {
  readonly name: string;
  readonly others: readonly NamedColor[];
  readonly status: readonly FixedColor[];
  readonly checks: readonly CheckId[];
  readonly onChecks: (checks: CheckId[]) => void;
  /** The reader's colour for the project. */
  readonly onDone: (color: string) => void;
}) {
  // once: the furthest from the others is a search through the colours
  const [suggested] = useState(() => suggest(props.others, props.checks, props.status));
  const [color, setColor] = useState(suggested);
  const changed = color !== suggested;
  return h(Dialog, { wide: true, title: `Your colour for ${props.name}`, onClose: () => props.onDone(suggested),
    children: h("div", { className: "themed cp-new", style: projectVars(color) }, [
      h("p", null, "A new project. This colour is the furthest from your others; only you see it."),
      h(ColorPicker, { value: color, others: props.others, status: props.status, onChange: setColor,
        checks: props.checks, onChecksChange: props.onChecks }),
      h("div", { className: "cp-new-buttons" },
        h(Tooltip, { control: true, short: "Keep the colour that was chosen for you.",
          verbose: "The suggestion becomes your colour for this project. You can change it here at any time.",
          children: h("button", { type: "button", className: changed ? "button button--quiet" : "button",
            onClick: () => props.onDone(suggested) }, "Keep it") }),
        h(Tooltip, { control: true, short: "Take the colour you picked here.",
          verbose: "Press a spot of the area, slide the hue or type a code, then take it here.",
          children: h("button", { type: "button", className: changed ? "button" : "button button--quiet",
            disabled: !changed, onClick: () => props.onDone(color) }, "Change") })),
    ]) });
}
