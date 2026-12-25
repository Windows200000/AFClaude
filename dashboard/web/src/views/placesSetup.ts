// The set-up's question where chats may run on this server (D-455): which of the two are wanted, and with
// both, which one new projects start with. Changeable later in the general settings.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { sendingNow } from "../welcome/pool.ts";
import { AuthCard } from "./auth.ts";
import { note } from "./explain.ts";
import { PlaceChoice, type Offered, type Place, type Places } from "./places.ts";

const OFFERED: readonly { readonly offered: Offered; readonly label: string; readonly says: string;
  readonly tip: string }[] = [
  { offered: "both", label: "Both", says: "Each project says which",
    tip: "Both are set up, and a project's settings choose between them." },
  { offered: "own", label: "Own spaces only", says: "Nothing runs on the server itself",
    tip: "The careful choice: no chat can reach the server or another project." },
  { offered: "server", label: "This server only", says: "Every chat can reach it all",
    tip: "The simplest, and fine while only you write to the chats." },
];

export function PlacesSetup(props: { readonly onDone: (places: Places) => void }) {
  const [offered, setOffered] = useState<Offered>("both");
  const [usual, setUsual] = useState<Place>("own");
  return h(AuthCard, { title: "Where may chats run?", children: [
    note("p", "Chats are Claude working on a project. This can be changed later in the settings.", {},
      "On the server itself, or in a space each project has to itself."),
    h("div", { key: "offered", className: "places-offered", role: "group", "data-one": true,
      "aria-label": "Which are set up" }, OFFERED.map((choice) => h(Tooltip, { key: choice.offered, text: choice.tip,
      control: true, className: "pj-kind-wrap",
      children: h("button", { type: "button", className: "pj-kind flow",
        "aria-pressed": offered === choice.offered ? "true" : "false", onClick: () => setOffered(choice.offered) }, [
        h("strong", null, choice.label), h("span", null, choice.says),
      ]) }))),
    // only with both is there a usual one to say (D-538)
    offered !== "both" ? null : h("div", { key: "usual", className: "places-usual" }, [
      note("h2", "What a new project gets until you choose otherwise.", {}, "New projects start"),
      h(PlaceChoice, { value: usual, onChoose: setUsual, label: "Where new projects start" }),
    ]),
    h(Tooltip, { key: "go", text: "Keeps this and goes on.", control: true,
      children: h("button", { type: "button", className: "button",
        onClick: () => {
        sendingNow();
        props.onDone({ offered, usual: offered === "both" ? usual : offered });
      } }, "Continue") }),
  ] });
}
