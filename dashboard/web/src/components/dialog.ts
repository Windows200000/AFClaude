// A modal dialog on the native <dialog> element: the browser keeps the focus inside it and gives
// it back afterwards, and Escape closes it.
import { h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef } from "preact/hooks";
import { popupLeft, pressedBox } from "../leave.ts";
import { motionLevel } from "../motion.ts";
import { paintMs } from "../ooze.ts";
import { around } from "../views/explain.ts";
import { Icon } from "./icons.ts";
import { pour, stopPour } from "./liquid.ts";
import { Tooltip } from "./tooltip.ts";

const GROW_MS = paintMs(600);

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
    if (dialog !== null && !dialog.open) {
      dialog.showModal();
      // it grows out of the button that was pressed, in paint (D-662); Minimal's fade is the style sheet's. After
      // a popup it just fades in where that one leaves (D-671)
      if (popupLeft()) dialog.setAttribute("data-follows", "true");
      const from = pressedBox();
      if (from !== null && motionLevel() === "vivid") {
        stopPour();
        pour({ bubble: dialog, from, ms: GROW_MS });
      }
    }
    // only close() hands the focus back; taking the element away doesn't
    return () => {
      stopPour();
      dialog?.close();
    };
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

export interface WarningChoice {
  readonly label: string;
  readonly tip: string;
  readonly onPress: () => void;
  /** Goes through without the risk (D-455): not red. */
  readonly safe?: boolean;
}

export interface WarningProps {
  readonly title: string;
  readonly children: ComponentChildren;
  /** The quiet button that turns back; it does what Escape does. */
  readonly keep: { readonly label: string; readonly tip: string };
  readonly go: readonly (WarningChoice | null)[];
  readonly onClose: () => void;
}

/** The serious red warning (D-613, D-662), shown when such an action is about to happen: closing it changes
 * nothing. A press on either button closes it first, then acts. */
export function Warning(props: WarningProps) {
  const button = (className: string, label: string, tip: string, onPress: () => void) =>
    h(Tooltip, { key: label, control: true, text: tip,
      children: h("button", { type: "button", className, onClick: onPress }, label) });
  return h(Dialog, { title: props.title, danger: true, onClose: props.onClose, children: [
    props.children,
    h("div", { key: "buttons", className: "danger-buttons" }, [
      button("button button--quiet", props.keep.label, props.keep.tip, props.onClose),
      ...props.go.map((choice) => choice === null ? null
        : button(choice.safe === true ? "button" : "button danger-go", choice.label, choice.tip, () => {
          props.onClose();
          choice.onPress();
        })),
    ]),
  ] });
}
