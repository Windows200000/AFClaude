// The "confirm it's you" dialog (docs/phase6b_plan.md §3.8) and the page the sign-in provider comes back
// to. Functions of their props; auth/stepup.ts holds the state. One dialog, nothing boxed inside it (D-442).
import { Fragment, h } from "preact";
import type { FactorPair, FactorValues, StepUpView } from "../auth/stepup.ts";
import { UNSUPPORTED } from "../auth/webauthn.ts";
import { Dialog } from "../components/dialog.ts";
import { providerRefusal } from "../session.ts";
import { Button, CodeInput, ErrorText, failureText, Form, Input, MAX_PASSWORD_INPUT, RecoveryInput,
  Submit } from "./forms.ts";

export interface StepUpActions {
  readonly passkey: () => void;
  readonly choosePair: (pair: number) => void;
  /** `read` gives what is in the form at the time it is called. */
  readonly factors: (read: () => FactorValues) => void;
  /** Must run while the tap is handled: it opens a window. */
  readonly provider: () => void;
  readonly fullPage: () => void;
  readonly cancel: () => void;
}

function pairName(pair: FactorPair): string {
  if (pair.kind === null) return "password and passkey";
  const code = pair.kind === "totp" ? "app code" : "recovery code";
  return pair.password ? `password and ${code}` : `${code} and passkey`;
}

function Factors(props: { readonly view: StepUpView; readonly name: string; readonly actions: StepUpActions }) {
  const { view, actions } = props;
  const pair = view.pairs[view.pair];
  if (pair === undefined) return null;
  return h(Fragment, null, [
    h(Form, {
      answer: view.error,
      busy: view.busy,
      label: "Two ways together",
      onSend: (value) => actions.factors(() => ({ password: value("current"), code: value("code") })),
      children: [
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: props.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        pair.password ? h(Input, { key: "password", label: "Password", name: "current", type: "password",
          autocomplete: "current-password", maxlength: MAX_PASSWORD_INPUT }) : null,
        pair.kind === "totp" ? h(CodeInput, { key: "app" }) : null,
        pair.kind === "recovery_code" ? h(RecoveryInput, { key: "recovery" }) : null,
        h(Submit, { key: "send", text: pair.passkey ? "Confirm with passkey" : "Confirm", busy: view.busy }),
      ],
    }),
    view.pairs.length < 2 ? null : h("p", { className: "auth-links" }, view.pairs.map((other, at) =>
      at === view.pair ? null : h("button", { key: at, type: "button", className: "link-button",
        onClick: () => actions.choosePair(at) }, `Use ${pairName(other)}`))),
  ]);
}

function Provider(props: { readonly view: StepUpView; readonly actions: StepUpActions }) {
  const { view, actions } = props;
  const provider = view.provider;
  if (provider === null) return null;
  const { state, label } = provider;
  const open = state === "idle" ? `Confirm with ${label}` : state === "waiting" ? "Open the window again"
    : "Try again";
  return h("div", { className: "stepup-way" }, [
    state === "waiting" ? h("p", { role: "status" }, "Finish signing in in the other window.") : null,
    state === "silent" ? h("p", { className: "form-error", role: "alert" },
      "Nothing came back from the sign-in window. If you closed it, try again.") : null,
    state === "blocked" ? h("p", { className: "form-error", role: "alert" },
      "Your browser blocked the sign-in window.") : null,
    h(Button, { text: open, quiet: state === "waiting", busy: view.busy, onClick: actions.provider }),
    state === "blocked" ? h(Fragment, null, [
      h(Button, { text: "Sign in on this page instead", busy: view.busy, onClick: actions.fullPage }),
      h("p", { className: "entry-hint" }, "You leave this page. Make the change again afterwards."),
    ]) : null,
  ]);
}

export function StepUpDialog(props: { readonly view: StepUpView; readonly name: string;
  readonly actions: StepUpActions }) {
  const { view, actions, name } = props;
  const none = !view.passkey && view.pairs.length === 0 && view.provider === null;
  const error = view.error;
  return h(Dialog, { title: "Confirm it's you", onClose: actions.cancel, children: [
    h("p", null, "This change needs a fresh check that it's you."),
    none && !view.unsupported ? h("p", { role: "alert", className: "form-error" },
      "There's no way to confirm it's you right now. Ask an owner. If that's you, reset your sign-in on the server.")
      : null,
    view.unsupported ? h("p", { className: "empty" }, UNSUPPORTED) : null,
    h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't match. Try again.") }),
    view.asking ? h("p", { role: "status" }, "Waiting for your passkey…") : null,
    view.passkey ? h("div", { className: "stepup-way" }, h(Button, { text: "Use a passkey", quiet: false,
      busy: view.busy, onClick: actions.passkey })) : null,
    h(Factors, { view, name, actions }),
    h(Provider, { view, actions }),
    h("p", { className: "auth-links" }, h("button", { type: "button", className: "link-button",
      onClick: actions.cancel }, "Cancel")),
  ] });
}

/** `/auth/done`. `heard`: null while it isn't known whether a dialog is waiting. */
export function StepUpDone(props: { readonly error: string; readonly heard: boolean | null }) {
  const { error, heard } = props;
  const why = error === "" ? null : failureText(providerRefusal(error), "");
  const next = heard === null ? "" : heard ? (why === null ? "You can close this window."
    : "Close this window and try again.")
    : why === null ? "Go back and tap the action again." : "Go back and try the action again.";
  return h("div", { className: "auth" }, [
    h("h1", null, why === null ? "Confirmed" : "Not confirmed"),
    why === null ? null : h("p", { className: "form-error", role: "alert" }, why),
    h("p", { role: "status" }, heard === null ? "One moment…" : next),
    heard === false ? h("p", null, h("a", { href: "/" }, "Back to AFClaude")) : null,
  ]);
}
