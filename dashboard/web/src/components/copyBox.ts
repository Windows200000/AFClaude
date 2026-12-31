// A text to copy (D-676, D-680; 15_ui_guidelines.md "A text to copy"): the text as written and one button that puts
// exactly that on the clipboard. All in spans and `code`, so that it may stand inside a paragraph. No box around it:
// a line at its side in the project's colour (D-442, D-577).
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "./tooltip.ts";

export const COPIED = "Copied";
export const NOT_COPIED = "Copying failed. The text is selected: copy it yourself.";
/** How long "Copied" stands. */
export const SAID_MS = 2000;

/** The way of a page that may not use the clipboard API (no secure page), or was refused it: a hidden field. */
function byField(text: string, host: Element): boolean {
  const page = host.ownerDocument;
  const had = page.activeElement as HTMLElement | null;
  const field = page.createElement("textarea");
  field.value = text;
  field.setAttribute("readonly", "");   // no keyboard comes up on a phone
  field.className = "cp-field";
  host.appendChild(field);
  let done = false;
  try {
    field.focus({ preventScroll: true });
    field.select();
    field.setSelectionRange(0, text.length);
    done = page.execCommand("copy");
  } catch {
    done = false;   // said to the reader by the caller
  }
  field.remove();
  had?.focus?.({ preventScroll: true });
  return done;
}

/** Puts `text` on the clipboard; rejects when neither way works. `host` is where the hidden field may stand. */
export async function copyText(text: string, host: Element): Promise<void> {
  if (globalThis.isSecureContext && globalThis.navigator?.clipboard) {
    try {
      // called in the press itself: nothing is awaited before it
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // the second way, on purpose: its failure is what the reader is told
    }
  }
  if (!byField(text, host)) throw new Error("copy failed");
}

/** So that it can be copied by hand. */
function select(element: Element): void {
  const page = element.ownerDocument;
  const range = page.createRange();
  range.selectNodeContents(element);
  const selection = page.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

export function CopyBox(props: { readonly code: string }) {
  const [said, setSaid] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = (event: Event): void => {
    const button = event.currentTarget as HTMLElement;
    const box = button.closest(".cp")!;
    clearTimeout(timer.current);
    setSaid("");   // so that a second press is told again
    void copyText(props.code, button.closest(".cp-row")!).then(() => {
      setSaid(COPIED);
      timer.current = setTimeout(() => setSaid(""), SAID_MS);
    }, () => {
      select(box.querySelector("code")!);
      setSaid(NOT_COPIED);
    });
  };
  return h("span", { className: "cp" }, [
    h("code", { className: "cp-code" }, props.code),
    h("span", { className: "cp-row" }, [
      h(Tooltip, {
        text: "Puts this text on your clipboard, exactly as it is written here.",
        control: true,
        children: h("button", { type: "button", className: "button cp-button",
          "aria-label": `Copy ${props.code}`, onClick: copy }, "Copy"),
      }),
      h("span", { className: said === NOT_COPIED ? "cp-said cp-said--bad" : "cp-said", role: "status" }, said),
    ]),
  ]);
}
