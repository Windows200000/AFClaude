// A modal dialog on the native <dialog> element: the browser keeps the focus inside it and gives
// it back afterwards, and Escape closes it.
import { h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef } from "preact/hooks";
import { around } from "../views/explain.ts";
import { Icon } from "./icons.ts";

export interface DialogProps {
  readonly title: string;
  readonly children: ComponentChildren;
  /** Room for more than a question's few lines. */
  readonly wide?: boolean;
  /** A serious warning: red all over its head, before something that is hard to take back (D-613). */
  readonly danger?: boolean;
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
    className: `dialog${props.wide === true ? " dialog--wide" : ""}${props.danger === true ? " dialog--danger" : ""}`,
    "aria-labelledby": id,
    "data-part": "",
    onCancel: (event: Event) => {
      event.preventDefault();
      props.onClose();
    },
  }, [around("Escape closes it without a change.",
    h("h2", { id }, props.danger === true ? [h(Icon, { name: "warn" }), h("span", null, props.title)] : props.title)),
    props.children]);
}
