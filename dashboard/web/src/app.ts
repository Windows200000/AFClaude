// The real app: the sign-in screens until `me` names a signed-in person with a role, then the shell
// (docs/phase6a_plan.md §3.4). The setup link's page needs no sign-in (§3.5) and leads to it.
import { Fragment, h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import type { Client } from "./api/client.ts";
import { href, resolve, type NavigationEnv } from "./router.ts";
import { SignInSession, type SessionState } from "./session.ts";
import { SetupSession } from "./setupSession.ts";
import { PLACEHOLDER_STATE, Shell } from "./shell.ts";
import { SignOutOnly } from "./views/account.ts";
import { Checking, NoAccess, SecondStep, Setup, SignIn, TimeZonePopup } from "./views/auth.ts";
import type { Role } from "./views/types.ts";

export function useSession(session: SignInSession): SessionState {
  const [state, setState] = useState(session.state);
  useEffect(() => {
    const stop = session.subscribe(setState);
    setState(session.state);
    return stop;
  }, [session]);
  return state;
}

/** The screen of every state before the app. */
export function SessionScreen(props: { readonly session: SignInSession; readonly state: SessionState }) {
  const { session, state } = props;
  const load = (): void => void session.load();
  const signOut = (): void => void session.signOut();
  switch (state.step) {
    case "checking":
      return h(Checking, { error: state.error, busy: state.busy, onRetry: load });
    case "password":
      return h(SignIn, { error: state.error, busy: state.busy,
        onSignIn: (name, password) => void session.signIn(name, password) });
    case "code":
      return h(SecondStep, { second_factors: state.second_factors, remember_days: state.remember_days,
        error: state.error, busy: state.busy, onStartOver: load,
        onCode: (kind, code, remember) => void session.sendCode(kind, code, remember) });
    case "signed_in":
      return h(NoAccess, { error: state.problem, busy: state.busy, onSignOut: signOut });
  }
}

/** The sign-in's address shows the home page once signed in. */
function signedInEnv(env: NavigationEnv): NavigationEnv {
  return { ...env, pathname: () => env.pathname() === href("login") ? href("inbox") : env.pathname() };
}

function SignedIn(props: { readonly env: NavigationEnv; readonly session: SignInSession; readonly role: Role;
  readonly state: Extract<SessionState, { readonly step: "signed_in" }> }) {
  const { user, time_zone, problem, zone_error: zoneError, busy } = props.state;
  const [browser] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  // closed while it can't be saved: asked again the next time the page is opened
  const [dismissed, setDismissed] = useState(false);
  const save = (zone: string): void => void props.session.saveTimeZone(zone);
  const [env] = useState(() => signedInEnv(props.env));
  useEffect(() => {
    if (props.env.pathname() === href("login")) props.env.replaceState(href("inbox"));
  }, []);
  return h(Fragment, null, [
    h(Shell, { env, state: { ...PLACEHOLDER_STATE, role: props.role },
      account: h(SignOutOnly, { problem, busy, onSignOut: () => void props.session.signOut() }) }),
    user.time_zone_set || dismissed ? null : h(TimeZonePopup, { browser, current: time_zone,
      movesRunHours: user.time_zone_moves_run_hours, busy, onSave: save,
      onKeep: () => (zoneError === undefined ? save(time_zone) : setDismissed(true)),
      ...(zoneError === undefined ? {} : { error: zoneError }) }),
  ]);
}

/** The setup link's page, from the link to the sign-in. */
function SetupPage(props: { readonly env: NavigationEnv; readonly client: Client; readonly onDone: () => void }) {
  const [setup] = useState(() => new SetupSession(props.client));
  const [view, setView] = useState(setup.state);
  useEffect(() => {
    const stop = setup.subscribe(setView);
    const open = (): void => void setup.open(props.env.takeFragment?.() ?? "");
    const stopFragment = props.env.onFragment?.(open);
    open();
    return () => {
      stop();
      stopFragment?.();
    };
  }, [setup]);
  return h("main", { className: "bare", "data-view": "setup" }, h(Setup, { state: view.setup, busy: view.busy,
    onAccount: (name, password) => void setup.begin(name, password),
    onCode: (code) => void setup.confirm(code),
    onRetry: () => void setup.check(),
    onStartOver: () => void setup.check(),
    onSignOut: () => void setup.signOut(),
    onDone: props.onDone }));
}

export function App(props: { readonly env: NavigationEnv; readonly client: Client }) {
  const [session] = useState(() => new SignInSession(props.client));
  const state = useSession(session);
  const [setup, setSetup] = useState(() => resolve(props.env.pathname()) === "setup");
  useEffect(() => {
    if (!setup) void session.load();
  }, [session, setup]);
  // whoever signed out is at the sign-in's address again, not on the page they left
  const inside = useRef(false);
  useEffect(() => {
    if (state.step === "signed_in") inside.current = true;
    else if (state.step === "password" && inside.current) {
      inside.current = false;
      props.env.replaceState(href("login"));
    }
  }, [state.step]);
  if (setup) {
    return h(SetupPage, { env: props.env, client: props.client, onDone: () => {
      props.env.replaceState(href("login"));
      setSetup(false);
    } });
  }
  if (state.step === "signed_in" && state.user.role !== null) {
    return h(SignedIn, { env: props.env, session, role: state.user.role, state });
  }
  return h("main", { className: "bare", "data-view": "login" }, h(SessionScreen, { session, state }));
}
