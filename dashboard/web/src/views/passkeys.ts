// The passkey pieces the setup and account pages share (docs/phase6b_plan.md §3.3, §3.11).
import { h } from "preact";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { Button } from "./forms.ts";

/** Before a passkey is made on a phone (styles.css shows it on touch screens only). */
export function PhoneNote() {
  return h("p", { className: "phone-note" }, h(Tooltip, {
    short: "A phone makes a synced passkey, which still needs a code. A security key (NFC or USB-C) makes one "
      + "that is bound to the key.",
    children: "Using a phone?",
  }));
}

/** A synced passkey is kept only after its owner has read what it is (D-159). `warning` is the server's
 * sentence; closing the dialog is the same as not using the passkey. */
export function SyncedWarning(props: { readonly warning: string; readonly keep: string; readonly drop: string;
  readonly busy?: boolean | undefined; readonly onKeep: () => void; readonly onDrop: () => void }) {
  return h(Dialog, { title: "This passkey can be copied", onClose: props.onDrop, children: [
    h("p", null, props.warning),
    h("div", { className: "actions" }, [
      h(Button, { text: props.keep, quiet: false, busy: props.busy, onClick: props.onKeep }),
      h(Button, { text: props.drop, busy: props.busy, onClick: props.onDrop }),
    ]),
  ] });
}
