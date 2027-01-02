// The small building blocks the views share: an instant in the dashboard's number style (D-230),
// a status dot, a message bubble and the one-line text field.
import type { Text } from "../glossary.ts";
import { h, type ComponentChildren } from "preact";
import { useContext, useRef, useState } from "preact/hooks";
import { DraftContext, useReturned } from "../components/drafts.ts";
import { Chosen, fileDrop, useAttach, type Source } from "../components/attach.ts";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark } from "../components/marked.ts";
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
    text: `${full}, ${formatAge(props.at, props.clock.now)} ago. ${zoneNote(props.clock)}`,
    className: "age",
    children: formatAge(props.at, props.clock.now),
  });
}

/** An instant with its full date on hover. Not inside another tooltip: there WhenText alone. */
export function TimeAt(props: { readonly at: string; readonly clock: Clock }) {
  const full = formatFull(props.at, props.clock.timeZone);
  return h(Tooltip, {
    text: `${full}. ${zoneNote(props.clock)}`,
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

export const PROJECT_MORE = "All that is its own carries that colour. Change it under Settings, Personalisation.";

/** The project's name, small, in its colour; without a project, that it is about all of them (D-452). */
export function ProjectTag(props: { readonly project: { readonly id: string; readonly name: string;
  readonly color: string; readonly highlighted?: boolean } | null }) {
  const { project } = props;
  if (project !== null) {
    return h("span", themed(`tag tag--project${litClass(project)}`, project), [project.name, litMark(project)]);
  }
  return h(Tooltip, {
    text: "About AFClaude as a whole, not one project.",
    children: h("span", themed("tag tag--project", project), "All projects"),
  });
}

export function Heading(props: { readonly text: string; readonly count?: number; readonly tip: Text }) {
  return h("h2", null, h(Tooltip, {
    text: props.tip,
    children: [
      props.text,
      props.count === undefined || props.count === 0 ? null : h("span", { className: "count" }, String(props.count)),
    ],
  }));
}

export interface FieldProps {
  /** The name of its draft (components/drafts.ts); left out: nothing is kept. */
  readonly keep?: string;
  readonly placeholder: string;
  readonly button: string;
  /** The one place a message leaves from, with its chosen files (not uploaded yet). */
  readonly onSend: (text: string, files: readonly File[]) => void;
  /** Controlled files, for a field that can be closed and opened again. */
  readonly files?: readonly File[];
  readonly onFiles?: (files: readonly File[]) => void;
  /** Controlled use (the answer box, fed by the option buttons); else the field keeps its own. */
  readonly value?: string;
  readonly onValue?: (value: string) => void;
  /** What a screen reader calls the field, where the placeholder alone does not say. */
  readonly label?: string;
  /** Shown beside the send button. */
  readonly hint?: ComponentChildren;
  /** Explains the send button. */
  readonly buttonTip?: Text;
  /** What came of each try to add files (the File test). */
  readonly onOutcome?: (of: Source, outcome: string) => void;
  /** Explains the box itself, on hover, on keyboard focus, or with longer explanations on a first tap. */
  readonly tip?: Text;
}

/** A text field that grows with its text, with its send button. Enter sends on a keyboard. */
export function Field(props: FieldProps) {
  const drafts = useContext(DraftContext);
  const keep = props.keep ?? "";
  const [own, setOwn] = useState("");
  const value = props.value ?? own;
  const set = (next: string): void => {
    setOwn(next);
    props.onValue?.(next);
    if (keep !== "") drafts?.set(keep, next);
  };
  useReturned(keep, (text) => {
    if (keep !== "") set(text);
  });
  const form = useRef<HTMLFormElement | null>(null);
  const [ownFiles, setOwnFiles] = useState<readonly File[]>([]);
  const files = props.files ?? ownFiles;
  const setFiles = (next: readonly File[]): void => {
    setOwnFiles(next);
    props.onFiles?.(next);
  };
  const addFiles = (more: readonly File[]): void => setFiles([...files, ...more]);
  const attach = useAttach(addFiles, props.onOutcome);
  const empty = value.trim() === "" && files.length === 0;
  const send = (): void => {
    if (empty) return;
    const text = value.trim();
    if (text !== "") sending(form.current);
    // emptied first: a press that doesn't get through gives the text back to an empty box
    set("");
    setFiles([]);
    props.onSend(text, files);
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
        // as a press of the button: the part it takes away leaves the same way and the focus moves on (leave.ts)
        form.current?.querySelector<HTMLButtonElement>(".button--send")?.click();
      }
    },
  });
  const button = h("button", { type: "submit", className: "button button--send", disabled: empty },
    props.button);
  const buttonTip = props.buttonTip
    ?? `${props.button} with what is in the box. Greyed out while the box is empty.`;
  const boxTip = props.tip ?? "Write your message here. Enter sends it; Shift and Enter make a new line.";
  return h("form", {
    ref: form,
    className: "field",
    ...fileDrop(addFiles, attach.nothing),
    onSubmit: (event: Event) => {
      event.preventDefault();
      send();
    },
  }, [
    h(Chosen, { files, onRemove: (file) => setFiles(files.filter((other) => other !== file)) }),
    attach.status,
    // the paperclip stands inside the box, at its right edge (beside the box's explanation, not in it)
    h("div", { className: "field-input" }, [
      h(Tooltip, { text: boxTip, control: true, className: "field-box", children: box }),
      attach.clip,
    ]),
    props.hint ?? null,
    h(Tooltip, { text: buttonTip, control: true, children: button }),
  ]);
}
