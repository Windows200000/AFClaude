// A name or a description changed where it stands: its button swaps the words for a box of the same size,
// Enter or Save keeps the change, Escape gives it up.
import { h } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { note } from "./explain.ts";

export interface EditableProps {
  readonly as: "h1" | "p";
  readonly className: string;
  readonly value: string;
  /** "name", "description": what the box is called. */
  readonly what: string;
  readonly tip: string;
  /** The word on the button that opens the box. */
  readonly button: string;
  readonly multiline?: boolean;
  /** An empty box keeps the old words. */
  readonly required?: boolean;
  readonly placeholder?: string;
  readonly onSave: (value: string) => void;
}

export function Editable(props: EditableProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const form = useRef<HTMLFormElement | null>(null);
  const editing = draft !== null;
  useLayoutEffect(() => {
    if (editing) form.current?.querySelector<HTMLElement>("input, textarea")?.focus();
  }, [editing]);
  const save = (): void => {
    const next = (draft ?? "").trim();
    if (next !== props.value && (next !== "" || props.required !== true)) props.onSave(next);
    setDraft(null);
  };
  if (draft === null) {
    return h("div", { className: `pj-edit ${props.className}` }, [
      note(props.as, props.tip, {}, props.value === "" ? props.placeholder ?? "" : props.value),
      h(Tooltip, {
        text: props.what === "name" ? "The new name shows everywhere, and Claude is told it."
          : "Claude is told the change once.",
        control: true,
        children: h("button", { type: "button", className: "link-button",
          "aria-label": `${props.button} the ${props.what}`, onClick: () => setDraft(props.value) }, props.button),
      }),
    ]);
  }
  const attributes = {
    value: draft,
    "aria-label": `The project's ${props.what}`,
    onInput: (event: Event) => setDraft((event.target as HTMLInputElement | HTMLTextAreaElement).value),
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key === "Escape") setDraft(null);
      else if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        save();
      }
    },
  };
  return h("form", {
    ref: form,
    className: `pj-edit pj-edit--open ${props.className}`,
    onSubmit: (event: Event) => {
      event.preventDefault();
      save();
    },
  }, [
    h(Tooltip, { text: `The new ${props.what}. Enter saves it, Escape keeps the old one.`, control: true,
      className: "pj-edit-box",
      children: props.multiline === true ? h("textarea", { rows: 2, ...attributes })
        : h("input", { type: "text", maxLength: 60, ...attributes }) }),
    h(Tooltip, { text: "Keeps the change.", control: true,
      children: h("button", { type: "submit", className: "link-button" }, "Save") }),
    h(Tooltip, { text: "Gives the change up.", control: true,
      children: h("button", { type: "button", className: "link-button", onClick: () => setDraft(null) }, "Cancel") }),
  ]);
}
