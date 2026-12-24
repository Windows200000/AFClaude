// The account page (design F11): your own sign-in. Passkeys and outside sign-in come with phase
// 6b. A function of its props; accountPage.ts holds the state and talks to the server.
import { h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import type { AppChange, CodesChange, NewPasswordValues } from "../accountPage.ts";
import type { StepUpRequest } from "../api/types.gen.ts";
import { Dialog } from "../components/dialog.ts";
import { AppStep, RecoveryCodes, ZoneSelect } from "./auth.ts";
import { Button, CodeInput, ErrorText, failureText, Form, Input, MAX_NEW_PASSWORD, MAX_PASSWORD_INPUT, NewPassword,
  RecoveryInput, Submit, type Failure, type Refused, type Reply } from "./forms.ts";
import { Age, type Clock } from "./parts.ts";
import type { Role } from "./types.ts";

/** A browser that is signed in. */
export interface SignedInBrowser {
  readonly id: number;
  readonly label: string;
  readonly lastSeen: string;
  readonly current: boolean;
}

/** A browser that may skip the code. */
export interface RememberedDevice {
  readonly id: number;
  readonly label: string;
  readonly added: string;
}

export interface AccountData {
  readonly name: string;
  readonly role: Role;
  readonly now: string;
  readonly timeZone: string;
  readonly appSince: string | null;
  readonly codesLeft: number;
  readonly sessions: readonly SignedInBrowser[];
  readonly devices: readonly RememberedDevice[];
  /** The answer to the last password change. */
  readonly password?: Reply;
  readonly app?: AppChange;
  readonly codes?: CodesChange;
  /** Set while password and code are asked for again. */
  readonly stepUp?: { readonly error?: Failure };
  /** The last change that has no form of its own (a button, the time zone) failed. */
  readonly problem?: Failure | Refused;
  /** Something is being sent. */
  readonly busy?: boolean;
}

export interface AccountActions {
  /** `read` gives what is in the form at the time it is called. */
  readonly changePassword: (read: () => NewPasswordValues) => void;
  readonly replaceApp: () => void;
  readonly confirmApp: (code: string) => void;
  /** Keeps the old app. */
  readonly cancelApp: () => void;
  readonly newCodes: () => void;
  readonly codesSaved: () => void;
  /** Keeps the old codes. */
  readonly cancelCodes: () => void;
  readonly stepUp: (password: string, kind: StepUpRequest["kind"], code: string) => void;
  readonly cancelStepUp: () => void;
  readonly signOut: () => void;
  readonly endSession: (id: number) => void;
  readonly endOtherSessions: () => void;
  readonly forgetDevice: (id: number) => void;
  readonly forgetAllDevices: () => void;
  readonly timeZone: (zone: string) => void;
}

const ROLE_NAMES: Readonly<Record<Role, string>> = { owner: "Owner", manager: "Manager", editor: "Editor",
  viewer: "Viewer" };

function Part(props: { readonly title: string; readonly children: ComponentChildren }) {
  return h("section", { className: "account-part", "aria-label": props.title }, [h("h2", null, props.title), props.children]);
}

interface Row {
  readonly id: number;
  readonly label: string;
  /** Null: the browser this page is open in, which can't be removed here. */
  readonly detail: ComponentChildren | null;
}

function Devices(props: { readonly rows: readonly Row[]; readonly action: string; readonly all: string;
  readonly empty: string; readonly busy: boolean | undefined; readonly onRemove: (id: number) => void;
  readonly onRemoveAll: () => void }) {
  if (props.rows.length === 0) return h("p", { className: "empty" }, props.empty);
  return h("div", null, [
    h("ul", { className: "devices" }, props.rows.map((row) => h("li", { key: row.id }, [
      h("span", { className: "device-name" }, row.label),
      row.detail === null
        ? h("span", { className: "tag" }, "This browser")
        : h("span", { className: "device-age" }, row.detail),
      row.detail === null ? null : h(Button, { text: props.action, label: `${props.action} ${row.label}`,
        busy: props.busy, onClick: () => props.onRemove(row.id) }),
    ]))),
    props.rows.some((row) => row.detail !== null)
      ? h("div", { className: "account-row" }, h(Button, { text: props.all, busy: props.busy,
        onClick: props.onRemoveAll })) : null,
  ]);
}

function Done(props: { readonly text: string }) {
  return h("p", { className: "form-done", role: "status" }, props.text);
}

/** Password and a code again, for the changes that need a sign-in just made. */
function StepUp(props: { readonly name: string; readonly error: Failure | null; readonly busy: boolean | undefined;
  readonly app: boolean; readonly codes: boolean; readonly actions: AccountActions }) {
  const [recovery, setRecovery] = useState(!props.app);
  const { error, busy, actions } = props;
  return h(Dialog, { title: "Confirm it's you", onClose: actions.cancelStepUp, children: [
    h(Form, {
      answer: error,
      busy,
      onSend: (value) => actions.stepUp(value("current"), recovery ? "recovery_code" : "totp", value("code")),
      children: [
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: props.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        h(Input, { label: "Password", name: "current", type: "password", autocomplete: "current-password",
          maxlength: MAX_PASSWORD_INPUT }),
        recovery ? h(RecoveryInput, { key: "recovery" }) : h(CodeInput, { key: "app" }),
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "Password or code is wrong.") }),
        h(Submit, { text: "Confirm", busy }),
      ],
    }),
    h("p", { className: "auth-links" }, [
      props.app && props.codes ? h("button", { type: "button", className: "link-button",
        onClick: () => setRecovery(!recovery) }, recovery ? "Use your app" : "Use a recovery code") : null,
      h("button", { type: "button", className: "link-button", onClick: actions.cancelStepUp }, "Cancel"),
    ]),
  ] });
}

/** The page before its data is there, or when it couldn't be loaded. */
export function AccountLoading(props: { readonly problem: Failure | Refused | null; readonly busy: boolean;
  readonly onRetry: () => void; readonly onSignOut: () => void }) {
  return h("div", { className: "account" }, [
    h(ErrorText, { of: props.problem,
      text: props.problem === null ? null : failureText(props.problem, "That didn't work.") }),
    h("div", { className: "account-row" }, [
      props.busy ? h("span", { className: "empty", role: "status" }, "Loading…")
        : h(Button, { text: "Try again", quiet: false, onClick: props.onRetry }),
      h(Button, { text: "Sign out", busy: props.busy, onClick: props.onSignOut }),
    ]),
  ]);
}

export function Account(props: { readonly data: AccountData; readonly actions: AccountActions }) {
  const { data, actions } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const password = data.password ?? null;
  const problem = data.problem ?? null;
  const busy = data.busy;
  const app = data.app;
  const codes = data.codes;
  return h("div", { className: "account" }, [
    // stays in sight wherever on the page the button was
    h("div", { className: "account-problem" }, h(ErrorText, { of: problem,
      text: problem === null ? null : failureText(problem, "That didn't work.") })),
    h("section", { className: "account-part account-you" }, [
      h("strong", null, data.name),
      h("span", { className: "tag" }, ROLE_NAMES[data.role]),
      h("span", { className: "spacer" }),
      h(Button, { text: "Sign out", busy, onClick: actions.signOut }),
    ]),
    h(Part, { title: "Password", children: h(Form, {
      answer: password,
      busy,
      label: "Change password",
      onSend: (value) => actions.changePassword(() => ({ current: value("current"), next: value("password") })),
      children: [
        // tells a password manager whose password this is
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: data.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        h(Input, { label: "Current password", name: "current", type: "password",
          autocomplete: "current-password", maxlength: MAX_PASSWORD_INPUT }),
        h(NewPassword, { label: "New password", maxlength: MAX_NEW_PASSWORD }),
        h(ErrorText, { of: password, text: password === null || password.kind === "changed" ? null
          : failureText(password, "The current password is wrong.") }),
        password?.kind === "changed" ? h(Done, { text: "Password changed." }) : null,
        h(Submit, { text: "Change password", busy }),
        h("p", { className: "entry-hint" }, "Your other devices have to sign in again."),
      ],
    }) }),
    h(Part, { title: "Authenticator app", children: app?.step === "adding"
      ? h(AppStep, { app: app.app, button: "Use this app", busy, onCode: actions.confirmApp,
        back: { text: "Cancel", onClick: actions.cancelApp },
        ...(app.error === undefined ? {} : { error: app.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, [
          h("span", null, data.appSince === null ? "None" : ["Added ", h(Age, { at: data.appSince, clock }), " ago"]),
          h(Button, { text: "Replace", busy, onClick: actions.replaceApp }),
        ]),
        app?.step === "done" ? h(Done, { text: "New app in use." }) : null,
        app?.step === "failed" ? h(ErrorText, { of: app.error, text: failureText(app.error, "") }) : null,
      ]) }),
    h(Part, { title: "Recovery codes", children: codes?.step === "saving"
      ? h(RecoveryCodes, { codes: codes.codes, busy, note: "Your old codes work until you press Done.",
        onDone: actions.codesSaved, onCancel: actions.cancelCodes,
        ...(codes.error === undefined ? {} : { error: codes.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, [
          h("span", null, `${data.codesLeft} left`),
          h(Button, { text: "Make new codes", busy, onClick: actions.newCodes }),
        ]),
        codes?.step === "done" ? h(Done, { text: "New codes in use." }) : null,
        codes?.step === "failed" ? h(ErrorText, { of: codes.error, text: failureText(codes.error, "") }) : null,
      ]) }),
    h(Part, { title: "Signed in", children: h(Devices, {
      rows: data.sessions.map((item) => ({ id: item.id, label: item.label,
        detail: item.current ? null : h(Age, { at: item.lastSeen, clock }) })),
      action: "Sign out", all: "Sign out all others", empty: "Nowhere else.", busy,
      onRemove: actions.endSession, onRemoveAll: actions.endOtherSessions }) }),
    h(Part, { title: "Devices that skip the code", children: h(Devices, {
      rows: data.devices.map((item) => ({ id: item.id, label: item.label,
        detail: ["added ", h(Age, { at: item.added, clock }), " ago"] })),
      action: "Forget", all: "Forget all", empty: "Every device is asked for a code.", busy,
      onRemove: actions.forgetDevice, onRemoveAll: actions.forgetAllDevices }) }),
    h(Part, { title: "Time zone", children: h(ZoneSelect, { label: "Show times in", value: data.timeZone,
      onChange: actions.timeZone }) }),
    data.stepUp === undefined ? null : h(StepUp, { name: data.name, error: data.stepUp.error ?? null, busy,
      app: data.appSince !== null, codes: data.codesLeft > 0, actions }),
  ]);
}
