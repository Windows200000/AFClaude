// The account page (design F11): your own sign-in. Passkeys and outside sign-in come with phase
// 6b. A function of its props; connected to the server later.
import { h, type ComponentChildren } from "preact";
import { AppStep, RecoveryCodes, ZoneSelect, type AppSecret } from "./auth.ts";
import { Button, ErrorText, failureText, Form, Input, MAX_PASSWORD_INPUT, NewPassword, Submit, type Failure }
  from "./forms.ts";
import { Age, type Clock } from "./parts.ts";
import type { Role } from "./types.ts";

/** A browser that is signed in, or that may skip the code. */
export interface Device {
  readonly id: string;
  readonly label: string;
  readonly lastUsed: string;
  readonly current: boolean;
}

export interface AccountData {
  readonly name: string;
  readonly role: Role;
  readonly now: string;
  readonly timeZone: string;
  readonly appSince: string;
  readonly codesLeft: number;
  readonly sessions: readonly Device[];
  readonly remembered: readonly Device[];
  /** The result of the last password change. */
  readonly password?: { readonly kind: "changed" } | Failure;
  /** Set while the authenticator app is being replaced. */
  readonly app?: { readonly app: AppSecret; readonly error?: Failure };
  /** New recovery codes, until they are confirmed as saved. */
  readonly newCodes?: readonly string[];
  /** The last change that has no form of its own (a button, the time zone) failed. */
  readonly problem?: Failure;
  /** Something is being sent. */
  readonly busy?: boolean;
}

export interface AccountActions {
  readonly changePassword: (current: string, next: string) => void;
  readonly replaceApp: () => void;
  readonly confirmApp: (code: string) => void;
  /** Keeps the old app. */
  readonly cancelApp: () => void;
  readonly newCodes: () => void;
  readonly codesSaved: () => void;
  readonly signOut: () => void;
  readonly endSession: (id: string) => void;
  readonly forgetDevice: (id: string) => void;
  readonly timeZone: (zone: string) => void;
}

const ROLE_NAMES: Readonly<Record<Role, string>> = { owner: "Owner", manager: "Manager", editor: "Editor",
  viewer: "Viewer" };

function Part(props: { readonly title: string; readonly children: ComponentChildren }) {
  return h("section", { className: "account-part", "aria-label": props.title }, [h("h2", null, props.title), props.children]);
}

function Devices(props: { readonly items: readonly Device[]; readonly clock: Clock; readonly action: string;
  readonly empty: string; readonly busy: boolean | undefined; readonly onRemove: (id: string) => void }) {
  if (props.items.length === 0) return h("p", { className: "empty" }, props.empty);
  return h("ul", { className: "devices" }, props.items.map((item) => h("li", { key: item.id }, [
    h("span", { className: "device-name" }, item.label),
    item.current
      ? h("span", { className: "tag" }, "This one")
      : h("span", { className: "device-age" }, h(Age, { at: item.lastUsed, clock: props.clock })),
    item.current ? null : h(Button, { text: props.action, label: `${props.action} ${item.label}`, busy: props.busy,
      onClick: () => props.onRemove(item.id) }),
  ])));
}

/** All of the page that is connected to the server so far: signing out. */
export function SignOutOnly(props: { readonly problem: Failure | null; readonly busy?: boolean | undefined;
  readonly onSignOut: () => void }) {
  return h("div", { className: "account" }, [
    h(ErrorText, { of: props.problem,
      text: props.problem === null ? null : failureText(props.problem, "That didn't work.") }),
    h("div", { className: "account-row" }, h(Button, { text: "Sign out", busy: props.busy, onClick: props.onSignOut })),
    h("p", { className: "empty" }, "The rest of this page isn't ready yet."),
  ]);
}

export function Account(props: { readonly data: AccountData; readonly actions: AccountActions }) {
  const { data, actions } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const password = data.password ?? null;
  const problem = data.problem ?? null;
  const busy = data.busy;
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
      onSend: (value) => actions.changePassword(value("current"), value("password")),
      children: [
        // tells a password manager whose password this is
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: data.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        h(Input, { label: "Current password", name: "current", type: "password",
          autocomplete: "current-password", maxlength: MAX_PASSWORD_INPUT }),
        h(NewPassword, { label: "New password" }),
        h(ErrorText, { of: password, text: password === null || password.kind === "changed" ? null
          : failureText(password, "The current password is wrong.") }),
        password?.kind === "changed"
          ? h("p", { className: "form-done", role: "status" }, "Password changed.") : null,
        h(Submit, { text: "Change password", busy }),
        h("p", { className: "entry-hint" }, "Your other devices have to sign in again."),
      ],
    }) }),
    h(Part, { title: "Authenticator app", children: data.app === undefined
      ? h("div", { className: "account-row" }, [
        h("span", null, ["Added ", h(Age, { at: data.appSince, clock }), " ago"]),
        h(Button, { text: "Replace", busy, onClick: actions.replaceApp }),
      ])
      : h(AppStep, { app: data.app.app, button: "Use this app", busy, onCode: actions.confirmApp,
        back: { text: "Cancel", onClick: actions.cancelApp },
        ...(data.app.error === undefined ? {} : { error: data.app.error }) }) }),
    h(Part, { title: "Recovery codes", children: data.newCodes === undefined
      ? h("div", { className: "account-row" }, [
        h("span", null, `${data.codesLeft} left`),
        h(Button, { text: "Make new codes", busy, onClick: actions.newCodes }),
      ])
      : h(RecoveryCodes, { codes: data.newCodes, onDone: actions.codesSaved }) }),
    h(Part, { title: "Signed in", children: h(Devices, { items: data.sessions, clock, action: "Sign out",
      empty: "Nowhere else.", busy, onRemove: actions.endSession }) }),
    h(Part, { title: "Devices that skip the code", children: h(Devices, { items: data.remembered, clock,
      action: "Forget", empty: "Every device is asked for a code.", busy, onRemove: actions.forgetDevice }) }),
    h(Part, { title: "Time zone", children: h(ZoneSelect, { label: "Show times in", value: data.timeZone,
      onChange: actions.timeZone }) }),
  ]);
}
