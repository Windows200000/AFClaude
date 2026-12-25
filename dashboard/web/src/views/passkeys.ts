// The passkey pieces the setup and account pages share (docs/phase6b_plan.md §3.3, §3.11).
import { h } from "preact";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "./explain.ts";
import { Button } from "./forms.ts";

/** Before a passkey is made: which kind each place gives (D-159). Shown everywhere, not only on phones: at a
 * computer the browser offers to save it on the phone too. */
export function KindNote() {
  return h("p", { className: "kind-note" }, h(Tooltip, {
    short: "A passkey on a phone or in a password manager can be copied, so you still need a code with it. One on a "
      + "security key (a small key you plug in or hold to the phone) can't, and is usually enough on its own.",
    verbose: "Your browser asks where to keep the passkey. A phone or password manager copies it to your other "
      + "devices, so it is only one of two steps. A security key keeps it to itself.",
    children: "On a phone or a security key?",
  }));
}

/** A synced passkey is kept only after its owner has read what it is (D-159). `warning` is the server's
 * sentence; closing the dialog is the same as not using the passkey. */
export function SyncedWarning(props: { readonly warning: string; readonly keep: string; readonly drop: string;
  readonly busy?: boolean | undefined; readonly onKeep: () => void; readonly onDrop: () => void }) {
  return h(Dialog, { title: "This passkey can be copied", onClose: props.onDrop, children: [
    note("p", tip("Why this needs your yes.", "Read it before you choose below."), {}, props.warning),
    h("div", { className: "actions" }, [
      h(Button, { text: props.keep, tip: tip("Use this passkey as it is.", "You have read what it means."), quiet: false, busy: props.busy, onClick: props.onKeep }),
      h(Button, { text: props.drop, tip: tip("Do not use this passkey.", "Nothing is kept."), busy: props.busy, onClick: props.onDrop }),
    ]),
  ] });
}
