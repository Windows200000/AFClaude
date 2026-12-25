// On / Paused (D-498): one button, filled in the colour of its state, with its word; a press oozes the other
// state's colour over it (flow.ts, class "toned"). Only the looks and the press: the caller says the state.
import { h } from "preact";
import { Icon } from "./icons.ts";

export type Tone = "ok" | "warn" | "error";

/** Both words take the same room, so that the button never changes its size; only the one said is shown. */
const WORDS = ["On", "Paused", "Problem"] as const;

export function StateButton(props: { readonly tone: Tone; readonly word: typeof WORDS[number];
  readonly paused: boolean; readonly className: string; readonly label: string; readonly onClick: () => void }) {
  const { tone } = props;
  return h("button", {
    type: "button",
    className: `${props.className} toned flow`,
    "data-tone": tone,
    // where a press leads, so that the paint can start with the touch; a problem's outcome isn't known
    "data-next": tone === "error" ? undefined : tone === "ok" ? "warn" : "ok",
    "aria-label": props.label,
    onClick: props.onClick,
  }, [
    h(Icon, { key: "icon", name: props.paused ? "play" : "pause" }),
    h("span", { key: "words", className: "toned-words" }, WORDS.map((word) =>
      h("span", { key: word, className: word === props.word ? "toned-word" : "toned-word toned-word--room",
        "aria-hidden": word === props.word ? undefined : "true", "data-word": word },
      word === props.word ? word : null))),
  ]);
}
