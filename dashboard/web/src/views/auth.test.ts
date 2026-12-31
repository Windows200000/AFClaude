// The sign-in, setup and account screens (docs/phase6a_plan.md §3.4, §3.5): every state renders,
// password managers and screen readers get what they need, and nothing typed is kept anywhere.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { AccountDemo, sampleAccount, SetupDemo, SignInDemo } from "../preview/previewAuth.ts";
import type { NavigationEnv } from "../router.ts";
import { PreviewApp } from "../preview/previewApp.ts";
import { Account, type AccountActions, type AccountData } from "./account.ts";
import { NoAccess, RecoveryCodes, SecondStep, Setup, SignIn, TimeZonePopup, zones, type SetupState }
  from "./auth.ts";
import { APP_CODE_PATTERN, RECOVERY_CODE_PATTERN, type Failure } from "./forms.ts";

const nothing = (): void => {};
const NOW = "2027-03-17T15:40:00+01:00";
const FAILURES: readonly Failure[] = [{ kind: "wrong" }, { kind: "locked", minutes: 15 }, { kind: "expired" },
  { kind: "away" }, { kind: "error" }];

const signIn = (error: Failure | null = null): string => render(h(SignIn, { error, onSignIn: nothing }));
const second = (props: { error?: Failure; remember_days?: number; second_factors?: readonly ("totp" | "recovery_code")[] }
  = {}): string => render(h(SecondStep, { second_factors: ["totp", "recovery_code"], remember_days: 7, onCode: nothing,
  onStartOver: nothing, ...props }));
const setup = (state: SetupState): string =>
  render(h(Setup, { state, onAccount: nothing, onPasskey: nothing, onChoose: nothing, onCode: nothing, onRetry: nothing, onStartOver: nothing,
    onSignOut: nothing, onDone: nothing }));
const APP = { qr: null, secret: "ABCDEFGHJKMN" };
const SETUP_STATES: readonly SetupState[] = [{ step: "checking" }, { step: "dead" }, { step: "dead", expired: true },
  { step: "closed", link: true }, { step: "closed", link: false }, { step: "no_link" }, { step: "signed_in" },
  { step: "account", reset: false }, { step: "account", name: "sam", reset: true }, { step: "app", app: APP },
  { step: "codes", codes: ["AAAA-BBBB-CCCC-DDDD"] }];
const ACTIONS: AccountActions = { changePassword: nothing, replaceApp: nothing, confirmApp: nothing, cancelApp: nothing,
  newCodes: nothing, codesSaved: nothing, cancelCodes: nothing,
  signOut: nothing, endSession: nothing, endOtherSessions: nothing, forgetDevice: nothing, forgetAllDevices: nothing,
  linkProvider: nothing, unlinkProvider: nothing,
  addPasskey: nothing, reviewPasskey: nothing, keepPasskey: nothing, dropPasskey: nothing, renamePasskey: nothing,
  removePasskey: nothing, timeZone: nothing };
/** The page with each of its tiles open in turn, joined. */
const account = (more: Partial<AccountData> = {}): string =>
  (["password", "app", "codes", "passkeys", "devices"] as const).map((open) => render(h(Account,
    { data: { ...sampleAccount("owner", NOW, "Europe/Berlin"), ...more }, actions: ACTIONS, open }))).join("");

/** The attributes of every input, in document order. */
const inputs = (html: string): Record<string, string>[] => [...html.matchAll(/<input([^>]*)>/g)].map((match) =>
  Object.fromEntries([...(match[1] ?? "").matchAll(/([\w-]+)(?:="([^"]*)")?/g)]
    .map((pair) => [(pair[1] ?? "").toLowerCase(), pair[2] ?? ""])));
const fields = (html: string): [string | undefined, string | undefined, string | undefined][] =>
  inputs(html).filter((input) => input["type"] !== "hidden")
    .map((input) => [input["name"], input["type"], input["autocomplete"]]);
/** What the tab key walks through: the fields and buttons as they stand in the page. */
const tabOrder = (html: string): string[] =>
  [...html.replace(/<span class="press-text">([^<]*)<\/span>/g, "$1").matchAll(/<(input|button|select)\b([^>]*)>([^<]*)/g)]
    .filter((match) => !/tabindex="-1"|type="hidden"/.test(match[2] ?? ""))
    .map((match) => match[1] === "button" ? (match[3] ?? "") : /name="([^"]*)"/.exec(match[2] ?? "")?.[1] ?? "");

test("sign-in: fields a password manager fills, in tab order, in a form that never uses the address", () => {
  const html = signIn();
  assert.deepEqual(fields(html), [["username", "text", "username"], ["password", "password", "current-password"]]);
  assert.deepEqual(tabOrder(html), ["username", "password", "Sign in"]);
  assert.ok(html.includes('method="post"'));
  assert.ok(!html.includes('role="alert"'));
  for (const id of inputs(html).map((input) => input["id"])) assert.ok(html.includes(`for="${id}"`));
});

test("sign-in: each failure is said, and a wrong one never says which part", () => {
  assert.ok(signIn({ kind: "wrong" }).includes('role="alert">Name or password is wrong.<'));
  assert.ok(signIn({ kind: "locked", minutes: 15 }).includes("Try again in 15 minutes."));
  assert.ok(signIn({ kind: "locked", minutes: 1 }).includes("Try again in 1 minute."));
  assert.ok(signIn({ kind: "locked", minutes: 180 }).includes("Try again in 3 hours."));
  assert.ok(signIn({ kind: "locked" }).includes("Try again later."));
  assert.ok(signIn({ kind: "error" }).includes("Something went wrong."));
  assert.ok(signIn({ kind: "away" }).includes("Can&#39;t reach AFClaude") || signIn({ kind: "away" })
    .includes("Can't reach AFClaude"));
  assert.equal(new Set(FAILURES.map((error) => signIn(error))).size, FAILURES.length);
});

test("second step: a one-time code or a recovery code, and remembering the device unless that is off", () => {
  const html = second();
  assert.deepEqual(fields(html), [["code", "text", "one-time-code"]]);
  assert.equal(inputs(html)[0]?.["inputmode"], "numeric");
  assert.ok(html.includes("Skip the code here for 7 days"));
  assert.deepEqual(tabOrder(html), ["code", "Skip the code here for 7 days", "Continue", "Use a recovery code", "Start over"]);
  assert.ok(!second({ remember_days: 0 }).includes('name="remember"'));
  // only the codes the server says are owed are offered
  const app = second({ second_factors: ["totp"] });
  assert.ok(!app.includes("recovery code"));
  assert.deepEqual(tabOrder(app), ["code", "Skip the code here for 7 days", "Continue", "Start over"]);
  const recovery = second({ second_factors: ["recovery_code"] });
  assert.deepEqual(fields(recovery), [["code", "text", "off"]]);
  assert.ok(!recovery.includes("authenticator"));
  for (const error of FAILURES) assert.ok(second({ error }).includes('role="alert"'), error.kind);
});

const maxLengths = (html: string): (string | undefined)[] =>
  inputs(html).filter((input) => input["type"] !== "hidden" && input["name"] !== "zone" && input["readonly"] === undefined)
    .map((input) => input["maxlength"]);

test("every field stops at what the server takes", () => {
  assert.deepEqual(maxLengths(signIn()), ["64", "512"]);
  assert.deepEqual(maxLengths(second()), ["64"]);
  assert.deepEqual(maxLengths(second({ second_factors: ["recovery_code"] })), ["64"]);
  assert.deepEqual(maxLengths(setup({ step: "account", reset: false })), ["64", "512"]);
  // a new password over the server's 128 is refused with its sentence, never cut short here
  assert.deepEqual(maxLengths(account()), ["512", "512"]);
});

test("the code fields take only what the server can accept", () => {
  // the browser compiles `pattern` with the v flag and matches the whole value
  const fits = (pattern: string, value: string): boolean => new RegExp(`^(?:${pattern})$`, "v").test(value);
  for (const code of ["123456", "123 456", " 123456 ", "1 2 3 4 5 6"]) assert.ok(fits(APP_CODE_PATTERN, code), code);
  for (const code of ["1234567", "12345", "      ", "12345a", "123-456"]) {
    assert.ok(!fits(APP_CODE_PATTERN, code), code);
  }
  for (const code of ["ABCD-EFGH-2345-6723", "abcdefgh23456723", " abcd efgh 2345 6723 ", "AB0D-1FGH-2345-6723"]) {
    assert.ok(fits(RECOVERY_CODE_PATTERN, code), code);
  }
  for (const code of ["ABCD-EFGH-2345", "ABCD-EFGH-2345-67234", "ABCD_EFGH_2345_6723", "ABCD-EFGH-2345-672!",
    "8BCD-EFGH-2345-6723", "----------------"]) {
    assert.ok(!fits(RECOVERY_CODE_PATTERN, code), code);
  }
});

test("setup: every step renders, a used or old link offers no form", () => {
  for (const state of SETUP_STATES) assert.ok(/<h1[ >]/.test(setup(state)), state.step);
  const dead = setup({ step: "dead" });
  assert.ok(dead.includes("no longer works") && !dead.includes("<input"));
  const first = setup({ step: "account", reset: false });
  assert.deepEqual(fields(first), [["username", "text", "username"], ["password", "password", "new-password"]]);
  assert.equal(inputs(first)[1]?.["minlength"], "12");
  assert.deepEqual(tabOrder(first), ["username", "password", "Show password", "Next"]);
  const reset = setup({ step: "account", name: "sam", reset: true });
  assert.ok(reset.includes("New sign-in") && inputs(reset)[0]?.["readonly"] !== undefined);
  assert.ok(setup({ step: "account", reset: false, error: { kind: "refused", message: "Too common." } })
    .includes('role="alert">Too common.<'));
  assert.ok(setup({ step: "account", reset: false, error: { kind: "away" } }).includes('role="alert"'));
  const app = setup({ step: "app", app: APP });
  assert.ok(app.includes("ABCD EFGH JKMN") && app.includes('aria-label="QR code"'));
  assert.deepEqual(fields(app), [["code", "text", "one-time-code"]]);
  assert.ok(setup({ step: "app", app: { ...APP, qr: "data:image/png;base64,AAAA" } }).includes('alt="QR code"'));
});

test("recovery codes: all listed, and going on needs the saved tick", () => {
  const html = render(h(RecoveryCodes, { codes: ["AAAA", "BBBB"], onDone: nothing }));
  assert.ok(html.includes("AAAA") && html.includes("BBBB") && html.includes("I saved them"));
  assert.ok(/<button[^>]*disabled[^>]*>(<span class="press-text">)?Done</.test(html));
});

test("account: every part, its failures, and the devices' buttons named", () => {
  const html = account();
  assert.deepEqual(fields(html), [["username", "text", "username"], ["current", "password", "current-password"],
    ["password", "password", "new-password"]]);
  // closed tiles hold no field and no list: one form at a time
  const shut = render(h(Account, { data: sampleAccount("owner", NOW, "Europe/Berlin"), actions: ACTIONS }));
  assert.deepEqual(fields(shut), []);
  assert.ok(!shut.includes("Safari on iPhone") && shut.includes("2 signed in"));
  // a missing second step is the first tile, the whole row
  const bare = render(h(Account, { data: { ...sampleAccount("owner", NOW, "Europe/Berlin"), appSince: null },
    actions: ACTIONS }));
  assert.ok(/account-tile--wide/.test(bare) && bare.indexOf("Second step") < bare.indexOf("Password"));
  for (const text of ["Owner", "Sign out", "Replace", "9 codes left", "This browser", 'aria-label="Sign out Safari on iPhone"',
    'aria-label="Forget Chrome on Windows"', "added ", "Sign out all others", "Forget all", "Europe/Berlin"]) {
    assert.ok(html.includes(text), `missing: ${text}`);
  }
  assert.ok(account({ password: { kind: "changed" } }).includes("Password changed."));
  assert.ok(account({ password: { kind: "wrong" } }).includes("The current password is wrong."));
  assert.ok(account({ password: { kind: "refused", message: "Too common a password." } })
    .includes("Too common a password."));
  assert.ok(account({ password: { kind: "locked", minutes: 4 } }).includes("4 minutes"));
  assert.ok(account({ app: { step: "adding", app: APP, error: { kind: "wrong" } } }).includes("That code is wrong."));
  assert.ok(account({ app: { step: "failed", error: { kind: "expired" } } }).includes('role="alert"'));
  assert.ok(account({ app: { step: "done" } }).includes("New app in use."));
  const saving = account({ codes: { step: "saving", codes: ["AAAA"], set_id: "a" } });
  assert.ok(saving.includes("I saved them") && saving.includes("old codes work until"));
  assert.ok(account({ codes: { step: "failed", error: { kind: "expired" } } }).includes('role="alert"'));
  const alone = account({ sessions: [{ id: 1, label: "Here", lastSeen: NOW, current: true }], devices: [] });
  assert.ok(alone.includes("Every device is asked for a code.") && !alone.includes("Sign out all others"));
});

test("no access yet says what is missing; the zone popup offers the browser's zone first", () => {
  assert.ok(render(h(NoAccess, { onSignOut: nothing })).includes("An owner has to give you access."));
  assert.ok(render(h(NoAccess, { error: { kind: "away" }, onSignOut: nothing })).includes('role="alert"'));
  const popup = (movesRunHours: boolean, browser = "America/Lima"): string => render(h(TimeZonePopup,
    { browser, current: "Europe/Berlin", movesRunHours, onSave: nothing, onKeep: nothing }));
  assert.ok(/<option[^>]*selected[^>]*>America\/Lima</.test(popup(false)));
  assert.ok(popup(false).includes("Keep Europe/Berlin") && !popup(false).includes("run hours"));
  assert.ok(popup(true).includes("run hours"));
  assert.ok(!popup(false, "Europe/Berlin").includes("Keep "));
  assert.ok(zones("UTC", "Europe/Berlin").includes("UTC"));
});

test("the preview shows each screen by its address", () => {
  const at = (path: string): string => {
    const env: NavigationEnv = { pathname: () => path, pushState: nothing, replaceState: nothing,
      onPopState: () => nothing };
    return render(h(PreviewApp, { env }));
  };
  assert.ok(at("/login").includes(">Sign in</h1>") && !at("/login").includes("topbar"));
  assert.ok(at("/setup").includes("Save a passkey"));
  assert.ok(at("/account").includes("Recovery codes") && at("/account").includes("topbar"));
  const demo = (node: VNode<never>): string => render(node);
  assert.ok(demo(h(SignInDemo, { answer: "works", onSignedIn: nothing }) as VNode<never>).includes("Sign in"));
  assert.ok(demo(h(SetupDemo, { answer: "dead", next: { onProject: nothing, onSettings: nothing, onColors: nothing, onSkip: nothing } }) as VNode<never>).includes("no longer works"));
  assert.ok(demo(h(AccountDemo, { answer: "works", role: "editor", now: NOW, timeZone: "Europe/Berlin",
    onSignOut: nothing, onTimeZone: nothing }) as VNode<never>).includes("Editor"));
});

test("nothing typed or handed out is kept: no web storage, cookie, log or address anywhere", () => {
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  const files = readdirSync(root, { recursive: true, encoding: "utf8" })
    // theme.ts keeps the chosen look and nothing else (D-443, theme.test.ts); the preview's file test keeps
    // the tester's own notes over a reload (which chooser opened: nothing secret, no file names)
    .filter((name) => name.endsWith(".ts") && !name.endsWith(".test.ts") && name !== "theme.ts"
      && name !== join("preview", "fileTest.ts"));
  assert.ok(files.includes(join("views", "auth.ts")));
  for (const name of files) {
    const source = readFileSync(join(root, name), "utf8");
    assert.ok(!/\b(localStorage|sessionStorage|indexedDB|document\.cookie|console\.)/.test(source), name);
  }
});

test("single sign-on only offers the provider's button alone (D-622)", () => {
  const html = render(h(SignIn, { onSignIn: () => {}, onPasskey: () => {}, providerOnly: true,
    provider: { label: "Acme", onClick: () => {} } }));
  assert.ok(html.includes("Sign in with Acme"));
  assert.ok(!html.includes("Password"));
  assert.ok(!html.includes("with a passkey"));
});
