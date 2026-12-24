// The preview's stand-in for the server behind the sign-in, setup and account screens: it moves
// through their steps with made-up data and keeps nothing. Any name, password and code work,
// unless the banner asks for one of the failures. The sign-in runs the app's own steps (session.ts)
// against made-up answers.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { clientFromCore, RequestCore, type Client, type Transport } from "../api/client.ts";
import { ENDPOINTS, type ErrorCode, type JsonValue } from "../api/types.gen.ts";
import { SessionScreen, useSession } from "../app.ts";
import { SignInSession } from "../session.ts";
import { Account, type AccountActions, type AccountData } from "../views/account.ts";
import { Setup, type AppSecret, type SetupState } from "../views/auth.ts";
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
] as const;

export const SETUP_ANSWERS = [
  { id: "new", label: "First set-up" },
  { id: "reset", label: "New sign-in for someone" },
  { id: "wrong_code", label: "Wrong code" },
  { id: "dead", label: "Old or used link" },
  { id: "away", label: "Server away on Next" },
  { id: "offline", label: "Server away at first" },
] as const;

export const ACCOUNT_ANSWERS = [
  { id: "works", label: "Changes work" },
  { id: "wrong", label: "Wrong password or code" },
  { id: "step_up", label: "Asks to confirm it's you" },
  { id: "away", label: "Server away" },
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
  return { api: clientFromCore(core), setCsrfToken: (token) => core.setCsrfToken(token) };
}

export function SignInDemo(props: { readonly answer: Answer; readonly onSignedIn: () => void }) {
  const [session] = useState(() => new SignInSession(signInClient(props.answer),
    { step: "password", error: null, busy: false }));
  const state = useSession(session);
  const inside = state.step === "signed_in" && state.user.role !== null;
  useEffect(() => {
    if (inside) props.onSignedIn();
  }, [inside]);
  return h(SessionScreen, { session, state });
}

export function SetupDemo(props: { readonly answer: Answer; readonly onDone: () => void }) {
  const account: SetupState = props.answer === "reset"
    ? { step: "account", name: "sam", reset: true } : { step: "account", reset: false };
  const offline = (): SetupState => ({ step: "checking", error: { kind: "away" } });
  const [state, setState] = useState<SetupState>(props.answer === "dead" ? { step: "dead" }
    : props.answer === "offline" ? offline() : account);
  return h(Setup, {
    state,
    onAccount: () => setState(props.answer === "away" && state.step === "account"
      ? { ...state, error: { kind: "away" } } : { step: "app", app: APP }),
    onCode: () => setState(props.answer === "wrong_code"
      ? { step: "app", app: APP, error: { kind: "wrong" } } : { step: "codes", codes: CODES }),
    onPasskey: () => setState({ step: "app", app: APP, warning: SYNCED }),
    onChoose: () => setState(account),
    onRetry: () => setState(offline()),
    onStartOver: () => setState(account),
    onSignOut: () => setState(account),
    onDone: props.onDone,
  });
}

const HOUR_MS = 3_600_000;

export function sampleAccount(role: Role, now: string, timeZone: string): AccountData {
  const ago = (hours: number): string => new Date(new Date(now).getTime() - hours * HOUR_MS).toISOString();
  return {
    name: role === "owner" ? "alex" : "sam",
    role,
    now,
    timeZone,
    appSince: ago(24 * 40),
    codesLeft: 9,
    sessions: [
      { id: 1, label: "Firefox on Linux", lastSeen: now, current: true },
      { id: 2, label: "Safari on iPhone", lastSeen: ago(3), current: false },
    ],
    devices: [{ id: 3, label: "Chrome on Windows", added: ago(50) }],
  };
}

export function AccountDemo(props: { readonly answer: Answer; readonly role: Role; readonly now: string;
  readonly timeZone: string; readonly onSignOut: () => void; readonly onTimeZone: (zone: string) => void }) {
  const [data, setData] = useState(() => sampleAccount(props.role, props.now, props.timeZone));
  const [waiting, setWaiting] = useState<{ readonly then: () => void } | null>(null);
  const failed = failure(props.answer);
  /** Drops a part, which `exactOptionalPropertyTypes` won't let be set to nothing. */
  const drop = (part: "app" | "codes" | "problem" | "stepUp", next: Partial<AccountData> = {}): void =>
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
  /** A change the server may want password and code for first. */
  const guarded = (done: () => void): void => {
    if (props.answer !== "step_up") return done();
    setWaiting({ then: done });
    change({ stepUp: {} });
  };
  const actions: AccountActions = {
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
    stepUp: () => {
      drop("stepUp");
      waiting?.then();
      setWaiting(null);
    },
    cancelStepUp: () => {
      drop("stepUp");
      setWaiting(null);
    },
    signOut: () => press(props.onSignOut),
    endSession: (id) => press(() => change({ sessions: data.sessions.filter((item) => item.id !== id) })),
    endOtherSessions: () => press(() => change({ sessions: data.sessions.filter((item) => item.current) })),
    forgetDevice: (id) => press(() => change({ devices: data.devices.filter((item) => item.id !== id) })),
    forgetAllDevices: () => press(() => change({ devices: [] })),
    timeZone: (zone) => press(() => {
      change({ timeZone: zone });
      props.onTimeZone(zone);
    }),
  };
  return h(Account, { data, actions });
}
