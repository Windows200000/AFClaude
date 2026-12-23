// The account page (design F11): your own sign-in. Passkeys and outside sign-in come with phase
// 6b. A function of its props; connected to the server later.
import { h, type ComponentChildren } from "preact";
import { AppStep, RecoveryCodes, ZoneSelect, type AppSecret } from "./auth.ts";
import { ErrorText, failureText, Form, Input, NewPassword, Submit, type Failure } from "./forms.ts";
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
  readonly password?: "changed" | Failure;
  /** Set while the authenticator app is being replaced. */
  readonly app?: { readonly app: AppSecret; readonly error?: Failure };
  /** New recovery codes, until they are confirmed as saved. */
  readonly newCodes?: readonly string[];
}

export interface AccountActions {
  readonly changePassword: (current: string, next: string) => void;
  readonly replaceApp: () => void;
  readonly confirmApp: (code: string) => void;
  readonly newCodes: () => void;
  readonly codesSaved: () => void;
  readonly signOut: () => void;
  readonly endSession: (id: string) => void;
  readonly forgetDevice: (id: string) => void;
  readonly timeZone: (zone: string) => void;
}

const ROLE_NAMES: Readonly<Record<Role, string>> = { owner: "Owner", manager: "Manager", editor: "Editor",
  viewer: "Viewer" };

function Card(props: { readonly title: string; readonly children: ComponentChildren }) {
  return h("section", { className: "card", "aria-label": props.title }, [h("h2", null, props.title), props.children]);
}

function Devices(props: { readonly items: readonly Device[]; readonly clock: Clock; readonly action: string;
  readonly empty: string; readonly onRemove: (id: string) => void }) {
  if (props.items.length === 0) return h("p", { className: "empty" }, props.empty);
  return h("ul", { className: "devices" }, props.items.map((item) => h("li", { key: item.id }, [
    h("span", { className: "device-name" }, item.label),
    item.current
      ? h("span", { className: "tag" }, "This one")
      : h("span", { className: "device-age" }, h(Age, { at: item.lastUsed, clock: props.clock })),
    item.current ? null : h("button", { type: "button", className: "button button--quiet",
      "aria-label": `${props.action} ${item.label}`, onClick: () => props.onRemove(item.id) }, props.action),
  ])));
}

export function Account(props: { readonly data: AccountData; readonly actions: AccountActions }) {
  const { data, actions } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const password = data.password;
  return h("div", { className: "account" }, [
    h("section", { className: "card account-you" }, [
      h("strong", null, data.name),
      h("span", { className: "tag" }, ROLE_NAMES[data.role]),
      h("span", { className: "spacer" }),
      h("button", { type: "button", className: "button button--quiet", onClick: actions.signOut }, "Sign out"),
    ]),
    h(Card, { title: "Password", children: h(Form, {
      // a fresh form after a change, so the typed passwords are gone
      key: password === "changed" ? "changed" : "form",
      label: "Change password",
      onSend: (value) => actions.changePassword(value("current"), value("password")),
      children: [
        // tells a password manager whose password this is
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: data.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        h(Input, { label: "Current password", name: "current", type: "password",
          autocomplete: "current-password" }),
        h(NewPassword, { label: "New password" }),
        h(ErrorText, { text: password === undefined || password === "changed" ? null
          : failureText(password, "The current password is wrong.") }),
        password === "changed" ? h("p", { className: "form-done", role: "status" }, "Password changed.") : null,
        h(Submit, { text: "Change password" }),
        h("p", { className: "entry-hint" }, "Your other devices have to sign in again."),
      ],
    }) }),
    h(Card, { title: "Authenticator app", children: data.app === undefined
      ? h("div", { className: "account-row" }, [
        h("span", null, ["Added ", h(Age, { at: data.appSince, clock }), " ago"]),
        h("button", { type: "button", className: "button button--quiet", onClick: actions.replaceApp }, "Replace"),
      ])
      : h(AppStep, { app: data.app.app, button: "Use this app", onCode: actions.confirmApp,
        ...(data.app.error === undefined ? {} : { error: data.app.error }) }) }),
    h(Card, { title: "Recovery codes", children: data.newCodes === undefined
      ? h("div", { className: "account-row" }, [
        h("span", null, `${data.codesLeft} left`),
        h("button", { type: "button", className: "button button--quiet", onClick: actions.newCodes },
          "Make new codes"),
      ])
      : h(RecoveryCodes, { codes: data.newCodes, onDone: actions.codesSaved }) }),
    h(Card, { title: "Signed in", children: h(Devices, { items: data.sessions, clock, action: "Sign out",
      empty: "Nowhere else.", onRemove: actions.endSession }) }),
    h(Card, { title: "Devices that skip the code", children: h(Devices, { items: data.remembered, clock,
      action: "Forget", empty: "Every device is asked for a code.", onRemove: actions.forgetDevice }) }),
    h(Card, { title: "Time zone", children: h(ZoneSelect, { label: "Show times in", value: data.timeZone,
      onChange: actions.timeZone }) }),
  ]);
}
