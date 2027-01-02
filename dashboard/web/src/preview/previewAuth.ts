// The preview's stand-in for the server behind the sign-in, setup and account screens: it moves
// through their steps with made-up data and keeps nothing. Any name, password and code work,
// unless the banner asks for one of the failures. The sign-in runs the app's own steps (session.ts)
// against made-up answers.
import { Fragment, h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { clientOver, RequestCore, type Client, type Transport } from "../api/client.ts";
import { StepUp, stepUpDoneMessage, type StepUpEnv } from "../auth/stepup.ts";
import type { CredentialSource } from "../auth/webauthn.ts";
import { ENDPOINTS, type ErrorCode, type JsonValue } from "../api/types.gen.ts";
import { SessionScreen, StepUpLayer, useSession } from "../app.ts";
import { SignInSession } from "../session.ts";
import { Account, type AccountActions, type AccountData } from "../views/account.ts";
import { Setup, type AppSecret, type SetupState } from "../views/auth.ts";
import { PlacesSetup } from "../views/placesSetup.ts";
import { signUp } from "../welcome/squeeze.ts";
import { WhatsNext, type WhatsNextProps } from "../views/whatsNext.ts";
import type { Failure } from "../views/forms.ts";
import type { Role } from "../views/types.ts";
import { FIXTURES } from "./fixtures.ts";

export const SIGN_IN_ANSWERS = [
  { id: "works", label: "It works" },
  { id: "wrong", label: "Wrong password" },
  { id: "wrong_code", label: "Wrong code" },
  { id: "locked", label: "Too many tries" },
  { id: "expired", label: "Code step took too long" },
  { id: "away", label: "Server away" },
  { id: "broken", label: "Server error" },
  { id: "no_second_factor", label: "No second step set up" },
  { id: "no_access", label: "No access yet" },
  { id: "passkey_synced", label: "The passkey is a synced one" },
  { id: "passkey_cancelled", label: "Passkey cancelled" },
  { id: "provider_failed", label: "Back from the sign-in service with an error" },
] as const;

export const SETUP_ANSWERS = [
  { id: "new", label: "First set-up" },
  { id: "reset", label: "New sign-in for someone" },
  { id: "wrong_code", label: "Wrong code" },
  { id: "dead", label: "Old or used link" },
  { id: "away", label: "Server away on Next" },
  { id: "offline", label: "Server away at first" },
  { id: "synced", label: "The passkey is a synced one" },
  { id: "cancelled", label: "Passkey cancelled" },
  { id: "lost", label: "Answer lost after the passkey" },
  { id: "next", label: "Done: what's next?" },
] as const;

export const ACCOUNT_ANSWERS = [
  { id: "works", label: "Changes work" },
  { id: "wrong", label: "Wrong password or code" },
  { id: "step_up", label: "Asks to confirm it's you" },
  { id: "step_up_wrong", label: "Confirm it: wrong password or code" },
  { id: "step_up_synced", label: "Confirm it: the passkey is a synced one" },
  { id: "step_up_blocked", label: "Confirm it: sign-in window blocked" },
  { id: "step_up_closed", label: "Confirm it: sign-in window closed" },
  { id: "step_up_other", label: "Confirm it: other account at the sign-in service" },
  { id: "step_up_not_fresh", label: "Confirm it: sign-in service didn't ask again" },
  { id: "step_up_none", label: "Confirm it: nothing can" },
  { id: "away", label: "Server away" },
  { id: "synced", label: "A new passkey is a synced one" },
  { id: "no_passkeys", label: "Browser without passkeys" },
] as const;

export type Answer = (typeof SIGN_IN_ANSWERS | typeof SETUP_ANSWERS | typeof ACCOUNT_ANSWERS)[number]["id"];

const APP: AppSecret = { qr: null, secret: "MADEUPKEYMADEUPKEYMADEUPKEY23456" };
const SYNCED = "This passkey is synced between your devices, so it counts only together with a code from your app.";
const CODES: readonly string[] = [
  "DEMO-AAAA-2345-CDEF", "DEMO-BBBB-6723-GHJK", "DEMO-CCCC-4567-MNPQ", "DEMO-DDDD-7234-RSTV",
  "DEMO-EEEE-3456-WXYZ", "DEMO-FFFF-5672-ABCD", "DEMO-GGGG-2367-EFGH", "DEMO-HHHH-4523-JKMN",
  "DEMO-JJJJ-6745-PQRS", "DEMO-KKKK-3672-TVWX",
];

function failure(answer: Answer): Failure | null {
  if (answer === "wrong") return { kind: "wrong" };
  if (answer === "locked") return { kind: "locked", minutes: 15 };
  if (answer === "away") return { kind: "away" };
  return null;
}

const reply = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const refuse = (status: number, code: ErrorCode, message: string, details: JsonValue = null): Response =>
  reply(status, { error: { code, message, details } });

/** Stands in for the browser's passkey prompt: a made-up passkey, or a cancelled one. */
function sampleAuthenticator(cancel: boolean): CredentialSource {
  const answer = async (): Promise<Credential> => {
    if (cancel) throw new DOMException("cancelled in the preview", "NotAllowedError");
    const bytes = new Uint8Array([1, 2, 3]).buffer;
    return {
      id: "AQID", rawId: bytes, type: "public-key", authenticatorAttachment: null,
      response: { clientDataJSON: bytes, authenticatorData: bytes, signature: bytes, userHandle: bytes },
      getClientExtensionResults: () => ({}),
    } as unknown as Credential;
  };
  return { create: answer, get: answer };
}

/** The server of the sign-in demo, as far as the chosen answer goes. */
function signInClient(answer: Answer): Client {
  let signedIn = false;
  const transport: Transport = {
    fetch: async (path) => {
      if (path === ENDPOINTS.me.path) {
        const user = signedIn ? { id: 1, role: answer === "no_access" ? null : "owner" } : null;
        return reply(200, { ...FIXTURES.me, user });
      }
      if (path === ENDPOINTS.auth_logout.path) {
        signedIn = false;
        return reply(200, FIXTURES.auth_logout);
      }
      if (path === ENDPOINTS.auth_login.path) {
        // what goes wrong with the code is only told at the second step
        if (answer === "wrong") return refuse(422, "validation", "name or password is wrong");
        if (answer === "locked") {
          return refuse(429, "rate_limited", "too many tries: try again in 15 minutes", { retry_after_s: 900 });
        }
        if (answer === "away") return refuse(503, "unavailable", "the database is unavailable");
        if (answer === "broken") return refuse(500, "internal", "internal error (logged on the server)");
        if (answer === "no_second_factor") {
          return refuse(403, "forbidden", "this account has no second sign-in step set up, so it can't sign in: "
            + "reset its sign-in on the server", { reason: "no_second_factor" });
        }
        return reply(200, FIXTURES.auth_login);
      }
      if (path === ENDPOINTS.auth_oidc_info.path) return reply(200, FIXTURES.auth_oidc_info);
      if (path === ENDPOINTS.auth_oidc_begin.path) return reply(200, FIXTURES.auth_oidc_begin);
      if (path === ENDPOINTS.auth_passkey_login_begin.path) return reply(200, FIXTURES.auth_passkey_login_begin);
      if (path === ENDPOINTS.auth_passkey_factor_begin.path) return reply(200, FIXTURES.auth_passkey_factor_begin);
      if (path === ENDPOINTS.auth_passkey_login_finish.path) {
        // a synced one still owes the app's code
        if (answer === "passkey_synced") return reply(200, FIXTURES.auth_login);
        signedIn = true;
        return reply(200, FIXTURES.auth_passkey_login_finish);
      }
      if (path === ENDPOINTS.auth_passkey_factor_finish.path) {
        signedIn = true;
        return reply(200, FIXTURES.auth_passkey_factor_finish);
      }
      if (path === ENDPOINTS.auth_factor.path) {
        if (answer === "wrong_code") return refuse(422, "validation", "that code is wrong");
        if (answer === "expired") {
          return refuse(401, "unauthenticated", "that took too long: sign in with name and password again");
        }
        signedIn = true;
        return reply(200, FIXTURES.auth_factor);
      }
      throw new Error(`preview sign-in: no answer for ${path}`);
    },
  };
  const core = new RequestCore(transport);
  return clientOver(core);
}

export function SignInDemo(props: { readonly answer: Answer;
  /** `noRole`: signed in, and nobody has given this person a role yet. */
  readonly onSignedIn: (noRole?: boolean) => void }) {
  // left in the middle of the set-up demo: this one is a plain sign-in
  useState(() => signUp(false));
  const [session] = useState(() => new SignInSession(signInClient(props.answer),
    { step: "password", error: null, busy: false }, {
      credentials: sampleAuthenticator(props.answer === "passkey_cancelled"),
      ...(props.answer === "provider_failed" ? { providerError: "oidc_provider" } : {}),
    }));
  const state = useSession(session);
  const inside = state.step === "signed_in";
  const noRole = state.step === "signed_in" && state.user.role === null;
  useEffect(() => {
    if (inside) props.onSignedIn(noRole);
  }, [inside]);
  useEffect(() => {
    void session.askProvider();
  }, []);
  // signed in, the app shows the dashboard at once, never a screen of the sign-in
  if (inside) return null;
  // the preview has no provider to go to: leaving for it is being signed in
  return h(SessionScreen, { session, state, leave: () => props.onSignedIn() });
}

export function SetupDemo(props: { readonly answer: Answer;
  /** Where the things offered at the end lead. */
  readonly next: WhatsNextProps }) {
  const [next, setNext] = useState(props.answer === "next");
  const [asked, setAsked] = useState(false);
  const name = props.answer === "reset" ? { name: "sam", reset: true } : { reset: false };
  const offer: SetupState = { step: "offer", ...name };
  const account: SetupState = { step: "account", ...name, passkey: true };
  const offline = (): SetupState => ({ step: "checking", error: { kind: "away" } });
  const [state, setState] = useState<SetupState>(props.answer === "dead" ? { step: "dead" }
    : props.answer === "offline" ? offline() : offer);
  const passkey = (): void => {
    if (state.step !== "offer") return;
    if (props.answer === "away") return setState({ ...state, error: { kind: "away" } });
    if (props.answer === "cancelled") {
      return setState({ ...state, error: { kind: "refused",
        message: "Nothing was done: the passkey request was cancelled or took too long.", calm: true } });
    }
    if (props.answer === "synced" || props.answer === "wrong_code") {
      return setState({ step: "app", app: APP, warning: SYNCED });
    }
    setState(props.answer === "lost" ? { step: "done", unsure: true } : { step: "done" });
  };
  if (next) {
    return h(WhatsNext, props.next);
  }
  if (asked) return h(PlacesSetup, { onDone: () => setNext(true) });
  return h(Setup, {
    state,
    onAccount: () => setState(props.answer === "away" && state.step === "account"
      ? { ...state, error: { kind: "away" } } : { step: "app", app: APP }),
    onPasskey: passkey,
    onChoose: (chosen) => setState(chosen ? offer : account),
    onCode: () => setState(props.answer === "wrong_code"
      ? { step: "app", app: APP, error: { kind: "wrong" } } : { step: "codes", codes: CODES }),
    onRetry: () => setState(offline()),
    onStartOver: () => setState(offer),
    onSignOut: () => setState(offer),
    // the real dashboard asks for a sign-in in between
    // only the first owner is asked; a reset link just leads in
    onDone: () => props.answer === "reset" ? setNext(true) : setAsked(true),
  });
}

const HOUR_MS = 3_600_000;

export function sampleAccount(role: Role | null, now: string, timeZone: string): AccountData {
  const ago = (hours: number): string => new Date(new Date(now).getTime() - hours * HOUR_MS).toISOString();
  return {
    name: role === "owner" ? "alex" : "sam",
    role,
    now,
    timeZone,
    hasPassword: true,
    appSince: ago(24 * 40),
    codesLeft: 9,
    sessions: [
      { id: 1, label: "Firefox on Linux", lastSeen: now, current: true },
      { id: 2, label: "Safari on iPhone", lastSeen: ago(3), current: false },
    ],
    devices: [{ id: 3, label: "Chrome on Windows", added: ago(50) }],
    provider: { label: "Authelia", linked: false, only: false },
    passkeys: [
      { ...FIXTURES.auth_passkey_register_finish.passkey, id: 4, label: "Security key", kind: "hardware",
        message: "A security key: it signs you in by itself.", created_at: ago(24 * 20), last_used_at: ago(30),
        pending_until: null, disabled_at: null, disabled_why: null },
      { ...FIXTURES.auth_passkey_register_finish.passkey, id: 5, label: "Phone", kind: "synced", message: SYNCED,
        created_at: ago(24 * 3), last_used_at: null, pending_until: null, disabled_at: null, disabled_why: null },
    ],
    canPasskey: true,
  };
}

/** A window that comes back by itself after a moment, as the chosen answer has it. */
function sampleStepUpEnv(answer: Answer): StepUpEnv {
  let message: ((data: unknown) => void) | null = null;
  let focus: (() => void) | null = null;
  const later = (run: () => void, ms: number): (() => void) => {
    const timer = setTimeout(run, ms);
    return () => clearTimeout(timer);
  };
  const error = answer === "step_up_other" ? "oidc_other_account"
    : answer === "step_up_not_fresh" ? "oidc_not_fresh" : "";
  return {
    openWindow: () => answer === "step_up_blocked" ? null : {
      go: () => {
        later(() => answer === "step_up_closed" ? focus?.() : message?.(stepUpDoneMessage(error)), 1200);
      },
      close: () => {},
    },
    leave: () => {},
    channel: () => ({
      post: () => {},
      listen: (listener) => {
        message = listener;
      },
      close: () => {
        message = null;
      },
    }),
    onFocus: (listener) => {
      focus = listener;
      return () => {
        focus = null;
      };
    },
    later,
    closeWindow: () => {},
  };
}

/** The step-up of the account demo: the app's own dialog against made-up answers. */
function sampleStepUp(answer: Answer): StepUp {
  const transport: Transport = {
    fetch: async (path) => {
      if (path === ENDPOINTS.me.path) return reply(200, { ...FIXTURES.me, user: { id: 1, role: "owner" } });
      if (path === ENDPOINTS.auth_oidc_info.path) return reply(200, FIXTURES.auth_oidc_info);
      if (path === ENDPOINTS.auth_stepup_oidc_begin.path) return reply(200, FIXTURES.auth_stepup_oidc_begin);
      if (path === ENDPOINTS.auth_stepup_passkey_begin.path) return reply(200, FIXTURES.auth_stepup_passkey_begin);
      if (path === ENDPOINTS.auth_stepup_passkey_finish.path) {
        return answer === "step_up_synced" ? refuse(422, "validation", "this passkey doesn't confirm it on its "
          + "own: use it together with your password or a code") : reply(200, FIXTURES.auth_stepup_passkey_finish);
      }
      if (path === ENDPOINTS.auth_stepup_factor.path) {
        return answer === "step_up_wrong" ? refuse(422, "validation", "password, code or passkey is wrong")
          : reply(200, FIXTURES.auth_stepup_factor);
      }
      throw new Error(`preview step-up: no answer for ${path}`);
    },
  };
  const core = new RequestCore(transport);
  return new StepUp(clientOver(core), 1,
    sampleAuthenticator(false), sampleStepUpEnv(answer), () => {}, () => {});
}

const STEP_UP_WAYS = { methods: ["passkey", "factor", "oidc"],
  factors: ["password", "totp", "recovery_code", "passkey_synced"] };

export function AccountDemo(props: { readonly answer: Answer; readonly role: Role | null; readonly now: string;
  readonly timeZone: string; readonly onSignOut: () => void; readonly onTimeZone: (zone: string) => void }) {
  const [data, setData] = useState(() => ({ ...sampleAccount(props.role, props.now, props.timeZone),
    ...(props.answer === "no_passkeys" ? { canPasskey: false } : {}) } as AccountData));
  const [stepUp] = useState(() => sampleStepUp(props.answer));
  useEffect(() => () => stepUp.close(), [stepUp]);
  const failed = failure(props.answer);
  /** Drops a part, which `exactOptionalPropertyTypes` won't let be set to nothing. */
  const drop = (part: "app" | "codes" | "problem" | "synced", next: Partial<AccountData> = {}): void =>
    setData((current) => {
      const rest: Record<string, unknown> = { ...current, ...next };
      delete rest[part];
      return rest as unknown as AccountData;
    });
  const change = (next: Partial<AccountData>): void => setData((current) => ({ ...current, ...next }));
  /** A change made with a button: with the server away it fails and says so. */
  const press = (done: () => void): void => {
    if (props.answer === "away") change({ problem: { kind: "away" } });
    else {
      drop("problem");
      done();
    }
  };
  /** A change the server may want a step-up for first. */
  const guarded = (done: () => void): void => {
    if (!props.answer.startsWith("step_up")) return done();
    const details = props.answer === "step_up_none" ? { methods: [], factors: [] } : STEP_UP_WAYS;
    void stepUp.confirm({ ok: false, code: "step_up_required", message: "confirm it's you", details })
      .then((confirmed) => {
        if (confirmed) done();
      });
  };
  const passkeys = (keep: (id: number) => boolean): AccountData["passkeys"] =>
    data.passkeys.filter((item) => keep(item.id));
  const addPasskey = (): void => {
    const synced = props.answer === "synced";
    const added = { ...FIXTURES.auth_passkey_register_finish.passkey, id: Math.max(0, ...data.passkeys.map(
      (item) => item.id)) + 1, label: "New passkey", kind: synced ? "synced" as const : "hardware" as const,
      message: synced ? SYNCED : "A security key: it signs you in by itself.", created_at: props.now,
      last_used_at: null, pending_until: synced ? props.now : null, disabled_at: null, disabled_why: null };
    change({ passkeys: [...data.passkeys, added], ...(synced ? { synced: { warning: SYNCED } } : {}) });
  };
  const waitingId = data.passkeys.find((item) => item.pending_until !== null)?.id;
  const actions: AccountActions = {
    addPasskey: () => press(() => guarded(addPasskey)),
    reviewPasskey: () => change({ synced: { warning: SYNCED } }),
    keepPasskey: () => press(() => drop("synced", { passkeys: data.passkeys.map((item) =>
      item.id === waitingId ? { ...item, pending_until: null } : item) })),
    dropPasskey: () => press(() => drop("synced", { passkeys: passkeys((id) => id !== waitingId) })),
    renamePasskey: (renamed, label) => press(() => change({ passkeys: data.passkeys.map((item) =>
      item.id === renamed ? { ...item, label } : item) })),
    removePasskey: (removed) => press(() => guarded(() => change({ passkeys: passkeys((id) => id !== removed) }))),
    changePassword: () => guarded(() => change({ password: failed ?? { kind: "changed" } })),
    replaceApp: () => press(() => guarded(() => change({ app: { step: "adding", app: APP } }))),
    confirmApp: () => {
      if (failed === null) change({ app: { step: "done" }, appSince: props.now });
      else change({ app: { step: "adding", app: APP, error: failed } });
    },
    cancelApp: () => drop("app"),
    newCodes: () => press(() => guarded(() => change({ codes: { step: "saving", codes: CODES, set_id: "demo" } }))),
    codesSaved: () => {
      if (failed === null) change({ codes: { step: "done" }, codesLeft: CODES.length });
      else change({ codes: { step: "saving", codes: CODES, set_id: "demo", error: failed } });
    },
    cancelCodes: () => drop("codes"),
    signOut: () => press(props.onSignOut),
    endSession: (id) => press(() => change({ sessions: data.sessions.filter((item) => item.id !== id) })),
    endOtherSessions: () => press(() => change({ sessions: data.sessions.filter((item) => item.current) })),
    forgetDevice: (id) => press(() => change({ devices: data.devices.filter((item) => item.id !== id) })),
    forgetAllDevices: () => press(() => change({ devices: [] })),
    linkProvider: () => guarded(() => change({ provider: { label: "Authelia", linked: true, only: false } })),
    unlinkProvider: () => guarded(() => change({ provider: { label: "Authelia", linked: false, only: false } })),
    timeZone: (zone) => press(() => {
      change({ timeZone: zone });
      props.onTimeZone(zone);
    }),
  };
  return h(Fragment, null, [h(Account, { data, actions }), h(StepUpLayer, { stepUp, name: data.name })]);
}
