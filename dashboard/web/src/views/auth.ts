// The screens before the app (docs/phase6a_plan.md §3.4, §3.5): sign-in, second step, the setup
// link's page, the recovery codes, "no access yet" and the time-zone popup. Functions of their
// props; what they call is connected to the server in step S8.
import { h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Dialog } from "../components/dialog.ts";
import { Check, CodeInput, ErrorText, failureText, Form, Input, NewPassword, Submit, type Failure }
  from "./forms.ts";

/** One centred card under the name. */
function AuthCard(props: { readonly title: string; readonly step?: string; readonly children: ComponentChildren }) {
  return h("div", { className: "auth card" }, [
    h("p", { className: "auth-brand" }, [h("span", { className: "brand-mark", "aria-hidden": "true" }), "AFClaude"]),
    props.step === undefined ? null : h("p", { className: "auth-step" }, props.step),
    h("h1", null, props.title),
    props.children,
  ]);
}

export interface SignInProps {
  readonly error?: Failure | null;
  readonly busy?: boolean;
  readonly onSignIn: (name: string, password: string) => void;
}

export function SignIn(props: SignInProps) {
  const error = props.error ?? null;
  return h(AuthCard, {
    title: "Sign in",
    children: h(Form, {
      onSend: (value) => props.onSignIn(value("username"), value("password")),
      children: [
        h(Input, { label: "Name", name: "username", autocomplete: "username" }),
        h(Input, { label: "Password", name: "password", type: "password", autocomplete: "current-password" }),
        h(ErrorText, { text: error === null ? null : failureText(error, "Name or password is wrong.") }),
        h(Submit, { text: "Sign in", ...(props.busy === undefined ? {} : { busy: props.busy }) }),
      ],
    }),
  });
}

export interface SecondStepProps {
  /** How long "remember this device" lasts; 0 = the choice is off (auth_remember_device_days). */
  readonly rememberDays: number;
  readonly error?: Failure | null;
  readonly busy?: boolean;
  readonly recovery?: boolean;
  readonly onCode: (kind: "app" | "recovery", code: string, remember: boolean) => void;
  readonly onStartOver: () => void;
}

export function SecondStep(props: SecondStepProps) {
  const [recovery, setRecovery] = useState(props.recovery === true);
  const error = props.error ?? null;
  return h(AuthCard, {
    title: "Enter your code",
    children: [
      h(Form, {
        // a new form for the other kind of code, so nothing typed carries over
        key: recovery ? "recovery" : "app",
        onSend: (value) => props.onCode(recovery ? "recovery" : "app", value("code"), value("remember") === "on"),
        children: [
          recovery
            ? h(Input, { label: "Recovery code", name: "code", autocomplete: "off" })
            : h(CodeInput, {}),
          props.rememberDays > 0
            ? h(Check, { name: "remember", label: `Skip this here for ${props.rememberDays} days` })
            : null,
          h(ErrorText, { text: error === null ? null : failureText(error, "That code is wrong.") }),
          h(Submit, { text: "Continue", ...(props.busy === undefined ? {} : { busy: props.busy }) }),
        ],
      }),
      h("p", { className: "auth-links" }, [
        h("button", { type: "button", className: "link-button", onClick: () => setRecovery(!recovery) },
          recovery ? "Use the authenticator app" : "Use a recovery code"),
        h("button", { type: "button", className: "link-button", onClick: props.onStartOver }, "Start over"),
      ]),
    ],
  });
}

/** What the server hands out to add an authenticator app. */
export interface AppSecret {
  /** The QR code as a data: image (CSP img-src), or null in the preview. */
  readonly qr: string | null;
  readonly secret: string;
}

/** The QR code, the key to type instead, and the first code that proves it worked. */
export function AppStep(props: { readonly app: AppSecret; readonly button: string; readonly error?: Failure | null;
  readonly onCode: (code: string) => void }) {
  const error = props.error ?? null;
  return h("div", { className: "app-step" }, [
    h("p", null, "Scan this with your authenticator app, or type the key."),
    props.app.qr === null
      ? h("div", { className: "qr", role: "img", "aria-label": "QR code" }, "QR code")
      : h("img", { className: "qr", src: props.app.qr, alt: "QR code" }),
    h("p", { className: "secret" }, h("code", null, props.app.secret.replace(/(.{4})(?=.)/g, "$1 "))),
    h(Form, {
      onSend: (value) => props.onCode(value("code")),
      children: [
        h(CodeInput, {}),
        h(ErrorText, { text: error === null ? null : failureText(error, "That code is wrong.") }),
        h(Submit, { text: props.button }),
      ],
    }),
  ]);
}

/** The codes, shown once. One tap selects them all; going on needs the "saved" tick. */
export function RecoveryCodes(props: { readonly codes: readonly string[]; readonly onDone: () => void }) {
  const [saved, setSaved] = useState(false);
  return h("div", { className: "codes" }, [
    h("p", null, "Each works once if you lose your app. They are shown only now."),
    h("ul", { className: "code-list", "aria-label": "Recovery codes" },
      props.codes.map((code) => h("li", { key: code }, h("code", null, code)))),
    h(Check, { name: "saved", label: "I saved them", onChange: setSaved }),
    h("button", { type: "button", className: "button", disabled: !saved, onClick: props.onDone }, "Done"),
  ]);
}

/** Where the setup link's page is. `reset` is a link that gives an existing user a new sign-in. */
export type SetupState =
  | { readonly step: "checking" }
  | { readonly step: "dead" }
  | { readonly step: "account"; readonly name?: string; readonly reset: boolean; readonly error?: SetupError }
  | { readonly step: "app"; readonly app: AppSecret; readonly error?: Failure }
  | { readonly step: "codes"; readonly codes: readonly string[] };

/** A refusal of the name or password carries the server's own sentence. */
export type SetupError = Failure | { readonly kind: "refused"; readonly message: string };

export interface SetupProps {
  readonly state: SetupState;
  readonly onAccount: (name: string, password: string) => void;
  readonly onCode: (code: string) => void;
  readonly onDone: () => void;
}

export function Setup(props: SetupProps) {
  const state = props.state;
  switch (state.step) {
    case "checking":
      return h(AuthCard, { title: "Set up AFClaude",
        children: h("p", { className: "empty", role: "status" }, "Checking the link…") });
    case "dead":
      return h(AuthCard, { title: "This link no longer works",
        children: h("p", null, "It was used already or is older than 24 hours. Make a new one on the server.") });
    case "account": {
      const error = state.error ?? null;
      return h(AuthCard, {
        title: state.reset ? "New sign-in" : "Set up AFClaude",
        step: "Step 1 of 3",
        children: h(Form, {
          onSend: (value) => props.onAccount(value("username"), value("password")),
          children: [
            h(Input, { label: "Name", name: "username", autocomplete: "username",
              ...(state.name === undefined ? {} : { value: state.name, readOnly: true }) }),
            h(NewPassword, { label: state.reset ? "New password" : "Password" }),
            h(ErrorText, { text: error === null ? null
              : error.kind === "refused" ? error.message : failureText(error, "Name or password was refused.") }),
            h(Submit, { text: "Next" }),
          ],
        }),
      });
    }
    case "app":
      return h(AuthCard, { title: "Add your app", step: "Step 2 of 3",
        children: h(AppStep, { app: state.app, button: "Next", onCode: props.onCode,
          ...(state.error === undefined ? {} : { error: state.error }) }) });
    case "codes":
      return h(AuthCard, { title: "Save your recovery codes", step: "Step 3 of 3",
        children: h(RecoveryCodes, { codes: state.codes, onDone: props.onDone }) });
  }
}

/** A signed-in person whom nobody has given a role yet (design §2). */
export function NoAccess(props: { readonly name: string; readonly onSignOut: () => void }) {
  return h(AuthCard, { title: "No access yet", children: [
    h("p", null, `You're signed in as ${props.name}. An owner has to give you access.`),
    h("button", { type: "button", className: "button button--quiet", onClick: props.onSignOut }, "Sign out"),
  ] });
}

/** Every zone the browser knows, with the ones in use even if it doesn't list them. */
export function zones(...used: readonly string[]): readonly string[] {
  return [...new Set([...Intl.supportedValuesOf("timeZone"), ...used])].sort();
}

export function ZoneSelect(props: { readonly value: string; readonly label: string;
  readonly extra?: readonly string[]; readonly onChange: (zone: string) => void }) {
  return h("label", { className: "entry" }, [
    props.label,
    h("select", {
      name: "zone",
      onChange: (event: Event) => {
        if (event.target instanceof HTMLSelectElement) props.onChange(event.target.value);
      },
    }, zones(props.value, ...(props.extra ?? [])).map((zone) =>
      h("option", { key: zone, value: zone, selected: zone === props.value }, zone))),
  ]);
}

export interface TimeZonePopupProps {
  /** The browser's zone, offered first (D-148). */
  readonly browser: string;
  readonly current: string;
  /** An owner's choice also moves the run hours. */
  readonly owner: boolean;
  readonly onSave: (zone: string) => void;
  readonly onKeep: () => void;
}

export function TimeZonePopup(props: TimeZonePopupProps) {
  const [zone, setZone] = useState(props.browser);
  return h(Dialog, { title: "Your time zone", onClose: props.onKeep, children: [
    h(ZoneSelect, { label: "Show times in", value: zone, extra: [props.current], onChange: setZone }),
    props.owner ? h("p", { className: "entry-hint" }, "The run hours use it too.") : null,
    h("div", { className: "actions" }, [
      h("button", { type: "button", className: "button", onClick: () => props.onSave(zone) }, "Save"),
      zone === props.current ? null : h("button", { type: "button", className: "button button--quiet",
        onClick: props.onKeep }, `Keep ${props.current}`),
    ]),
  ] });
}
