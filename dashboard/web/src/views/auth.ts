// The screens before the app (docs/phase6a_plan.md §3.4, §3.5): sign-in, second step, the setup
// link's page, the recovery codes, "no access yet" and the time-zone popup. Functions of their
// props; app.ts connects the sign-in to the server (session.ts).
import { h, type ComponentChildren } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { UNSUPPORTED } from "../auth/webauthn.ts";
import { Dialog } from "../components/dialog.ts";
import type { FactorRequest } from "../api/types.gen.ts";
import { Button, Check, CodeInput, ErrorText, failureText, Form, Input, MAX_NAME, MAX_PASSWORD_INPUT, NewPassword,
  RecoveryInput, Submit, type Failure, type Refused, type Reply } from "./forms.ts";
import { KindNote, SyncedWarning } from "./passkeys.ts";

/** One centred column under the name. Each new step takes the keyboard and the screen reader along:
 * to its first field (`toField`), else to its heading, so nothing is scrolled past. */
function AuthCard(props: { readonly title: string; readonly step?: string; readonly toField?: boolean;
  readonly children: ComponentChildren }) {
  const ref = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    const field = props.toField === true ? "input:not([readonly]):not([type=checkbox])" : "h1";
    ref.current?.querySelector<HTMLElement>(field)?.focus();
  }, [props.title, props.step]);
  return h("div", { ref, className: "auth" }, [
    h("p", { className: "auth-brand" }, [h("span", { className: "brand-mark", "aria-hidden": "true" }), "AFClaude"]),
    props.step === undefined ? null : h("p", { className: "auth-step" }, props.step),
    h("h1", { tabIndex: -1 }, props.title),
    props.children,
  ]);
}

/** Waiting for `me`: who is signed in isn't known yet, or the server couldn't say. */
export function Checking(props: { readonly error?: Failure | null; readonly busy?: boolean | undefined;
  readonly onRetry: () => void }) {
  const error = props.error ?? null;
  return h(AuthCard, { title: "Sign in", children: error === null
    ? h("p", { className: "empty", role: "status" }, "Loading…")
    : h("div", { className: "form" }, [
      h(ErrorText, { of: error, text: failureText(error, "Something went wrong. Try again.") }),
      h(Button, { text: "Try again", quiet: false, busy: props.busy, onClick: props.onRetry }),
    ]) });
}

export interface SignInProps {
  readonly error?: Failure | Refused | null;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onSignIn: (name: string, password: string) => void;
  /** Absent: this browser can't use passkeys. */
  readonly onPasskey?: () => void;
  /** The outside sign-in, when the owner set one up. */
  readonly provider?: { readonly label: string; readonly onClick: () => void };
}

export function SignIn(props: SignInProps) {
  const error = props.error ?? null;
  const { onPasskey, provider } = props;
  const waiting = props.busy === true || props.asking === true;
  return h(AuthCard, {
    title: "Sign in",
    toField: true,
    children: [
      h(Form, {
        answer: error,
        busy: props.busy,
        onSend: (value) => props.onSignIn(value("username"), value("password")),
        children: [
          h(Input, { label: "Name", name: "username", autocomplete: "username", maxlength: MAX_NAME }),
          h(Input, { label: "Password", name: "password", type: "password", autocomplete: "current-password",
            maxlength: MAX_PASSWORD_INPUT }),
          h(ErrorText, { of: error, text: error === null ? null : failureText(error, "Name or password is wrong.") }),
          h(Submit, { text: "Sign in", busy: props.busy }),
        ],
      }),
      onPasskey === undefined && provider === undefined ? null : h("div", { className: "auth-other" }, [
        onPasskey === undefined ? null
          : h(Button, { text: "Sign in with a passkey", busy: waiting, onClick: onPasskey }),
        provider === undefined ? null
          : h(Button, { text: `Sign in with ${provider.label}`, busy: props.busy, onClick: provider.onClick }),
      ]),
    ],
  });
}

type SecondFactor = FactorRequest["kind"];

export interface SecondStepProps {
  /** The codes the server says are owed; one of them is enough. */
  readonly second_factors: readonly SecondFactor[];
  /** How long "remember this device" lasts; 0 = the choice is off (auth_remember_device_days). */
  readonly remember_days: number;
  readonly error?: Failure | Refused | null;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onCode: (kind: SecondFactor, code: string, remember_device: boolean) => void;
  /** Present when another passkey may be used instead of a code. */
  readonly onPasskey?: (remember_device: boolean) => void;
  readonly onStartOver: () => void;
}

export function SecondStep(props: SecondStepProps) {
  const [chosen, setChosen] = useState<SecondFactor>(props.second_factors.includes("totp") ? "totp" : "recovery_code");
  const recovery = chosen === "recovery_code";
  // the answer to the other kind of code says nothing about this one
  const [before, setBefore] = useState<Failure | Refused | null>(null);
  const error = props.error === before ? null : props.error ?? null;
  const codes = props.second_factors.length > 0;
  const { onPasskey } = props;
  const [remember, setRemember] = useState(false);
  const rememberLabel = `Skip the code here for ${props.remember_days} days`;
  return h(AuthCard, {
    title: codes ? "Enter your code" : "Use your other passkey",
    toField: codes,
    children: [
      codes ? h(Form, {
        // a new form for the other kind of code, so nothing typed carries over
        key: chosen,
        answer: error,
        busy: props.busy,
        onSend: (value) => props.onCode(chosen, value("code"), value("remember") === "on"),
        children: [
          recovery ? h(RecoveryInput, {}) : h(CodeInput, {}),
          props.remember_days > 0
            ? h(Check, { name: "remember", label: rememberLabel, onChange: setRemember })
            : null,
          h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That code is wrong.") }),
          h(Submit, { text: "Continue", busy: props.busy }),
        ],
      }) : h("div", { className: "form" }, [
        onPasskey === undefined ? h("p", null, UNSUPPORTED) : null,
        onPasskey !== undefined && props.remember_days > 0
          ? h(Check, { name: "remember", label: `Skip this step here for ${props.remember_days} days`,
            onChange: setRemember })
          : null,
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
      ]),
      onPasskey === undefined ? null : h("div", { className: codes ? "auth-other" : "form" }, [
        h(Button, { text: codes ? "Use a passkey instead" : "Use a passkey", quiet: codes,
          busy: props.busy === true || props.asking === true,
          onClick: () => onPasskey(remember) }),
      ]),
      h("p", { className: "auth-links" }, [
        props.second_factors.length < 2 ? null
          : h("button", { type: "button", className: "link-button", onClick: () => {
            setBefore(props.error ?? null);
            setRemember(false);
            setChosen(recovery ? "totp" : "recovery_code");
          } }, recovery ? "Use the authenticator app" : "Use a recovery code"),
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

/** The QR code, the key to type instead, and the first code that proves it worked. `back` is the way
 * out of this step. */
export function AppStep(props: { readonly app: AppSecret; readonly button: string; readonly error?: Failure | null;
  readonly busy?: boolean | undefined; readonly back: { readonly text: string; readonly onClick: () => void };
  readonly onCode: (code: string) => void }) {
  const error = props.error ?? null;
  return h("div", { className: "app-step" }, [
    h("p", null, "Scan this with your authenticator app, or type the key."),
    props.app.qr === null
      ? h("div", { className: "qr", role: "img", "aria-label": "QR code" }, "QR code")
      : h("img", { className: "qr", src: props.app.qr, alt: "QR code" }),
    h("p", { className: "secret" }, h("code", null, props.app.secret.replace(/(.{4})(?=.)/g, "$1 "))),
    h(Form, {
      answer: error,
      busy: props.busy,
      onSend: (value) => props.onCode(value("code")),
      children: [
        h(CodeInput, {}),
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That code is wrong.") }),
        h(Submit, { text: props.button, busy: props.busy }),
      ],
    }),
    h("p", { className: "auth-links" },
      h("button", { type: "button", className: "link-button", onClick: props.back.onClick }, props.back.text)),
  ]);
}

/** The codes, shown once. One tap selects them all; going on needs the "saved" tick. */
export function RecoveryCodes(props: { readonly codes: readonly string[]; readonly onDone: () => void;
  readonly note?: string; readonly busy?: boolean | undefined; readonly error?: Failure | null;
  readonly onCancel?: () => void }) {
  const error = props.error ?? null;
  const [saved, setSaved] = useState(false);
  return h("div", { className: "codes" }, [
    h("p", null, "Each works once if you lose your app. They are shown only now."),
    props.note === undefined ? null : h("p", null, props.note),
    h("ul", { className: "code-list", "aria-label": "Recovery codes" },
      props.codes.map((code) => h("li", { key: code }, h("code", null, code)))),
    h(Check, { name: "saved", label: "I saved them", onChange: setSaved }),
    h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
    h("button", { type: "button", className: "button", disabled: !saved,
      "aria-disabled": props.busy === true ? "true" : undefined,
      onClick: () => {
        if (props.busy !== true) props.onDone();
      } }, "Done"),
    props.onCancel === undefined ? null : h("p", { className: "auth-links" },
      h("button", { type: "button", className: "link-button", onClick: props.onCancel }, "Cancel")),
  ]);
}

/** Where the setup link's page is. `reset` is a link that gives an existing user a new sign-in. */
export type SetupState =
  | { readonly step: "checking"; readonly error?: Failure }
  /** The link opens nothing: it ran out, or (anything else) it was used, replaced or never made. */
  | { readonly step: "dead"; readonly expired?: boolean }
  /** An owner exists. `link`: the page came with a link that opens nothing. */
  | { readonly step: "closed"; readonly link: boolean }
  /** Nobody is set up and the address has no link. */
  | { readonly step: "no_link" }
  /** A link is for someone who isn't signed in. */
  | { readonly step: "signed_in"; readonly error?: Failure }
  /** A passkey is offered first (D-293); `name`: a reset link's account has its name already. */
  | { readonly step: "offer"; readonly name?: string; readonly reset: boolean; readonly error?: SetupError }
  /** `passkey`: a passkey may be used instead of the password. */
  | { readonly step: "account"; readonly name?: string; readonly reset: boolean; readonly error?: SetupError;
      readonly passkey?: boolean }
  /** `warning`: a synced passkey waits for the app's code (D-159). */
  | { readonly step: "app"; readonly app: AppSecret; readonly error?: Failure; readonly warning?: string }
  /** A hardware passkey needs nothing else. `unsure`: the answer got lost, but the link is used up. */
  | { readonly step: "done"; readonly unsure?: boolean }
  | { readonly step: "codes"; readonly codes: readonly string[] };

export type SetupError = Exclude<Reply, { readonly kind: "changed" }>;

export interface SetupProps {
  readonly state: SetupState;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onAccount: (name: string, password: string) => void;
  /** Makes a passkey for the name. */
  readonly onPasskey: (name: string) => void;
  /** Between the passkey offer and the password. */
  readonly onChoose: (passkey: boolean) => void;
  readonly onCode: (code: string) => void;
  /** Asks again whether the link works, after the server couldn't be reached. */
  readonly onRetry: () => void;
  /** Back to the first step. */
  readonly onStartOver: () => void;
  readonly onSignOut: () => void;
  /** On to the sign-in. */
  readonly onDone: () => void;
}

export function Setup(props: SetupProps) {
  const state = props.state;
  switch (state.step) {
    case "checking": {
      const error = state.error ?? null;
      return h(AuthCard, { title: "Set up AFClaude", children: error === null
        ? h("p", { className: "empty", role: "status" }, "Checking the link…")
        : h("div", { className: "form" }, [
          h(ErrorText, { of: error, text: failureText(error, "The link was refused.") }),
          h(Button, { text: "Try again", quiet: false, busy: props.busy, onClick: props.onRetry }),
        ]) });
    }
    case "dead":
      return state.expired === true
        ? h(AuthCard, { title: "This link has expired",
          children: h("p", null, "Links work for 24 hours. Make a new one on the server.") })
        : h(AuthCard, { title: "This link no longer works",
          children: h("p", null, "It was used or replaced, or it isn't complete. Make a new one on the server.") });
    case "closed":
      return h(AuthCard, { title: "AFClaude is already set up", children: [
        h("p", null, state.link ? "This link no longer works. Sign in, or make a new one on the server."
          : "Sign in to use it."),
        h(Button, { text: "Sign in", quiet: false, onClick: props.onDone }),
      ] });
    case "no_link":
      return h(AuthCard, { title: "Set up AFClaude",
        children: h("p", null, "Open the whole setup link made on the server.") });
    case "signed_in": {
      const error = state.error ?? null;
      return h(AuthCard, { title: "Sign out first", children: [
        h("p", null, "You're signed in. This link sets up a sign-in."),
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
        h(Button, { text: "Sign out", busy: props.busy, onClick: props.onSignOut }),
      ] });
    }
    case "offer": {
      const error = state.error ?? null;
      const waiting = props.busy === true || props.asking === true;
      return h(AuthCard, {
        title: state.reset ? "New sign-in" : "Set up AFClaude",
        toField: state.name === undefined,
        children: [
          h(Form, {
            answer: error,
            busy: waiting,
            onSend: (value) => props.onPasskey(value("username")),
            children: [
              h(Input, { label: "Name", name: "username", autocomplete: "username", maxlength: MAX_NAME,
                ...(state.name === undefined ? {} : { value: state.name, readOnly: true }) }),
              h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That name was refused.") }),
              h(Submit, { text: "Save a passkey", busy: waiting }),
            ],
          }),
          h(KindNote, {}),
          h("p", { className: "auth-links" },
            h("button", { type: "button", className: "link-button", onClick: () => props.onChoose(false) },
              "Use a password instead")),
        ],
      });
    }
    case "account": {
      const error = state.error ?? null;
      return h(AuthCard, {
        title: state.reset ? "New sign-in" : "Set up AFClaude",
        step: "Step 1 of 3",
        toField: true,
        children: [
          h(Form, {
            answer: error,
            busy: props.busy,
            onSend: (value) => props.onAccount(value("username"), value("password")),
            children: [
              h(Input, { label: "Name", name: "username", autocomplete: "username", maxlength: MAX_NAME,
                ...(state.name === undefined ? {} : { value: state.name, readOnly: true }) }),
              h(NewPassword, { label: state.reset ? "New password" : "Password" }),
              h(ErrorText, { of: error,
                text: error === null ? null : failureText(error, "Name or password was refused.") }),
              h(Submit, { text: "Next", busy: props.busy }),
            ],
          }),
          state.passkey === true ? h("p", { className: "auth-links" },
            h("button", { type: "button", className: "link-button", onClick: () => props.onChoose(true) },
              "Use a passkey instead")) : null,
        ],
      });
    }
    case "app":
      return h(AuthCard, { title: "Add your app", step: "Step 2 of 3", children: [
        state.warning === undefined ? null
          : h(SetupWarning, { warning: state.warning, onDrop: props.onStartOver }),
        h(AppStep, { app: state.app, button: "Next", busy: props.busy, onCode: props.onCode,
          back: { text: "Start over", onClick: props.onStartOver },
          ...(state.error === undefined ? {} : { error: state.error }) }),
      ] });
    case "done":
      return h(AuthCard, { title: state.unsure === true ? "Try signing in" : "Your passkey is saved", children: [
        h("p", null, state.unsure === true
          ? "AFClaude's answer got lost, and the link is used up: your passkey should be saved. Sign in with it."
          : "Sign in with it from now on."),
        h(Button, { text: "Sign in", quiet: false, onClick: props.onDone }),
      ] });
    case "codes":
      return h(AuthCard, { title: "Save your recovery codes", step: "Step 3 of 3",
        children: h(RecoveryCodes, { codes: state.codes, onDone: props.onDone }) });
  }
}

/** The warning over the app step, until it is read. */
function SetupWarning(props: { readonly warning: string; readonly onDrop: () => void }) {
  const [read, setRead] = useState(false);
  return read ? null : h(SyncedWarning, { warning: props.warning, keep: "Use it anyway", drop: "Start over",
    onKeep: () => setRead(true), onDrop: props.onDrop });
}

/** A signed-in person whom nobody has given a role yet (design §2). */
export function NoAccess(props: { readonly error?: Failure | null; readonly busy?: boolean | undefined;
  readonly onSignOut: () => void }) {
  const error = props.error ?? null;
  return h(AuthCard, { title: "No access yet", children: [
    h("p", null, "You're signed in. An owner has to give you access."),
    h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
    h(Button, { text: "Sign out", busy: props.busy, onClick: props.onSignOut }),
  ] });
}

/** Every zone the browser knows, with the ones in use even if it doesn't list them. */
export function zones(...used: readonly string[]): readonly string[] {
  return [...new Set([...Intl.supportedValuesOf("timeZone"), ...used])].sort();
}

export function ZoneSelect(props: { readonly value: string; readonly label: string;
  readonly extra?: readonly string[]; readonly onChange: (zone: string) => void }) {
  const ref = useRef<HTMLSelectElement | null>(null);
  // shows what is in force: a choice that couldn't be saved goes back
  useLayoutEffect(() => {
    if (ref.current !== null) ref.current.value = props.value;
  });
  return h("label", { className: "entry" }, [
    props.label,
    h("select", {
      ref,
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
  /** This choice also moves the run hours (the first owner's, D-446). */
  readonly movesRunHours: boolean;
  /** The last try to save it failed. */
  readonly error?: Failure | null;
  readonly busy?: boolean;
  readonly onSave: (zone: string) => void;
  readonly onKeep: () => void;
}

export function TimeZonePopup(props: TimeZonePopupProps) {
  const [zone, setZone] = useState(props.browser);
  return h(Dialog, { title: "Your time zone", onClose: props.onKeep, children: [
    h(ZoneSelect, { label: "Show times in", value: zone, extra: [props.current], onChange: setZone }),
    props.movesRunHours ? h("p", { className: "entry-hint" }, "The run hours use it too.") : null,
    h(ErrorText, { of: props.error ?? null,
      text: props.error === undefined || props.error === null ? null : failureText(props.error, "That didn't work.") }),
    h("div", { className: "actions" }, [
      h(Button, { text: "Save", quiet: false, busy: props.busy, onClick: () => props.onSave(zone) }),
      zone === props.current ? null : h("button", { type: "button", className: "button button--quiet",
        onClick: props.onKeep }, `Keep ${props.current}`),
    ]),
  ] });
}
