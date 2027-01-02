// A new project: its name, what it is for, and whether it is worked through or repeats in the background.
// Its colour is asked for next, in the colour popup.
import { h } from "preact";
import { useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { note } from "./explain.ts";
import { StepsEditor, WhenItRuns } from "./flowEditor.ts";
import { hasChoice, PlaceChoice, type Place, type Places } from "./places.ts";
import type { LinkProps } from "./projects.ts";
import type { NewProject, Pressed, Schedule } from "./projectTypes.ts";

const KINDS = [
  { background: false, label: "Normal", says: "Has a goal and is worked on until done",
    tip: "For something to build or finish: AFClaude plans it in steps and works through them." },
  { background: true, label: "Repeating", says: "Repeats the same steps, now and then",
    tip: "For checks and chores. You choose its steps and whether it starts by itself." },
] as const;

export function NewProjectForm(props: { readonly link: LinkProps; readonly onCreate: (made: NewProject) => void | Pressed;
  /** Given where the reader may choose where its chats run. */
  readonly places?: Places | undefined }) {
  const [name, setName] = useState("");
  const [about, setAbout] = useState("");
  const [background, setBackground] = useState(false);
  const [steps, setSteps] = useState<readonly string[]>([]);
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const ready = name.trim() !== "";
  const places = props.places !== undefined && hasChoice(props.places) ? props.places : undefined;
  const [place, setPlace] = useState<Place | null>(null);
  const [failed, setFailed] = useState("");
  const sending = useRef(false);
  return h("form", {
    className: "pj-new-form",
    onSubmit: (event: Event) => {
      event.preventDefault();
      if (!ready || sending.current) return;
      setFailed("");
      const result = props.onCreate({ name: name.trim(), about: about.trim(), background,
        ...(background ? { steps, schedule } : {}),
        ...(places === undefined ? {} : { place: place ?? places.usual }) });
      if (result === undefined) return;
      sending.current = true;
      void result.then((line) => {
        sending.current = false;
        setFailed(line ?? "");
      });
    },
  }, [
    h(Tooltip, { text: "Back to all projects, without creating one.", control: true, className: "pj-back",
      children: h("a", { className: "link-button", ...props.link }, "‹ All projects") }),
    note("h1", "A project is one thing you want done. Its colour is asked for next.", {}, "New project"),
    h("label", { className: "pj-label" }, [
      note("span", "What you will know it by, everywhere.", {}, "Name"),
      h(Tooltip, { text: "A short name. It can be changed later.", control: true, className: "pj-input",
        children: h("input", { type: "text", maxLength: 60, value: name, autocomplete: "off",
          onInput: (event: Event) => setName((event.target as HTMLInputElement).value) }) }),
    ]),
    h("label", { className: "pj-label" }, [
      note("span", "The goal AFClaude works towards.", {}, "What is it for?"),
      h(Tooltip, { text: "A few sentences. Details can follow later in its message box.", control: true,
        className: "pj-input", children: h("textarea", { rows: 3, value: about,
          onInput: (event: Event) => setAbout((event.target as HTMLTextAreaElement).value) }) }),
    ]),
    h("div", { className: "pj-kinds", role: "group", "data-one": true, "aria-label": "Kind of project" }, KINDS.map((kind) =>
      h(Tooltip, { key: kind.label, text: kind.tip, control: true, className: "pj-kind-wrap",
        children: h("button", { type: "button", className: "pj-kind flow",
          "aria-pressed": background === kind.background ? "true" : "false",
          onClick: () => setBackground(kind.background) }, [
          h("strong", null, kind.label), h("span", null, kind.says),
        ]) }))),
    places === undefined ? null : h("div", { key: "where", className: "pj-where" }, [
      note("h2", "So you decide how far its chats can reach: the server itself, or a space only this project has.", {}, "Where its chats run"),
      h(PlaceChoice, { value: place ?? places.usual, onChoose: setPlace }),
    ]),
    !background ? null : h("div", { key: "flow", className: "pj-flow" }, [
      note("h2", "When it starts, and what it does each time.", {}, "When it runs"),
      h(WhenItRuns, { value: schedule, onChange: setSchedule }),
      note("h2", "What it does each time, in this order. Without any, they are planned after your first message.",
        {}, "Steps"),
      h(StepsEditor, { steps, onChange: setSteps }),
    ]),
    h(Tooltip, { key: "create", text: ready ? "Creates the project and asks for its colour." : "Give it a name first.",
      control: true, children: h("button", { type: "submit", className: "button",
        "aria-disabled": ready ? undefined : "true" }, "Create project") }),
    failed === "" ? null : h("p", { key: "failed", className: "unbuilt", role: "status" }, failed),
  ]);
}
