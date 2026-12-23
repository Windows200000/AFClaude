// The preview's stand-in for the server behind the sign-in, setup and account screens: it moves
// through their steps with made-up data and keeps nothing. Any name, password and code work,
// unless the banner asks for one of the failures.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Account, type AccountActions, type AccountData } from "../views/account.ts";
import { NoAccess, SecondStep, Setup, SignIn, type AppSecret, type SetupState } from "../views/auth.ts";
import type { Failure } from "../views/forms.ts";
import type { Role } from "../views/types.ts";

export const SIGN_IN_ANSWERS = [
  { id: "works", label: "It works" },
  { id: "wrong", label: "Wrong password" },
  { id: "wrong_code", label: "Wrong code" },
  { id: "locked", label: "Too many tries" },
  { id: "expired", label: "Code step took too long" },
  { id: "away", label: "Server away" },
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
  { id: "away", label: "Server away" },
] as const;

export type Answer = (typeof SIGN_IN_ANSWERS | typeof SETUP_ANSWERS | typeof ACCOUNT_ANSWERS)[number]["id"];

const APP: AppSecret = { qr: null, secret: "MADEUPKEYMADEUPKEYMADEUPKEY23456" };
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

export function SignInDemo(props: { readonly answer: Answer; readonly onSignedIn: () => void }) {
  const [step, setStep] = useState<"password" | "code" | "no_access">("password");
  const [error, setError] = useState<Failure | null>(null);
  const [name, setName] = useState("");
  const startOver = (): void => {
    setStep("password");
    setError(null);
  };
  if (step === "no_access") return h(NoAccess, { name, onSignOut: startOver });
  if (step === "code") {
    return h(SecondStep, {
      rememberDays: 7,
      error,
      onStartOver: startOver,
      onCode: () => {
        const failed: Failure | null = props.answer === "wrong_code" ? { kind: "wrong" }
          : props.answer === "expired" ? { kind: "expired" } : null;
        if (failed !== null) setError(failed);
        else if (props.answer === "no_access") setStep("no_access");
        else props.onSignedIn();
      },
    });
  }
  return h(SignIn, {
    error,
    onSignIn: (typed) => {
      setName(typed);
      // what goes wrong with the code is only told at the second step
      const failed = failure(props.answer);
      setError(failed);
      if (failed === null) setStep("code");
    },
  });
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
    onRetry: () => setState(offline()),
    onStartOver: () => setState(account),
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
      { id: "here", label: "Firefox on Linux", lastUsed: now, current: true },
      { id: "phone", label: "Safari on iPhone", lastUsed: ago(3), current: false },
    ],
    remembered: [{ id: "laptop", label: "Chrome on Windows", lastUsed: ago(50), current: false }],
  };
}

export function AccountDemo(props: { readonly answer: Answer; readonly role: Role; readonly now: string;
  readonly timeZone: string; readonly onSignOut: () => void; readonly onTimeZone: (zone: string) => void }) {
  const [data, setData] = useState(() => sampleAccount(props.role, props.now, props.timeZone));
  const failed = failure(props.answer);
  const change = (next: Partial<AccountData>): void => setData((current) => ({ ...current, ...next }));
  /** A change made with a button: with the server away it fails and says so. */
  const press = (done: () => void): void => {
    if (props.answer === "away") change({ problem: { kind: "away" } });
    else {
      drop("problem");
      done();
    }
  };
  /** Drops a part, which `exactOptionalPropertyTypes` won't let be set to nothing. */
  const drop = (part: "app" | "newCodes" | "problem", next: Partial<AccountData> = {}): void => setData((current) => {
    const rest: Record<string, unknown> = { ...current, ...next };
    delete rest[part];
    return rest as unknown as AccountData;
  });
  const actions: AccountActions = {
    changePassword: () => change({ password: failed ?? { kind: "changed" } }),
    replaceApp: () => press(() => change({ app: { app: APP } })),
    confirmApp: () => {
      if (failed === null) drop("app", { appSince: props.now });
      else change({ app: { app: APP, error: failed } });
    },
    cancelApp: () => drop("app"),
    newCodes: () => press(() => change({ newCodes: CODES })),
    codesSaved: () => drop("newCodes", { codesLeft: CODES.length }),
    signOut: () => press(props.onSignOut),
    endSession: (id) => press(() => change({ sessions: data.sessions.filter((item) => item.id !== id) })),
    forgetDevice: (id) => press(() => change({ remembered: data.remembered.filter((item) => item.id !== id) })),
    timeZone: (zone) => press(() => {
      change({ timeZone: zone });
      props.onTimeZone(zone);
    }),
  };
  return h(Account, { data, actions });
}
