// The real app: the sign-in screens until `me` names a signed-in person, then the shell, empty for someone
// without a role (D-622; docs/phase6a_plan.md §3.4). The setup link's page needs no sign-in (§3.5) and leads to it.
import { Fragment, h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { AccountPage, type ConfirmStepUp, type ProviderLink } from "./accountPage.ts";
import type { Client } from "./api/client.ts";
import { announceStepUp, browserStepUpEnv, StepUp, type StepUpEnv } from "./auth/stepup.ts";
import { browserCredentials, type CredentialSource } from "./auth/webauthn.ts";
import { useMode } from "./colorPicker.ts";
import { useCalmMoment } from "./components/calm.ts";
import { ColorsStore, NOT_READ } from "./data/colors.ts";
import { SCREENS, shellViews, type Screens } from "./data/index.ts";
import { browserLive, type LiveEnv } from "./data/load.ts";
import type { ScreenContext } from "./data/screen.ts";
import { rolesSeen, useRoleColors } from "./palette.ts";
import { href, resolve, STEP_UP_DONE_PATH, watchedEnv, type NavigationEnv } from "./router.ts";
import { SignInSession, type SessionState } from "./session.ts";
import { SetupSession } from "./setupSession.ts";
import { PLACEHOLDER_STATE, Shell, type ShellState } from "./shell.ts";
import { Account, AccountLoading } from "./views/account.ts";
import { Checking, SecondStep, Setup, SignIn, TimeZonePopup } from "./views/auth.ts";
import { LoadState } from "./views/loadState.ts";
import { NewProjectColor } from "./views/newProjectColor.ts";
import { WhatsNext } from "./views/whatsNext.ts";
import type { Failure } from "./views/forms.ts";
import { StepUpDialog, StepUpDone } from "./views/stepUp.ts";
import type { Role } from "./views/types.ts";
import { signUp } from "./welcome/squeeze.ts";

export function useSession(session: SignInSession): SessionState {
  const [state, setState] = useState(session.state);
  useEffect(() => {
    const stop = session.subscribe(setState);
    setState(session.state);
    return stop;
  }, [session]);
  return state;
}

/** The screen of every state before the app. `leave` goes to the sign-in provider. */
export function SessionScreen(props: { readonly session: SignInSession; readonly state: SessionState;
  readonly leave?: ((url: string) => void) | undefined }) {
  const { session, state, leave } = props;
  const load = (): void => void session.load();
  switch (state.step) {
    case "checking":
      return h(Checking, { error: state.error, busy: state.busy, onRetry: load });
    case "password":
      return h(SignIn, { error: state.error, busy: state.busy, asking: state.asking,
        onSignIn: (name, password) => void session.signIn(name, password),
        ...(session.passkeys ? { onPasskey: () => void session.signInWithPasskey() } : {}),
        ...(state.provider === undefined || leave === undefined ? {}
          : { provider: { label: state.provider, onClick: () => void session.signInWithProvider(leave) },
            providerOnly: state.providerOnly === true }) });
    case "code":
      return h(SecondStep, { second_factors: state.second_factors, remember_days: state.remember_days,
        error: state.error, busy: state.busy, asking: state.asking, onStartOver: load,
        onCode: (kind, code, remember) => void session.sendCode(kind, code, remember),
        ...(state.passkey && session.passkeys
          ? { onPasskey: (remember: boolean) => void session.passkeyFactor(remember) } : {}) });
    // signed in is the app's own screen
    case "signed_in":
      return null;
  }
}

export interface AccountScreenProps {
  readonly client: Client;
  readonly user: { readonly id: number; readonly name: string };
  /** Null: signed in without a role. */
  readonly role: Role | null;
  readonly timeZone: string;
  /** The sign-out or the time zone failed. */
  readonly problem: Failure | null;
  readonly busy: boolean;
  readonly onSignOut: () => void;
  readonly onTimeZone: (zone: string) => void;
  /** This person isn't signed in here any more; true: a change may have been saved all the same. */
  readonly onLeave: (changeUnanswered: boolean) => void;
  readonly confirm: ConfirmStepUp;
  /** Makes passkeys; null or left out: this browser can't. */
  readonly credentials?: CredentialSource | null;
  /** Linking the sign-in provider; left out: nowhere to go from here. */
  readonly link?: ProviderLink;
}

/** The account page while it is open: what it holds is dropped when it closes. */
export function AccountScreen(props: AccountScreenProps) {
  const [page] = useState(() => new AccountPage(props.client, props.user, props.onLeave, props.confirm,
    props.credentials ?? null, props.link ?? null));
  const [state, setState] = useState(page.state);
  useEffect(() => {
    const stop = page.subscribe(setState);
    void page.load();
    return () => {
      stop();
      page.close();
    };
  }, [page]);
  const busy = state.busy || props.busy;
  const problem = state.problem ?? props.problem;
  const overview = state.overview;
  if (overview === null) {
    return h(AccountLoading, { problem, busy, onRetry: () => void page.load(), onSignOut: props.onSignOut });
  }
  return h(Account, {
    data: {
      name: overview.name,
      role: props.role,
      now: new Date().toISOString(),
      timeZone: props.timeZone,
      hasPassword: overview.has_password,
      appSince: overview.app_added_at,
      codesLeft: overview.codes_left,
      sessions: overview.sessions.map((item) => ({ id: item.id, label: item.label, lastSeen: item.last_seen_at,
        current: item.current })),
      devices: overview.devices.map((item) => ({ id: item.id, label: item.label, added: item.added_at })),
      busy,
      ...(problem === null ? {} : { problem }),
      ...(state.password === undefined ? {} : { password: state.password }),
      ...(state.app === undefined ? {} : { app: state.app }),
      ...(state.codes === undefined ? {} : { codes: state.codes }),
      passkeys: state.passkeys,
      canPasskey: page.canPasskey,
      ...(overview.provider === null ? {} : { provider: overview.provider }),
      ...(state.synced === undefined ? {} : { synced: state.synced }),
    },
    actions: {
      changePassword: (read) => void page.changePassword(read),
      replaceApp: () => void page.replaceApp(),
      confirmApp: (code) => void page.confirmApp(code),
      cancelApp: () => page.cancelApp(),
      newCodes: () => void page.newCodes(),
      codesSaved: () => void page.codesSaved(),
      cancelCodes: () => page.cancelCodes(),
      addPasskey: () => void page.addPasskey(),
      reviewPasskey: (id) => page.reviewPasskey(id),
      keepPasskey: () => void page.keepPasskey(),
      dropPasskey: () => void page.dropPasskey(),
      renamePasskey: (id, label) => void page.renamePasskey(id, label),
      removePasskey: (id) => void page.removePasskey(id),
      signOut: props.onSignOut,
      endSession: (id) => void page.endSession(id),
      endOtherSessions: () => void page.endOtherSessions(),
      forgetDevice: (id) => void page.forgetDevice(id),
      forgetAllDevices: () => void page.forgetAllDevices(),
      linkProvider: () => void page.linkProvider(),
      unlinkProvider: () => void page.unlinkProvider(),
      timeZone: props.onTimeZone,
    },
  });
}

/** The step-up dialog while something waits for it. */
export function StepUpLayer(props: { readonly stepUp: StepUp; readonly name: string }) {
  const { stepUp, name } = props;
  const [view, setView] = useState(stepUp.view);
  useEffect(() => {
    const stop = stepUp.subscribe(setView);
    setView(stepUp.view);
    return stop;
  }, [stepUp]);
  if (view === null) return null;
  return h(StepUpDialog, { view, name, actions: {
    passkey: () => void stepUp.passkey(),
    choosePair: (pair) => stepUp.choosePair(pair),
    factors: (read) => void stepUp.factors(read),
    provider: () => stepUp.provider(),
    fullPage: () => void stepUp.fullPage(),
    cancel: () => stepUp.cancel(),
  } });
}

/** `/auth/done`: tells the dialog that waits and closes; asks the server for nothing. */
function StepUpDonePage(props: { readonly env: StepUpEnv; readonly error: string }) {
  const [heard, setHeard] = useState<boolean | null>(null);
  useEffect(() => {
    void announceStepUp(props.env, props.error).then((answered) => {
      setHeard(answered);
      if (answered && props.error === "") props.env.closeWindow();
    });
  }, []);
  return h("main", { className: "bare", "data-view": "login" }, h(StepUpDone, { error: props.error, heard }));
}

/** The sign-in's address shows the home page once signed in. */
function signedInEnv(env: NavigationEnv): NavigationEnv {
  return { ...env, pathname: () => env.pathname() === href("login") ? href("inbox") : env.pathname() };
}

function SignedIn(props: { readonly env: NavigationEnv; readonly client: Client; readonly session: SignInSession;
  readonly role: Role | null; readonly credentials: CredentialSource | null; readonly stepUpEnv: StepUpEnv;
  readonly state: Extract<SessionState, { readonly step: "signed_in" }>; readonly screens: Screens;
  readonly live: LiveEnv; readonly link: ProviderLink; readonly colors: ColorsStore | null;
  readonly stepUp: StepUp }) {
  const { user, time_zone, problem, zone_error: zoneError, busy } = props.state;
  const [browser] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  // closed while it can't be saved: asked again the next time the page is opened
  const [dismissed, setDismissed] = useState(false);
  const save = (zone: string): void => void props.session.saveTimeZone(zone);
  const [path, setPath] = useState(() => signedInEnv(props.env).pathname());
  const [env] = useState(() => watchedEnv(signedInEnv(props.env), (_view, at) => setPath(at)));
  // one for every page: two changes that need it share its dialog
  const stepUp = props.stepUp;
  const [confirm] = useState(() => (refusal: Parameters<ConfirmStepUp>[0], signal: AbortSignal) =>
    stepUp.confirm(refusal, signal));
  useEffect(() => {
    if (props.env.pathname() === href("login")) props.env.replaceState(href("inbox"));
  }, []);
  // no role (D-622): no page's adapter runs, so nothing is asked that the server would refuse
  const ctx: ScreenContext | null = props.role === null ? null : {
    colors: props.colors!,
    client: props.client, user, role: props.role, timeZone: time_zone, live: props.live, path,
    link: (to) => ({
      href: env.href === undefined ? to : env.href(to),
      onClick: (event: MouseEvent) => {
        // a modified or middle click opens the link the browser's way (new tab)
        if (event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        env.go(to);
      },
    }),
    go: env.go,
    onSignedOut: () => void props.session.load(),
    confirm,
  };
  // the same hooks on every render: which ones is fixed with the screens and with having a role (App's key)
  const empty = (): ShellState => ({ ...PLACEHOLDER_STATE, role: props.role });
  const shell = ctx === null ? empty() : (props.screens.shell ?? empty)(ctx);
  const post = ctx === null ? undefined : (props.screens.postbox ?? (() => undefined))(ctx);
  // a set-up that ends here is over: the sign-in's splash, not the cards' paint (D-669)
  if (ctx === null) signUp(false);
  return h(Fragment, null, [
    h(Shell, { env, state: shell, noRole: ctx === null, ...(ctx === null ? {} : shellViews(props.screens, ctx)),
      ...(post === undefined ? {} : { postbox: post }),
      account: h(AccountScreen, { client: props.client, user, role: props.role, timeZone: time_zone,
        credentials: props.credentials,
        problem: problem ?? zoneError ?? null, busy, onSignOut: () => void props.session.signOut(),
        confirm, onTimeZone: save, link: props.link,
        onLeave: (unanswered) => void (unanswered ? props.session.loadAfterUnansweredChange()
          : props.session.load()) }) }),
    h(StepUpLayer, { stepUp, name: user.name }),
    // asked once there is something that has times
    user.time_zone_set || dismissed || ctx === null ? null : h(TimeZonePopup, { browser, current: time_zone,
      movesRunHours: user.time_zone_moves_run_hours, busy, onSave: save,
      onKeep: () => (zoneError === undefined ? save(time_zone) : setDismissed(true)),
      ...(zoneError === undefined ? {} : { error: zoneError }) }),
  ]);
}

/** Between the sign-in and the app: the colours are read first, so that nothing is drawn in others (D-472), and
 * with them whether the set-up's guide was finished: until it was, the screen it comes with is shown (D-526,
 * D-624). Then the app, with the popup for a project new to a reader with own colours (D-557). */
function Inside(props: Omit<Parameters<typeof SignedIn>[0], "colors" | "stepUp"> & { readonly fresh: boolean;
  readonly onWelcomed: () => void }) {
  const { client, session, env, role } = props;
  const { user } = props.state;
  const [stepUp] = useState(() => new StepUp(client, user.id, props.credentials, props.stepUpEnv,
    () => void session.load(), (me) => session.read(me)));
  useEffect(() => () => stepUp.close(), [stepUp]);
  // without a role there is nothing with a colour, and no guide
  const [store] = useState(() => role === null ? null : new ColorsStore(client, () => void session.load(),
    (refusal, signal) => stepUp.confirm(refusal, signal)));
  const [state, setState] = useState(store?.state ?? null);
  const [failed, setFailed] = useState(false);
  const [welcomed, setWelcomed] = useState(false);
  const mode = useMode();
  const load = (): void => {
    setFailed(false);
    void store?.load().then((result) => setFailed(!result.ok));
  };
  useEffect(() => {
    const stop = store?.subscribe(() => setState(store.state));
    load();
    return stop;
  }, [store]);
  useRoleColors(state === null ? {} : rolesSeen(state.colors), mode);
  const due = useCalmMoment(state?.ask[0] ?? null);
  if (store !== null && state === null) {
    return h("main", { className: "bare", "data-view": "login" },
      h(LoadState, { load: failed ? "failed" : "loading", what: NOT_READ, onRetry: load }));
  }
  if (store !== null && !welcomed && (props.fresh || store.welcome)) {
    const go = (view: "inbox" | "settings" | "colors") => (): void => {
      env.replaceState(href(view));
      setWelcomed(true);
      props.onWelcomed();
    };
    return h("main", { className: "bare", "data-view": "setup" }, h(WhatsNext, { onProject: go("inbox"),
      onSettings: go("settings"), onColors: go("colors"), onSkip: go("inbox"),
      onGuided: () => void store.preference("guide_done", true) }));
  }
  const asked = due === null ? undefined : state?.projects.find((project) => project.id === due);
  const { fresh: _fresh, onWelcomed: _onWelcomed, ...rest } = props;
  return h(Fragment, null, [
    h(SignedIn, { ...rest, key: "app", colors: store, stepUp }),
    asked === undefined ? null : h(NewProjectColor, { key: `ask ${asked.id}`, project: asked,
      projects: state!.projects, colors: state!.colors, role: role!, mineOnly: true,
      onShared: () => undefined,
      onChecks: (checks) => void store!.change({ ...state!.colors, own: { ...state!.colors.own, checks } }, role!),
      onDone: (own, chose) => {
        if (chose) void store!.preference(`color:project:${asked.id}`, own ?? "shared");
        store!.asked(asked.id);
      } }),
  ]);
}

/** The setup link's page, from the link to the sign-in. */
function SetupPage(props: { readonly env: NavigationEnv; readonly client: Client;
  /** `fresh`: something was set up just now, as against a link that found it done already. */
  readonly onDone: (fresh: boolean) => void;
  readonly credentials: CredentialSource | null }) {
  const [setup] = useState(() => new SetupSession(props.client, props.credentials));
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
  return h("main", { className: "bare", "data-view": "setup" }, h(Setup, { state: view.setup, busy: view.busy, asking: view.asking,
    onAccount: (name, password) => void setup.begin(name, password),
    onPasskey: (name) => void setup.passkey(name),
    onChoose: (passkey) => setup.choose(passkey),
    onCode: (code) => void setup.confirm(code),
    onRetry: () => void setup.check(),
    onStartOver: () => void setup.check(),
    onSignOut: () => void setup.signOut(),
    onDone: () => props.onDone(view.setup.step === "codes" || view.setup.step === "done") }));
}

export function App(props: { readonly env: NavigationEnv; readonly client: Client;
  /** A test's authenticator; absent: the browser's, where it has one. */
  readonly credentials?: CredentialSource | null;
  /** A test's window and channel; absent: the browser's. */
  readonly stepUpEnv?: StepUpEnv;
  /** A test's pages and tab; absent: the app's own (data/index.ts) and the browser's. */
  readonly screens?: Screens; readonly live?: LiveEnv }) {
  const [credentials] = useState(() => props.credentials === undefined ? browserCredentials() : props.credentials);
  const [stepUpEnv] = useState(() => props.stepUpEnv ?? browserStepUpEnv());
  // read before the sign-in takes the address's error for itself
  const [done] = useState(() => props.env.pathname() === STEP_UP_DONE_PATH
    ? { error: props.env.takeError?.() ?? "" } : null);
  const [link] = useState<ProviderLink>(() => {
    // a refused link of one's account comes back to /account: that error is the account page's, not the sign-in's
    let code = props.env.pathname() === href("account") ? props.env.takeError?.() ?? "" : "";
    return { go: (url) => props.env.leave?.(url), refusal: () => {
      const taken = code;
      code = "";
      return taken;
    } };
  });
  const [session] = useState(() => new SignInSession(props.client, undefined,
    { credentials, providerError: props.env.takeError?.() ?? "" }));
  const state = useSession(session);
  const [setup, setSetup] = useState(() => resolve(props.env.pathname()) === "setup");
  // set up in this page: the first sign-in asks what's next
  const [fresh, setFresh] = useState(false);
  useEffect(() => {
    if (!setup && done === null) void session.load();
  }, [session, setup]);
  useEffect(() => {
    if (state.step === "password") void session.askProvider();
  }, [state.step]);
  // whoever signed out is at the sign-in's address again, not on the page they left
  const inside = useRef(false);
  useEffect(() => {
    if (state.step === "signed_in") inside.current = true;
    else if (state.step === "password" && inside.current) {
      inside.current = false;
      props.env.replaceState(href("login"));
    }
  }, [state.step]);
  if (done !== null) return h(StepUpDonePage, { env: stepUpEnv, error: done.error });
  if (setup) {
    return h(SetupPage, { env: props.env, client: props.client, credentials, onDone: (done: boolean) => {
      setFresh(done);
      props.env.replaceState(href("login"));
      setSetup(false);
    } });
  }
  if (state.step === "signed_in") {
    // another person in this browser starts with a fresh app: nothing of the one before stays
    // and a role given or taken starts it anew
    return h(Inside, { link, key: `${state.user.id} ${state.user.role === null}`, env: props.env,
      client: props.client, credentials, stepUpEnv, session, role: state.user.role, state,
      screens: props.screens ?? SCREENS, live: props.live ?? browserLive, fresh, onWelcomed: () => setFresh(false) });
  }
  return h("main", { className: "bare", "data-view": "login" }, h(SessionScreen, { session, state,
    leave: props.env.leave }));
}
