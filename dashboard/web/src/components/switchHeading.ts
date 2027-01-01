// A setting that is simply on or off: its heading is the button (D-544 refined 1.1.). Pressed, the whole heading
// fills and stays filled while it is on; pressed again, it drains back to the side it came from (D-641). The word
// On or Off stands in it, so the state is never told by colour alone. Styles: styles.css, "on/off heading".
import { h } from "preact";
import { Tooltip } from "./tooltip.ts";
import type { Text } from "../glossary.ts";

export function SwitchHeading(props: { readonly as: "h2" | "h3"; readonly name: string; readonly on: boolean;
  /** What the setting is for. */
  readonly tip: Text; readonly className?: string; readonly onSet: (on: boolean) => void }) {
  return h(props.as, { className: `onoff-head${props.className === undefined ? "" : ` ${props.className}`}` },
    h(Tooltip, { text: props.tip, control: true, className: "onoff-wrap", children: h("button", { type: "button",
      className: "onoff flow", "aria-pressed": props.on ? "true" : "false", "aria-label": props.name,
      "data-side": "left", "data-spot": `onoff ${props.name}`, onClick: () => props.onSet(!props.on) }, [
      h("span", { className: "onoff-name" }, props.name),
      h("span", { className: "onoff-word", "aria-hidden": "true" }, props.on ? "On" : "Off"),
    ]) }));
}
