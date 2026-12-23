// The small building blocks the views share: an instant in the dashboard's number style (D-230),
// a status dot, a message bubble and the one-line text field.
import { h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull, formatWhen } from "../format.ts";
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

export function Age(props: { readonly at: string; readonly clock: Clock }) {
  return h(Tooltip, {
    short: formatFull(props.at, props.clock.timeZone),
    className: "age",
    children: formatAge(props.at, props.clock.now),
  });
}

export function Dot(props: { readonly level: StatusLevel; readonly tip: string; readonly verbose?: string }) {
  return h(Tooltip, {
    short: props.tip,
    ...(props.verbose === undefined ? {} : { verbose: props.verbose }),
    className: "dot-wrap",
    children: h("span", { className: `dot ${statusClass(props.level)}`, role: "img", "aria-label": props.tip }),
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
  const send = (): void => {
    const text = value.trim();
    if (text === "") return;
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
  return h("form", {
    className: "field",
    onSubmit: (event: Event) => {
      event.preventDefault();
      send();
    },
  }, [
    props.tip === undefined ? box
      : h(Tooltip, { ...props.tip, control: true, className: "field-box", children: box }),
    props.hint ?? null,
    h("button", { type: "submit", className: "button button--send", disabled: value.trim() === "" }, props.button),
  ]);
}
