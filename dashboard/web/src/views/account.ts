// The account page (design F11): your own sign-in. Linking an outside sign-in comes later in phase
// 6b. A function of its props; accountPage.ts holds the state and talks to the server.
import { kw, say, type Text } from "../glossary.ts";
import { h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import type { AppChange, CodesChange, NewPasswordValues } from "../accountPage.ts";
import type { PasskeyView } from "../api/types.gen.ts";
import { UNSUPPORTED } from "../auth/webauthn.ts";
import { Tooltip } from "../components/tooltip.ts";
import { around, note } from "./explain.ts";
import { AppStep, RecoveryCodes, ZoneSelect } from "./auth.ts";
import { Button, ErrorText, failureText, Form, Input, MAX_PASSWORD_INPUT, NewPassword,
  Submit, type Failure, type Refused, type Reply } from "./forms.ts";
import { Age, type Clock } from "./parts.ts";
import { KindNote, SyncedWarning } from "./passkeys.ts";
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
  /** False: there is none to change. */
  readonly hasPassword: boolean;
  readonly appSince: string | null;
  readonly codesLeft: number;
  readonly sessions: readonly SignedInBrowser[];
  readonly devices: readonly RememberedDevice[];
  /** The answer to the last password change. */
  readonly password?: Reply;
  readonly app?: AppChange;
  readonly codes?: CodesChange;
  readonly passkeys: readonly PasskeyView[];
  /** False: this browser can't make passkeys. */
  readonly canPasskey: boolean;
  /** A new or waiting synced passkey's warning is open (D-159). */
  readonly synced?: { readonly warning: string };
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
  readonly addPasskey: () => void;
  readonly reviewPasskey: (id: number) => void;
  readonly keepPasskey: () => void;
  readonly dropPasskey: () => void;
  readonly renamePasskey: (id: number, label: string) => void;
  readonly removePasskey: (id: number) => void;
  readonly signOut: () => void;
  readonly endSession: (id: number) => void;
  readonly endOtherSessions: () => void;
  readonly forgetDevice: (id: number) => void;
  readonly forgetAllDevices: () => void;
  readonly timeZone: (zone: string) => void;
}

const ROLE_NAMES: Readonly<Record<Role, string>> = { owner: "Owner", manager: "Manager", editor: "Editor",
  viewer: "Viewer" };

function Part(props: { readonly title: string; readonly tip: Text; readonly children: ComponentChildren }) {
  return note("section", props.tip, { className: "account-part", "aria-label": props.title },
    [h("h2", null, props.title), props.children]);
}

interface Row {
  readonly id: number;
  readonly label: string;
  /** Null: the browser this page is open in, which can't be removed here. */
  readonly detail: ComponentChildren | null;
}

function Devices(props: { readonly rows: readonly Row[]; readonly action: string; readonly all: string;
  readonly empty: string; readonly row: Text; readonly one: Text; readonly every: Text;
  readonly busy: boolean | undefined; readonly onRemove: (id: number) => void;
  readonly onRemoveAll: () => void }) {
  if (props.rows.length === 0) return note("p", props.row, { className: "empty" }, props.empty);
  return h("div", null, [
    h("ul", { className: "devices" }, props.rows.map((row) => note("li", props.row, { key: row.id }, [
      h("span", { className: "device-name" }, row.label),
      row.detail === null
        ? h("span", { className: "tag" }, "This browser")
        : h("span", { className: "device-age" }, row.detail),
      row.detail === null ? null : h(Button, { text: props.action, tip: props.one, label: `${props.action} ${row.label}`,
        busy: props.busy, onClick: () => props.onRemove(row.id) }),
    ]))),
    props.rows.some((row) => row.detail !== null)
      ? h("div", { className: "account-row" }, h(Button, { text: props.all, tip: props.every, busy: props.busy,
        onClick: props.onRemoveAll })) : null,
  ]);
}

function Done(props: { readonly text: string }) {
  return around("Your last change worked. Nothing else to do.",
    h("p", { className: "form-done", role: "status" }, props.text));
}

const MAX_LABEL = 100;

function Passkey(props: { readonly passkey: PasskeyView; readonly clock: Clock; readonly busy: boolean | undefined;
  readonly actions: AccountActions }) {
  const { passkey, clock, busy, actions } = props;
  const [renaming, setRenaming] = useState(false);
  if (renaming) {
    return h("li", null, h(Form, {
      answer: null,
      busy,
      label: `Rename ${passkey.label}`,
      onSend: (value) => {
        setRenaming(false);
        actions.renamePasskey(passkey.id, value("label").trim());
      },
      children: [
        h(Input, { label: "Name", tip: "So you can tell your passkeys apart: your own name for this one.", name: "label", autocomplete: "off", maxlength: MAX_LABEL,
          value: passkey.label }),
        h("div", { className: "account-row" }, [
          h(Submit, { text: "Save", tip: "Keeps the new name. Nothing else about the passkey changes.", busy }),
          h(Button, { text: "Cancel", tip: "Leaves the name as it was; nothing is saved.", onClick: () => setRenaming(false) }),
        ]),
      ],
    }));
  }
  const pending = passkey.pending_until !== null;
  const off = passkey.disabled_at !== null;
  return note("li", say`One of your keys: a ${kw("passkey", "passkey")} that signs you in without a password.`, {}, [
    h("span", { className: "device-name" }, passkey.label),
    h("span", { className: "tag" }, h(Tooltip, { text: say`How this ${kw("passkey", "passkey")} was when added: ${passkey.message}`,
      children: passkey.kind === "hardware" ? "Hardware" : "Synced" })),
    off ? h("span", { className: "tag tag-warn" }, h(Tooltip, {
      text: `${passkey.disabled_why ?? "It can't be used to sign in."} You can remove it here.`,
      children: "Switched off" })) : null,
    pending ? h("span", { className: "tag tag-warn" }, h(Tooltip, { text: "Not used yet, so nobody can slip one in: press Review, then keep or remove it.", children: "Not kept yet" })) : null,
    h("span", { className: "device-age" }, passkey.last_used_at === null
      ? ["added ", h(Age, { at: passkey.created_at, clock }), " ago"]
      : ["used ", h(Age, { at: passkey.last_used_at, clock }), " ago"]),
    pending ? h(Button, { text: "Review", tip: "Read what it is, then keep or remove it. It signs you in only once kept.", label: `Review ${passkey.label}`, busy,
      onClick: () => actions.reviewPasskey(passkey.id) }) : null,
    h(Button, { text: "Rename", tip: "Gives it another name; only the name changes.", label: `Rename ${passkey.label}`, busy, onClick: () => setRenaming(true) }),
    h(Button, { text: "Remove", tip: "Stops it from signing you in. It stays on your device until you delete it there.", label: `Remove ${passkey.label}`, busy,
      onClick: () => actions.removePasskey(passkey.id) }),
  ]);
}

/** The page before its data is there, or when it couldn't be loaded. */
export function AccountLoading(props: { readonly problem: Failure | Refused | null; readonly busy: boolean;
  readonly onRetry: () => void; readonly onSignOut: () => void }) {
  return h("div", { className: "account" }, [
    h(ErrorText, { of: props.problem,
      text: props.problem === null ? null : failureText(props.problem, "That didn't work.") }),
    h("div", { className: "account-row" }, [
      props.busy ? note("span", "Your account is being fetched; this takes a moment.",
        { className: "empty", role: "status" }, "Loading…")
        : h(Button, { text: "Try again", tip: "Loads your account once more. Nothing else changes.", quiet: false, onClick: props.onRetry }),
      h(Button, { text: "Sign out", tip: "Ends your sign-in in this browser, so nobody else here can act as you.", busy: props.busy, onClick: props.onSignOut }),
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
    note("section", "Who is signed in here and what you may do; an owner sets your role.",
    { className: "account-part account-you" }, [
      h("strong", null, data.name),
      h("span", { className: "tag" }, ROLE_NAMES[data.role]),
      h("span", { className: "spacer" }),
      h(Button, { text: "Sign out", tip: "Ends your sign-in in this browser, so nobody else here can act as you.", busy, onClick: actions.signOut }),
    ]),
    data.hasPassword ? h(Part, { title: "Password", tip: "What you sign in with. Changing it signs your other devices out.", children: h(Form, {
      answer: password,
      busy,
      label: "Change password",
      onSend: (value) => actions.changePassword(() => ({ current: value("current"), next: value("password") })),
      children: [
        // tells a password manager whose password this is
        h("input", { type: "text", name: "username", autocomplete: "username", defaultValue: data.name,
          readOnly: true, className: "unseen", tabIndex: -1, "aria-hidden": "true" }),
        h(Input, { label: "Current password", tip: "Shows that the change comes from you: the password you use now.", name: "current", type: "password",
          autocomplete: "current-password", maxlength: MAX_PASSWORD_INPUT }),
        h(NewPassword, { label: "New password" }),
        h(ErrorText, { of: password, text: password === null || password.kind === "changed" ? null
          : failureText(password, "The current password is wrong.") }),
        password?.kind === "changed" ? h(Done, { text: "Password changed." }) : null,
        h(Submit, { text: "Change password", tip: "Saves the new password; your other devices have to sign in again.", busy }),
        h("p", { className: "entry-hint" }, "Your other devices have to sign in again."),
      ],
    }) }) : null,
    h(Part, { title: "Authenticator app", tip: say`Keeps others out even with your password: the app gives the codes for the ${kw("secondStep", "second step")}.`, children: app?.step === "adding"
      ? h(AppStep, { app: app.app, button: "Use this app", busy, onCode: actions.confirmApp,
        back: { text: "Cancel", onClick: actions.cancelApp },
        ...(app.error === undefined ? {} : { error: app.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, [
          h("span", null, data.appSince === null ? "None" : ["Added ", h(Age, { at: data.appSince, clock }), " ago"]),
          h(Button, { text: "Replace", tip: "Moves to another app. The old one works until the new one has shown a right code.", busy, onClick: actions.replaceApp }),
        ]),
        app?.step === "done" ? h(Done, { text: "New app in use." }) : null,
        app?.step === "failed" ? h(ErrorText, { of: app.error, text: failureText(app.error, "") }) : null,
      ]) }),
    h(Part, { title: "Recovery codes", tip: say`Gets you back in without your app: each ${kw("recoveryCode", "recovery code")} works once.`, children: codes?.step === "saving"
      ? h(RecoveryCodes, { codes: codes.codes, busy, note: "Your old codes work until you press Done.",
        onDone: actions.codesSaved, onCancel: actions.cancelCodes,
        ...(codes.error === undefined ? {} : { error: codes.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, [
          h("span", null, `${data.codesLeft} left`),
          h(Button, { text: "Make new codes", tip: "Gets you fresh codes; the old ones stop working once you confirm.", busy, onClick: actions.newCodes }),
        ]),
        codes?.step === "done" ? h(Done, { text: "New codes in use." }) : null,
        codes?.step === "failed" ? h(ErrorText, { of: codes.error, text: failureText(codes.error, "") }) : null,
      ]) }),
    h(Part, { title: "Passkeys", tip: say`So you never type a password: a ${kw("passkey", "passkey")} on your phone, computer or security key.`, children: h("div", null, [
      data.passkeys.length === 0 ? note("p", say`No ${kw("passkey", "passkey")} yet. Add one with the button below to sign in without typing.`,
        { className: "empty" }, "No passkey yet.")
        : h("ul", { className: "devices" }, data.passkeys.map((passkey) =>
          h(Passkey, { key: passkey.id, passkey, clock, busy, actions }))),
      data.canPasskey ? h("div", { className: "account-row" }, h(Button, { text: "Add a passkey", tip: "Saves a new one; your browser asks where to keep it.", busy,
        onClick: actions.addPasskey })) : note("p", "This browser can't make one. Another browser or device may be able to.",
        { className: "empty" }, UNSUPPORTED),
      data.canPasskey ? h(KindNote, {}) : null,
    ]) }),
    data.synced === undefined ? null : h(SyncedWarning, { warning: data.synced.warning, keep: "Keep it",
      drop: "Remove it", busy, onKeep: actions.keepPasskey, onDrop: actions.dropPasskey }),
    h(Part, { title: "Signed in", tip: "So you can spot a stranger: the browsers signed in as you. Sign out any you don't know.", children: h(Devices, {
      rows: data.sessions.map((item) => ({ id: item.id, label: item.label,
        detail: item.current ? null : h(Age, { at: item.lastSeen, clock }) })),
      action: "Sign out", all: "Sign out all others", empty: "Nowhere else.", busy,
      row: "A browser signed in as you, with when it was last used.",
      one: "Signs that browser out; it has to sign in again.",
      every: "Signs out everywhere but here.",
      onRemove: actions.endSession, onRemoveAll: actions.endOtherSessions }) }),
    h(Part, { title: "Devices that skip the code", tip: "Saves typing: devices not asked for a code at sign-in. They still need the password.", children: h(Devices, {
      rows: data.devices.map((item) => ({ id: item.id, label: item.label,
        detail: ["added ", h(Age, { at: item.added, clock }), " ago"] })),
      action: "Forget", all: "Forget all", empty: "Every device is asked for a code.", busy,
      row: "A device that skips the code, with when you allowed it.",
      one: "Asks this device for a code again at its next sign-in.",
      every: "Asks every device for a code again at their next sign-in.",
      onRemove: actions.forgetDevice, onRemoveAll: actions.forgetAllDevices }) }),
    h(Part, { title: "Time zone", tip: "So times read right where you are. It changes only how they look, unless you are the first owner.", children: h(ZoneSelect, { label: "Show times in", value: data.timeZone,
      onChange: actions.timeZone }) }),
  ]);
}
