// The small building blocks the views share: an instant in the dashboard's number style (D-230),
// a status dot, a message bubble and the one-line text field.
import { h, type ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull, formatWhen } from "../format.ts";
import { sending } from "../motion.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { statusClass, type StatusLevel } from "../theme.ts";

export interface Clock {
  readonly now: string;
  readonly timeZone: string;
}

/** "today 23", "tomorrow 04³⁰": the minutes are small, and left out on the hour. */
export function WhenText(props: { readonly at: string; readonly clock: Clock }) {
  const when = formatWhen(props.at, props.clock.now, props.clock.timeZone);
  return h("span", { className: "when" }, [
    `${when.day} ${when.hour}`,
    when.minutes === null ? null : h("sup", null, when.minutes),
  ]);
}

const zoneNote = (clock: Clock): string => `Shown in your time zone, ${clock.timeZone}.`;

export function Age(props: { readonly at: string; readonly clock: Clock }) {
  const full = formatFull(props.at, props.clock.timeZone);
  return h(Tooltip, {
    short: full,
    verbose: `${full}, ${formatAge(props.at, props.clock.now)} ago. ${zoneNote(props.clock)}`,
    className: "age",
    children: formatAge(props.at, props.clock.now),
  });
}

/** An instant with its full date on hover. Not inside another tooltip: there WhenText alone. */
export function TimeAt(props: { readonly at: string; readonly clock: Clock }) {
  const full = formatFull(props.at, props.clock.timeZone);
  return h(Tooltip, {
    short: full,
    verbose: `${full}. ${zoneNote(props.clock)}`,
    children: h(WhenText, props),
  });
}

/** What marks an element as a project's (D-457): its class and colour, to spread into its props. What
 * belongs to no project keeps the app's purple. */
export function themed(className: string, project: { readonly id: string; readonly color: string } | null) {
  return project === null
    ? { className }
    : { className: `${className} themed`, style: projectVars(project.color), "data-project": project.id };
}

export const PROJECT_MORE = "Everything of this project carries its colour; green, amber and red always tell a "
  + "state. The colour can be changed under Settings, Project colours.";

/** The project's name, small, in its colour; without a project, that it is about all of them (D-452). */
export function ProjectTag(props: { readonly project: { readonly id: string; readonly name: string;
  readonly color: string } | null }) {
  const { project } = props;
  return h(Tooltip, {
    short: project === null ? "About AFClaude as a whole, not one project."
      : `Project ${project.name}, colour ${colorName(project.color)}.`,
    verbose: project === null ? "Purple is the colour of the app itself and of what concerns every project."
      : `Project ${project.name}, colour ${colorName(project.color)}. ${PROJECT_MORE}`,
    children: h("span", themed("tag tag--project", project), project === null ? "All projects" : project.name),
  });
}

export function Heading(props: { readonly text: string; readonly count?: number; readonly tip: string;
  readonly verbose: string }) {
  return h("h2", null, h(Tooltip, {
    short: props.tip,
    verbose: props.verbose,
    children: [
      props.text,
      props.count === undefined || props.count === 0 ? null : h("span", { className: "count" }, String(props.count)),
    ],
  }));
}

export interface FieldProps {
  readonly placeholder: string;
  readonly button: string;
  readonly onSend: (text: string) => void;
  /** Controlled use (the answer box, fed by the option buttons); else the field keeps its own. */
  readonly value?: string;
  readonly onValue?: (value: string) => void;
  /** What a screen reader calls the field, where the placeholder alone does not say. */
  readonly label?: string;
  /** Shown beside the send button. */
  readonly hint?: ComponentChildren;
  /** Explains the send button. */
  readonly buttonTip?: { readonly short: string; readonly verbose: string };
  /** Explains the box itself, on hover, on keyboard focus, or with longer explanations on a first tap. */
  readonly tip?: { readonly short: string; readonly verbose: string };
}

/** A text field that grows with its text, with its send button. Enter sends on a keyboard. */
export function Field(props: FieldProps) {
  const [own, setOwn] = useState("");
  const value = props.value ?? own;
  const set = (next: string): void => {
    setOwn(next);
    props.onValue?.(next);
  };
  const form = useRef<HTMLFormElement | null>(null);
  const send = (): void => {
    const text = value.trim();
    if (text === "") return;
    sending(form.current);
    props.onSend(text);
    set("");
  };
  const box = h("textarea", {
    rows: 1,
    value,
    placeholder: props.placeholder,
    "aria-label": props.label ?? props.placeholder,
    onInput: (event: Event) => {
      if (event.target instanceof HTMLTextAreaElement) set(event.target.value);
    },
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        send();
      }
    },
  });
  const button = h("button", { type: "submit", className: "button button--send", disabled: value.trim() === "" },
    props.button);
  const buttonTip = props.buttonTip ?? {
    short: `${props.button} with what is in the box.`,
    verbose: "Enter does the same on a keyboard; Shift and Enter make a new line. Greyed out while the box is empty.",
  };
  return h("form", {
    ref: form,
    className: "field",
    onSubmit: (event: Event) => {
      event.preventDefault();
      send();
    },
  }, [
    props.tip === undefined ? box
      : h(Tooltip, { ...props.tip, control: true, className: "field-box", children: box }),
    props.hint ?? null,
    h(Tooltip, { ...buttonTip, control: true, children: button }),
  ]);
}
