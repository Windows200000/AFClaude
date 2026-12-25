// The passkey pieces the setup and account pages share (docs/phase6b_plan.md §3.3, §3.11).
import { kw, say } from "../glossary.ts";
import { h } from "preact";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "./explain.ts";
import { Button } from "./forms.ts";

/** Before a passkey is made: which kind each place gives (D-159). Shown everywhere, not only on phones: at a
 * computer the browser offers to save it on the phone too. */
export function KindNote() {
  return h("p", { className: "kind-note" }, h(Tooltip, {
    text: say`So you know what each place gives: a ${kw("passkey", "passkey")} on a phone or password manager can be copied, so a code is still needed. One on a security key, plugged in or held to the phone, can't.`,
    children: "On a phone or a security key?",
  }));
}

/** A synced passkey is kept only after its owner has read what it is (D-159). `warning` is the server's
 * sentence; closing the dialog is the same as not using the passkey. */
export function SyncedWarning(props: { readonly warning: string; readonly keep: string; readonly drop: string;
  readonly busy?: boolean | undefined; readonly onKeep: () => void; readonly onDrop: () => void }) {
  return h(Dialog, { title: "This passkey can be copied", onClose: props.onDrop, children: [
    note("p", "Read this before you choose below: it says how safe this key is.", {}, props.warning),
    h("div", { className: "actions" }, [
      h(Button, { text: props.keep, tip: say`Keeps this ${kw("passkey", "passkey")}, knowing what it means.`, quiet: false, busy: props.busy, onClick: props.onKeep }),
      h(Button, { text: props.drop, tip: say`Does not use this ${kw("passkey", "passkey")}; nothing is kept.`, busy: props.busy, onClick: props.onDrop }),
    ]),
  ] });
}
