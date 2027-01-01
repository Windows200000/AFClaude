// Settings, Sign-in (D-622; docs/dashboard_design/19_signin_options.md): which ways may sign in, the provider, and
// which of its groups gets which role. Owners only. No cards (D-577); a choice is a filled button (S2). The client
// secret is typed, never shown.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { SwitchHeading } from "../components/switchHeading.ts";
import { Warning } from "../components/dialog.ts";
import { say, kw } from "../glossary.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { Button } from "./forms.ts";
import { PageHead } from "./shapes.ts";
import { changes, reopens, ssoHeld, unnamed, type Change, type Draft, type GroupRow, type RoleName, type SignInSettings,
  type Ways } from "./signinModel.ts";

export interface SignInData extends SignInSettings {
  readonly secretSet: boolean;
  /** Why this session can't switch single sign-on only on; null: it can. */
  readonly blocked: string | null;
  /** Accounts that would have no way in with it. */
  readonly lost: number;
  readonly redirectUri: string;
  readonly projects: readonly string[];
  /** The last test of the address; null: none yet. */
  readonly tested: { readonly ok: boolean; readonly problem: string | null } | null;
  /** What the last save was refused for. */
  readonly refused: string | null;
}

export interface SignInActions {
  save(change: Change): void;
  test(issuer: string): void;
}

const ROLES: readonly (readonly [RoleName, string])[] = [
  ["viewer", "Viewer"], ["editor", "Editor"], ["manager", "Manager"], ["owner", "Owner"],
];

function Choice(props: { readonly label: string; readonly tip: Text; readonly on: boolean;
  readonly disabled?: boolean; readonly onClick: () => void }) {
  return h(Tooltip, { text: props.tip, control: true, children: h("button", { type: "button", className: "chip flow",
    "aria-pressed": props.on ? "true" : "false", disabled: props.disabled === true, onClick: props.onClick },
  props.label) });
}

const choices = (label: string, children: unknown[]) =>
  h("div", { className: "chips", role: "group", "data-one": true, "aria-label": label }, children as never);

function Field(props: { readonly label: string; readonly tip: Text; readonly value: string; readonly type?: string;
  readonly hint?: string; readonly max: number; readonly onInput: (value: string) => void }) {
  return note("label", props.tip, { className: "entry" }, [
    props.label,
    h("input", { type: props.type ?? "text", value: props.value, maxLength: props.max, placeholder: props.hint,
      autocomplete: props.type === "password" ? "new-password" : "off", autocapitalize: "none", spellcheck: false,
      onInput: (event: Event) => props.onInput((event.target as HTMLInputElement).value) }),
  ]);
}

function Pick(props: { readonly label: string; readonly tip: Text; readonly value: string; readonly disabled?: boolean;
  readonly options: readonly (readonly [string, string])[]; readonly onPick: (value: string) => void }) {
  return note("label", props.tip, { className: "entry" }, [
    props.label,
    h("select", { disabled: props.disabled === true,
      onChange: (event: Event) => props.onPick((event.target as HTMLSelectElement).value) },
    props.options.map(([value, text]) => h("option", { key: value, value, selected: value === props.value }, text))),
  ]);
}

const section = (title: string, tip: Text, children: unknown[], head?: unknown) =>
  h("section", { className: "si-part" }, [(head ?? note("h2", tip, {}, title)) as never, ...children as never[]]);

export function SignInPage(props: { readonly data: SignInData; readonly actions: SignInActions }) {
  const { data, actions } = props;
  const [draft, setDraft] = useState<Draft>(() => ({ ways: data.ways, enabled: data.enabled, issuer: data.issuer,
    clientId: data.clientId, scopes: data.scopes, groupsClaim: data.groupsClaim, groups: data.groups, secret: "" }));
  const set = (part: Partial<Draft>): void => setDraft((now) => ({ ...now, ...part }));
  const row = (at: number, part: Partial<GroupRow>): void =>
    set({ groups: draft.groups.map((item, index) => index === at ? { ...item, ...part } : item) });
  const [warning, setWarning] = useState(false);
  const held = ssoHeld(data, draft, data.blocked);
  const change = changes(data, draft);
  const unsaved = Object.keys(change).length > 0;
  const nameless = unnamed(draft);
  const way = (value: Ways, label: string, tip: Text) => h(Choice, { key: value, label, tip, on: draft.ways === value,
    disabled: value === "sso" && held !== null && draft.ways !== "sso", onClick: () => set({ ways: value }) });
  return h("div", { className: "si" }, [
    h(PageHead, { title: "Sign-in", tip: "So only the right people get in, the way you want them to." }),
    section("Ways to sign in", "How people may sign in here.", [
      choices("Ways to sign in", [
        way("all", "Every way", say`Name and password, a ${kw("passkey", "passkey")} or your provider: whichever an account has.`),
        way("sso", "Single sign-on only", "Only your provider signs people in. Passwords and passkeys stop working, and everyone else is signed out."),
      ]),
      held !== null && data.ways !== "sso"
        ? note("p", "What has to happen before this can be chosen.", { className: "si-why" }, held) : null,
      draft.ways === "sso" && data.ways !== "sso" && data.lost > 0
        ? note("p", "Accounts that have never signed in through the provider.", { className: "si-why si-warn" },
          `${data.lost} ${data.lost === 1 ? "account loses its" : "accounts lose their"} way in.`) : null,
      draft.ways === "sso"
        ? note("p", "Should the provider break: this command on the server opens every way again.", { className: "si-why" },
          ["On the server: ", h("code", null, "afclaude admin sso-only off")]) : null,
    ]),
    section("Provider", "Your OpenID Connect provider, for example Authelia or Authentik.", [
      h(Field, { label: "Address", tip: "The provider's issuer address, starting with https://.", value: draft.issuer,
        max: 500, onInput: (issuer) => set({ issuer }) }),
      h(Field, { label: "Client id", tip: "The id the provider gave AFClaude.", value: draft.clientId, max: 200,
        onInput: (clientId) => set({ clientId }) }),
      h(Field, { label: "Client secret", tip: "The secret the provider gave AFClaude. It is stored encrypted and never shown again.",
        type: "password", value: draft.secret, max: 500,
        hint: data.secretSet ? "set: type to replace" : "not set", onInput: (secret) => set({ secret }) }),
      h(Field, { label: "Scopes", tip: "What is asked of the provider at sign-in, separated by spaces. openid has to be in it.",
        value: draft.scopes, max: 500, onInput: (scopes) => set({ scopes }) }),
      h(Field, { label: "Groups claim", tip: "The name under which your provider sends a person's groups.",
        value: draft.groupsClaim, max: 100, onInput: (groupsClaim) => set({ groupsClaim }) }),
      note("p", "Enter this at the provider as the address it may send people back to.", { className: "si-why" },
        ["Register there: ", h("code", null, data.redirectUri)]),
      h("div", { className: "si-row" }, [
        h(Button, { text: "Test connection", tip: "Asks the provider at this address who it is. Nothing is saved; only a real sign-in proves the secret.",
          onClick: () => actions.test(draft.issuer.trim()) }),
        data.tested === null ? null : note("span", "What the test of the address found.",
          { className: `chip chip--${data.tested.ok ? "ok" : "error"}`, role: "status" },
          data.tested.ok ? "Answers" : data.tested.problem ?? "Refused"),
      ]),
    ], h(SwitchHeading, { as: "h2", name: "Provider", on: draft.enabled, onSet: (enabled) => set({ enabled }),
      tip: "So people can sign in through your own provider, such as Authelia or Authentik. Off: nobody does, and roles from its groups end." })),
    section("Who gets what", "Which of the provider's groups gets which role. Applied at each sign-in; a person in no listed group gets nothing.", [
      ...draft.groups.map((item, at) => h("div", { key: at, className: "si-group" }, [
        h(Field, { label: "Group", tip: "The group's name exactly as the provider sends it.", value: item.group, max: 200,
          onInput: (group) => row(at, { group }) }),
        h(Pick, { label: "Role", tip: "Viewer sees, editor also writes, manager also lets people in and starts work at once. Owner may do everything.",
          value: item.role, options: ROLES, onPick: (role) => row(at, { role: role as RoleName,
            ...(role === "owner" ? { project: "" } : {}) }) }),
        h(Pick, { label: "Where", tip: "Every project, also ones added later, or a single one.", value: item.project,
          disabled: item.role === "owner", options: [["", "All projects"], ...data.projects.map((name) => [name, name] as const)],
          onPick: (project) => row(at, { project }) }),
        h(Button, { text: "Remove", label: `Remove the row of ${item.group === "" ? "no group" : item.group}`,
          tip: "Takes this row out. It counts when saved.",
          onClick: () => set({ groups: draft.groups.filter((_item, index) => index !== at) }) }),
      ])),
      h(Button, { text: "Add a group", tip: "A new row for one of your provider's groups.",
        onClick: () => set({ groups: [...draft.groups, { group: "", role: "viewer", project: "" }] }) }),
    ]),
    reopens(data, draft) ? note("p", "These changes haven't been signed in with, so they can't be the only way in yet.",
      { className: "si-why si-warn", role: "status" },
      "Saving this allows every way of signing in again, passwords too. Sign in through the provider, then switch single sign-on only back on.") : null,
    nameless && unsaved ? note("p", "A role needs the group it is for.", { className: "si-why si-warn", role: "status" },
      "Name the group of each row, or remove the row.") : null,
    data.refused === null ? null : h("p", { className: "si-why si-warn", role: "alert" }, data.refused),
    h("div", { className: "si-row si-save" }, [
      h(Button, { text: unsaved ? "Save" : "Saved", quiet: !unsaved, spot: "signin-save",
        tip: "Saves what you changed. You are asked to confirm it is you.",
        onClick: () => {
          if (!unsaved || nameless) return;
          // the press that makes "only the provider" real warns first, in red
          if (change.sign_in_ways === "sso") setWarning(true);
          else actions.save(change);
        } }),
    ]),
    !warning ? null : h(Warning, { title: "Only your provider from now on?",
      keep: { label: "Keep every way", tip: "Closes this. Nothing is saved, and your choices stay as they are." },
      go: [{ label: "Yes, provider only", tip: "Saves. You are asked to confirm it is you.",
        onPress: () => actions.save(change) }],
      onClose: () => setWarning(false), children: [
        h("p", { key: "what" }, "Passwords and passkeys stop working, and everyone else is signed out."),
        data.lost === 0 ? null : h("p", { key: "lost" },
          `${data.lost} ${data.lost === 1 ? "account loses its" : "accounts lose their"} way in.`),
        h("p", { key: "broken" }, ["If the provider breaks, nobody gets in until someone runs this on the server: ",
          h("code", null, "afclaude admin sso-only off")]),
      ] }),
  ]);
}
