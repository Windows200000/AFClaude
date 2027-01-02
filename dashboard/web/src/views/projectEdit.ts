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
  /** A promise: the box stays open until the server has it, with why not below (D-235). */
  /** What the value shown is, for a server that refuses a change of something changed meanwhile. */
  readonly version?: string | undefined;
  /** `version`: the one of when the box opened, as that is what the writer saw. */
  readonly onSave: (value: string, version?: string) => void | Promise<string | null>;
}

export function Editable(props: EditableProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const form = useRef<HTMLFormElement | null>(null);
  const [failed, setFailed] = useState("");
  const sending = useRef(false);
  const seen = useRef({ value: props.value, version: props.version });
  const editing = draft !== null;
  useLayoutEffect(() => {
    if (editing) form.current?.querySelector<HTMLElement>("input, textarea")?.focus();
  }, [editing]);
  const close = (): void => {
    setDraft(null);
    setFailed("");
  };
  const save = (): void => {
    if (sending.current) return;
    const next = (draft ?? "").trim();
    const result = next !== seen.current.value && (next !== "" || props.required !== true)
      ? props.onSave(next, seen.current.version) : undefined;
    if (result === undefined) {
      close();
      return;
    }
    sending.current = true;
    setFailed("");
    void result.then((line) => {
      sending.current = false;
      if (line === null) close();
      else setFailed(line);
    });
  };
  const attributes = {
    value: draft ?? "",
    "aria-label": `The project's ${props.what}`,
    onInput: (event: Event) => setDraft((event.target as HTMLInputElement | HTMLTextAreaElement).value),
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
      else if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        save();
      }
    },
  };
  // one form for both, so that the button that opened the box stays, filled, while it is open
  const opener = h(Tooltip, {
    text: editing ? "Gives the change up."
      : props.what === "name" ? "The new name shows everywhere, and Claude is told it." : "Claude is told the change once.",
    control: true,
    children: h("button", { type: "button", className: "link-button", "aria-expanded": editing ? "true" : "false",
      "aria-label": `${props.button} the ${props.what}`,
      onClick: () => {
        if (editing) {
          close();
          return;
        }
        seen.current = { value: props.value, version: props.version };
        setDraft(props.value);
      } }, props.button),
  });
  return h("form", {
    ref: form,
    className: `pj-edit ${editing ? "pj-edit--open " : ""}${props.className}`,
    onSubmit: (event: Event) => {
      event.preventDefault();
      save();
    },
  }, [
    !editing ? note(props.as, props.tip, {}, props.value === "" ? props.placeholder ?? "" : props.value)
      : h(Tooltip, { text: `The new ${props.what}. Enter saves it, Escape keeps the old one.`, control: true,
        className: "pj-edit-box",
        children: props.multiline === true ? h("textarea", { rows: 2, ...attributes })
          : h("input", { type: "text", maxLength: 60, ...attributes }) }),
    opener,
    !editing ? null : h(Tooltip, { text: "Keeps the change.", control: true,
      children: h("button", { type: "submit", className: "link-button" }, "Save") }),
    failed === "" ? null : h("p", { key: "failed", className: "unbuilt", role: "status" }, failed),
  ]);
}
