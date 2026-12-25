// A modal dialog on the native <dialog> element: the browser keeps the focus inside it and gives
// it back afterwards, and Escape closes it.
import { h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef } from "preact/hooks";
import { around, tip } from "../views/explain.ts";

export interface DialogProps {
  readonly title: string;
  readonly children: ComponentChildren;
  /** Room for more than a question's few lines. */
  readonly wide?: boolean;
  /** Escape was pressed. */
  readonly onClose: () => void;
}

export function Dialog(props: DialogProps) {
  const ref = useRef<HTMLDialogElement | null>(null);
  const id = useId();
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (dialog !== null && !dialog.open) dialog.showModal();
    // only close() hands the focus back; taking the element away doesn't
    return () => dialog?.close();
  }, []);
  return h("dialog", {
    ref,
    className: props.wide === true ? "dialog dialog--wide" : "dialog",
    "aria-labelledby": id,
    onCancel: (event: Event) => {
      event.preventDefault();
      props.onClose();
    },
  }, [around(tip("A question that has to be answered before you go on.", "Escape closes it without a change."),
    h("h2", { id }, props.title)), props.children]);
}
