// The account page (design F11, 16_pages.md "Account"): your own sign-in. One tile per thing that keeps it
// safe, green when it is good and amber with its reason when not; a tile opens its form in place, one at a
// time. The sign-in provider's tile links it to this account or takes it off (D-622). A function of its props (the open tile is the
// view's); accountPage.ts holds the state and talks to the server.
import { kw, say, type Text } from "../glossary.ts";
import { Fragment, h, type ComponentChildren } from "preact";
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
import { Block, Blocks, Chip, PageHead, type Tone } from "./shapes.ts";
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
  /** Null: signed in without a role (D-622). */
  readonly role: Role | null;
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
  /** The sign-in provider; left out while signing in through one is off. */
  readonly provider?: { readonly label: string; readonly linked: boolean; readonly only: boolean };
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
  /** Leaves for the provider, to sign in there and add that sign-in to this account. */
  readonly linkProvider: () => void;
  readonly unlinkProvider: () => void;
}

const ROLE_NAMES: Readonly<Record<Role, string>> = { owner: "Owner", manager: "Manager", editor: "Editor",
  viewer: "Viewer" };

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
    h("ul", { className: "devices" }, props.rows.map((row) => note("li", props.row, { key: row.id, "data-part": "" }, [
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
  const pending = passkey.pending_until !== null;
  const off = passkey.disabled_at !== null;
  return note("li", say`One of your keys: a ${kw("passkey", "passkey")} that signs you in without a password.`, { "data-part": "" }, [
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
    h(Button, { text: "Rename", tip: "Gives it another name; only the name changes.", label: `Rename ${passkey.label}`, busy, open: renaming,
      onClick: () => setRenaming(!renaming) }),
    h(Button, { text: "Remove", tip: "Stops it from signing you in. It stays on your device until you delete it there.", label: `Remove ${passkey.label}`, busy,
      onClick: () => actions.removePasskey(passkey.id) }),
    !renaming ? null : h(Form, {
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
    }),
  ]);
}

/** The page before its data is there, or when it couldn't be loaded. */
export function AccountLoading(props: { readonly problem: Failure | Refused | null; readonly busy: boolean;
  readonly onRetry: () => void; readonly onSignOut: () => void }) {
  return h("div", { className: "account" }, [
    h(ErrorText, { of: props.problem,
      text: props.problem === null ? null : failureText(props.problem, "That didn't work.") }),
    h("div", { className: "account-row" }, [
      props.busy ? h("span", { className: "empty", role: "status" }, "Loading…")
        : h(Button, { text: "Try again", tip: "Loads your account once more. Nothing else changes.", quiet: false, onClick: props.onRetry }),
      h(Button, { text: "Sign out", tip: "Ends your sign-in in this browser, so nobody else here can act as you.", busy: props.busy, onClick: props.onSignOut }),
    ]),
  ]);
}

export type AccountTile = "password" | "app" | "codes" | "passkeys" | "devices" | "provider";

/** As few codes as this and the tile says so. */
export const FEW_CODES = 3;

interface TileState {
  readonly id: AccountTile;
  readonly name: string;
  /** Green "ok", amber "warn", or neither (only the edge): nothing wrong, nothing there. */
  readonly tone?: "ok" | "warn";
  /** The one value, or the reason it is amber. */
  readonly line: ComponentChildren;
  readonly tip: Text;
}

const SIGN: Readonly<Record<"ok" | "warn", { readonly mark: string; readonly word: string }>> = {
  ok: { mark: "\u2713", word: "good" }, warn: { mark: "!", word: "needs a look" } };

/** The tiles that apply to this account, a missing second step first (16_pages.md "Trouble"). */
export function accountTiles(data: AccountData, clock: Clock): readonly TileState[] {
  const waiting = data.passkeys.filter((key) => key.pending_until !== null || key.disabled_at !== null).length;
  const keys = data.passkeys.length;
  const bare = data.hasPassword && data.appSince === null;
  const app: TileState = { id: "app", name: "Second sign-in step", ...(data.appSince === null
    ? (bare ? { tone: "warn" as const, line: "Not set up" } : { line: "None" })
    : { tone: "ok" as const, line: ["App added ", h(Age, { at: data.appSince, clock }), " ago"] }),
    tip: "Keeps others out even with your password: your authenticator app gives the codes of the second sign-in step." };
  const tiles: TileState[] = [
    ...(data.hasPassword ? [{ id: "password" as const, name: "Password", tone: "ok" as const, line: "Set",
      tip: "What you sign in with. Open it to change it; that signs your other devices out." }] : []),
    { id: "codes", name: "Recovery codes", tone: data.codesLeft <= FEW_CODES ? "warn" : "ok",
      line: data.codesLeft === 1 ? "1 code left" : `${data.codesLeft} codes left`,
      tip: "Gets you back in when your app is gone: each recovery code is a spare and works once." },
    { id: "passkeys", name: "Passkeys", ...(waiting > 0
      ? { tone: "warn" as const, line: `${waiting} to look at` }
      : keys === 0 ? { line: "None" } : { tone: "ok" as const, line: keys === 1 ? "1 passkey" : `${keys} passkeys` }),
      tip: say`So you never type a password: a ${kw("passkey", "passkey")} on your phone, computer or security key.` },
    { id: "devices", name: "Devices", tone: "ok", line: `${data.sessions.length} signed in`,
      tip: "So you can spot a stranger: where you are signed in, and which devices skip the code." },
    ...(data.provider === undefined ? [] : [{ id: "provider" as const, name: "Sign-in provider",
      ...(data.provider.linked ? { tone: "ok" as const, line: "Linked" } : { line: "Not linked" }),
      tip: "So your provider's sign-in opens this account, instead of making a second one." }]),
  ];
  // the second step: right after the password, or first and the whole row when it is missing
  tiles.splice(bare ? 0 : data.hasPassword ? 1 : 0, 0, app);
  return tiles;
}

/** The tile whose change is under way or just ended, which is open from the start. */
const busyTile = (data: AccountData): AccountTile | null =>
  data.password !== undefined ? "password" : data.app !== undefined ? "app"
    : data.codes !== undefined ? "codes" : null;

export function Account(props: { readonly data: AccountData; readonly actions: AccountActions;
  readonly open?: AccountTile }) {
  const { data, actions } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const password = data.password ?? null;
  const problem = data.problem ?? null;
  const busy = data.busy;
  const app = data.app;
  const codes = data.codes;
  const [open, setOpen] = useState<AccountTile | null>(() => props.open ?? busyTile(data));

  const panel = (id: AccountTile): ComponentChildren => {
    if (id === "password") return h(Form, {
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
      ],
    });
    if (id === "app") return app?.step === "adding"
      ? h(AppStep, { app: app.app, button: "Use this app", busy, onCode: actions.confirmApp,
        back: { text: "Cancel", onClick: actions.cancelApp },
        ...(app.error === undefined ? {} : { error: app.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, h(Button, { text: data.appSince === null ? "Set up" : "Replace", spot: "app",
          tip: "Moves to an app you scan now. An old one works until the new one has shown a right code.",
          quiet: data.appSince !== null, busy, onClick: actions.replaceApp })),
        app?.step === "done" ? h(Done, { text: "New app in use." }) : null,
        app?.step === "failed" ? h(ErrorText, { of: app.error, text: failureText(app.error, "") }) : null,
      ]);
    if (id === "codes") return codes?.step === "saving"
      ? h(RecoveryCodes, { codes: codes.codes, busy, note: "Your old codes work until you press Done.",
        onDone: actions.codesSaved, onCancel: actions.cancelCodes,
        ...(codes.error === undefined ? {} : { error: codes.error }) })
      : h("div", null, [
        h("div", { className: "account-row" }, h(Button, { text: "Make new codes",
          tip: "Gets you fresh codes; the old ones stop working once you confirm.", busy,
          quiet: data.codesLeft > FEW_CODES, onClick: actions.newCodes })),
        codes?.step === "done" ? h(Done, { text: "New codes in use." }) : null,
        codes?.step === "failed" ? h(ErrorText, { of: codes.error, text: failureText(codes.error, "") }) : null,
      ]);
    if (id === "passkeys") return h("div", null, [
      data.passkeys.length === 0 ? note("p", say`Add one with the button below to sign in without typing.`,
        { className: "empty" }, "No passkey yet.")
        : h("ul", { className: "devices" }, data.passkeys.map((passkey) =>
          h(Passkey, { key: passkey.id, passkey, clock, busy, actions }))),
      data.canPasskey ? h("div", { className: "account-row" }, h(Button, { text: "Add a passkey", tip: "Saves a new one; your browser asks where to keep it.", busy,
        onClick: actions.addPasskey })) : note("p", "This browser can't make one. Another browser or device may be able to.",
        { className: "empty" }, UNSUPPORTED),
      data.canPasskey ? h(KindNote, {}) : null,
    ]);
    if (id === "provider") {
      const provider = data.provider;
      if (provider === undefined) return null;
      return h("div", null, [
        note("p", "Which provider this is about, and whether this account signs in through it.", { className: "empty" },
          provider.linked ? `You can sign in here through ${provider.label}.`
            : `${provider.label} doesn't sign you in to this account yet.`),
        provider.only ? note("p", "While only the provider signs people in, nothing here can change it.",
          { className: "empty" }, "Only single sign-on signs in at the moment.")
          : h("div", { className: "account-row" }, provider.linked
            ? h(Button, { text: "Unlink", busy, onClick: actions.unlinkProvider,
              tip: "Your provider stops signing you in here, and the roles its groups gave end. Refused if it is your only way in." })
            : h(Button, { text: "Link my sign-in provider", quiet: false, busy, onClick: actions.linkProvider,
              tip: "You confirm it is you, then sign in at the provider once. After that, either way opens this account." })),
      ]);
    }
    return h(Fragment, null, [
      note("h2", "So you can spot a stranger: the browsers signed in as you. Sign out any you don't know.", {}, "Signed in"),
      h(Devices, {
      rows: data.sessions.map((item) => ({ id: item.id, label: item.label,
        detail: item.current ? null : h(Age, { at: item.lastSeen, clock }) })),
      action: "Sign out", all: "Sign out all others", empty: "Nowhere else.", busy,
      row: "So you can spot a stranger: a browser signed in as you, and when it was last used.",
      one: "Signs that browser out; it has to sign in again.",
      every: "Signs out everywhere but here.",
      onRemove: actions.endSession, onRemoveAll: actions.endOtherSessions }),
      note("h2", "Saves typing: devices not asked for a code at sign-in. They still need the password.", {}, "Skip the code"),
      h(Devices, {
      rows: data.devices.map((item) => ({ id: item.id, label: item.label,
        detail: ["added ", h(Age, { at: item.added, clock }), " ago"] })),
      action: "Forget", all: "Forget all", empty: "Every device is asked for a code.", busy,
      row: "So you know which devices skip the code, and since when.",
      one: "Asks this device for a code again at its next sign-in.",
      every: "Asks every device for a code again at their next sign-in.",
      onRemove: actions.forgetDevice, onRemoveAll: actions.forgetAllDevices }),
    ]);
  };

  const tiles = accountTiles(data, clock);
  // a missing second step takes the whole row; else the odd last one does, so that no hole is left
  const bare = tiles[0]?.id === "app" && tiles[0].tone === "warn";
  const wide = (at: number): boolean => bare ? at === 0 || (tiles.length % 2 === 0 && at === tiles.length - 1)
    : tiles.length % 2 === 1 && at === tiles.length - 1;
  return h("div", { className: "account" }, [
    h(PageHead, { title: "Account" }, [
      note("span", "Who is signed in here and what you may do; an owner sets your role.", { className: "account-who" },
        [h("strong", null, data.name),
          h(Chip, { tone: "plain", children: data.role === null ? "No access" : ROLE_NAMES[data.role] })]),
      h("span", { className: "spacer" }),
      h(Button, { text: "Sign out", tip: "Ends your sign-in in this browser, so nobody else here can act as you.", busy, onClick: actions.signOut }),
    ]),
    // stays in sight wherever on the page the button was
    h("div", { className: "account-problem" }, h(ErrorText, { of: problem,
      text: problem === null ? null : failureText(problem, "That didn't work.") })),
    h(Blocks, { kind: "pairs", choice: true, className: "account-tiles" }, tiles.flatMap((tile, at) => [
      h(Block, { key: tile.id, project: null, name: tile.name, tip: tile.tip, line: tile.line,
        ...(tile.tone === undefined ? {} : { tone: tile.tone as Tone }),
        look: open !== null && open !== tile.id ? "unchosen" : tile.tone === undefined && open !== tile.id ? "drained" : "full",
        // the word of the state, never the colour alone
        ...(tile.tone === undefined ? {} : { status: h("span", { role: "img", "aria-label": SIGN[tile.tone].word },
          SIGN[tile.tone].mark) }),
        className: wide(at) ? "account-tile account-tile--wide" : "account-tile",
        open: open === tile.id, onOpen: () => setOpen(open === tile.id ? null : tile.id) }),
      open !== tile.id ? null : h("section", { key: `${tile.id} open`, "aria-label": tile.name,
        className: "account-panel" }, panel(tile.id)),
    ])),
    data.synced === undefined ? null : h(SyncedWarning, { warning: data.synced.warning, keep: "Keep it",
      drop: "Remove it", busy, onKeep: actions.keepPasskey, onDrop: actions.dropPasskey }),
    note("section", "So times read right where you are. It changes only how they look, unless you are the first owner.",
      { className: "account-zone", "aria-label": "Time zone" },
      h(ZoneSelect, { label: "Show times in", value: data.timeZone, onChange: actions.timeZone })),
  ]);
}
