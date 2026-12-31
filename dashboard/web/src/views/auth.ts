// The screens before the app (docs/phase6a_plan.md §3.4, §3.5): sign-in, second step, the setup
// link's page, the recovery codes, "no access yet" and the time-zone popup. Functions of their
// props; app.ts connects the sign-in to the server (session.ts).
import { kw, say } from "../glossary.ts";
import { h, type ComponentChildren } from "preact";
import { motionLevel } from "../motion.ts";
import { projectVars } from "../projectColor.ts";
import { holdPool, moved, refused, sendingNow, stir, STEP_COLORS, tint } from "../welcome/pool.ts";
import { goBack, keepOld, signUp, squeezeIn } from "../welcome/squeeze.ts";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
import { UNSUPPORTED } from "../auth/webauthn.ts";
import { AppIcon } from "../components/appIcon.ts";
import { Dialog } from "../components/dialog.ts";
import type { FactorRequest } from "../api/types.gen.ts";
import { Button, Check, CodeInput, ErrorText, failureText, Form, Input, MAX_NAME, MAX_PASSWORD_INPUT, NewPassword,
  RecoveryInput, Submit, type Failure, type Refused, type Reply } from "./forms.ts";
import { KindNote, SyncedWarning } from "./passkeys.ts";
import { Tooltip } from "../components/tooltip.ts";
import { around, note } from "./explain.ts";

/** One centred column under the name, in front of the paint (D-475). Each new step takes the keyboard and
 * the screen reader along: to its first field (`toField`), else to its heading, so nothing is scrolled past.
 * The paint answers what happens: it circles while `busy`, drains at a new `problem`, takes a step's colour. */
export function AuthCard(props: { readonly title: string; readonly stage?: 0 | 1 | 2; readonly toField?: boolean;
  readonly busy?: boolean | undefined; readonly problem?: Failure | Refused | null | undefined;
  readonly children: ComponentChildren }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const stage = props.stage;
  const color = stage === undefined ? null : STEP_COLORS[stage];
  // while the render runs, the page still shows the step before
  const key = `${props.title}/${stage ?? ""}`;
  keepOld(key);
  // and a screen of another kind takes its place: the picture is taken as this one goes
  useLayoutEffect(() => () => keepOld(null), []);
  useLayoutEffect(holdPool, []);
  useLayoutEffect(() => {
    const field = props.toField === true ? "input:not([readonly]):not([type=checkbox])" : "h1";
    ref.current?.querySelector<HTMLElement>(field)?.focus();
    // one movement per step: the paint's squeeze, or else the parts coming in
    if (ref.current === null || !squeezeIn(ref.current, key)) arrive(ref.current);
    // declared before the refusal's effect, and a refused screen keeps its title: no burst for a refusal
    moved();
  }, [props.title, stage]);
  useLayoutEffect(() => {
    const card = ref.current;
    // a browser that draws: the paint comes out of the step's drop on the trail
    const trail = typeof card?.animate === "function" ? card.querySelector(".is-now")?.getBoundingClientRect()
      : undefined;
    tint(color, trail === undefined ? null : { x: trail.left + trail.width / 2, y: trail.top + trail.height / 2 });
  }, [color]);
  useLayoutEffect(() => stir(props.busy === true), [props.busy]);
  const problem = props.problem ?? null;
  useLayoutEffect(() => {
    if (problem === null) return;
    const calm = "calm" in problem;
    refused(calm);
    if (!calm) shake(ref.current);
  }, [problem]);
  return h("div", { ref, onSubmit: sendingNow,
    ...(color === null ? { className: "auth" } : { className: "auth themed", style: projectVars(color) }) }, [
    note("p", say`So you can watch and steer what ${kw("afclaude", "AFClaude")} does for you: sign in here.`,
      { className: "auth-brand" }, [h("span", { className: "brand-mark" }, h(AppIcon, {})), "AFClaude"]),
    stage === undefined ? null : h("p", { className: "auth-step" }, [`Step ${stage + 1} of 3`, h(Trail, { stage })]),
    h("h1", { tabIndex: -1 }, props.title),
    props.children,
  ]);
}

/** The way through set-up as a trail of paint: the finished steps' colour runs on to the next drop. */
function Trail(props: { readonly stage: number }) {
  return h("span", { className: "trail", "aria-hidden": "true" }, STEP_COLORS.map((_, at) => [
    at === 0 ? null : h("span", { className: `trail-link trail-link--${at}${at <= props.stage ? " is-done" : ""}` }),
    h("span", { className: `trail-drop trail-drop--${at}${at < props.stage ? " is-done" : ""}`
      + `${at === props.stage ? " is-now" : ""}` }),
  ]));
}

/** A new screen's parts come in one after the other. Only the look: they can be used at once. */
function arrive(card: HTMLElement | null): void {
  const level = motionLevel();
  if (card === null || level === "off" || card.children === undefined) return;
  [...card.children].forEach((part, at) => {
    if (typeof part.animate !== "function") return;
    part.animate(level === "minimal" ? [{ opacity: 0 }, { opacity: 1 }]
      : [{ opacity: 0, translate: "0 46px" }, { opacity: 1, translate: "0 -6px", offset: 0.7 },
        { opacity: 1, translate: "0 0" }],
    { duration: level === "minimal" ? 180 : 620, delay: level === "minimal" ? 0 : at * 70, fill: "backwards",
      easing: "cubic-bezier(0.2, 0.8, 0.3, 1)" });
  });
}

/** A refusal: the card shakes its head. The words stay upright and the fields usable. */
function shake(card: HTMLElement | null): void {
  if (card === null || motionLevel() !== "vivid" || typeof card.animate !== "function") return;
  card.animate([0, -22, 18, -13, 9, -4, 0].map((x) => ({ translate: `${x}px 0` })), { duration: 560 });
}

/** Waiting for `me`: who is signed in isn't known yet, or the server couldn't say. */
export function Checking(props: { readonly error?: Failure | null; readonly busy?: boolean | undefined;
  readonly onRetry: () => void }) {
  const error = props.error ?? null;
  return h(AuthCard, { title: "Sign in", busy: props.busy, problem: error, children: error === null
    ? note("p", "Finding out who is signed in; this takes a moment.", { className: "empty", role: "status" }, "Loading…")
    : h("div", { className: "form" }, [
      h(ErrorText, { of: error, text: failureText(error, "Something went wrong. Try again.") }),
      h(Button, { text: "Try again", tip: "Asks the server once more. Nothing else changes.", quiet: false, busy: props.busy, onClick: props.onRetry }),
    ]) });
}

export interface SignInProps {
  readonly error?: Failure | Refused | null;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onSignIn: (name: string, password: string) => void;
  /** Absent: this browser can't use passkeys. */
  readonly onPasskey?: () => void;
  /** The outside sign-in, when the owner set one up. */
  readonly provider?: { readonly label: string; readonly onClick: () => void };
  /** Single sign-on only (D-622): the provider's button alone. */
  readonly providerOnly?: boolean;
}

export function SignIn(props: SignInProps) {
  const error = props.error ?? null;
  const { onPasskey, provider } = props;
  const waiting = props.busy === true || props.asking === true;
  const only = props.providerOnly === true && provider !== undefined;
  return h(AuthCard, {
    title: "Sign in",
    busy: waiting,
    problem: error,
    children: [
      only ? h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }) : h(Form, {
        answer: error,
        busy: props.busy,
        onSend: (value) => props.onSignIn(value("username"), value("password")),
        children: [
          h(Input, { label: "Your name", tip: "So AFClaude knows who you are: the name chosen when your sign-in was set up.", name: "username", autocomplete: "username", maxlength: MAX_NAME }),
          h(Input, { label: "Password", tip: "So only you get in: your password. A code is asked for next, if you have one.", name: "password", type: "password", autocomplete: "current-password",
            maxlength: MAX_PASSWORD_INPUT }),
          h(ErrorText, { of: error, text: error === null ? null : failureText(error, "Name or password is wrong.") }),
          h(Submit, { text: "Sign in", tip: "Sends name and password; Enter does the same.", busy: props.busy }),
        ],
      }),
      onPasskey === undefined && provider === undefined ? null : h("div", { className: "auth-other" }, [
        onPasskey === undefined || only ? null
          : h(Button, { text: "Sign in with a passkey", tip: say`No name or password to type: your browser asks for the ${kw("passkey", "passkey")}.`, busy: waiting, onClick: () => {
            sendingNow();
            onPasskey();
          } }),
        provider === undefined ? null
          : h(Button, { text: `Sign in with ${provider.label}`, tip: "Signs you in through that service: you are sent there and back.", busy: props.busy, onClick: provider.onClick }),
      ]),
    ],
  });
}

type SecondFactor = FactorRequest["kind"];

export interface SecondStepProps {
  /** The codes the server says are owed; one of them is enough. */
  readonly second_factors: readonly SecondFactor[];
  /** How long "remember this device" lasts; 0 = the choice is off (auth_remember_device_days). */
  readonly remember_days: number;
  readonly error?: Failure | Refused | null;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onCode: (kind: SecondFactor, code: string, remember_device: boolean) => void;
  /** Present when another passkey may be used instead of a code. */
  readonly onPasskey?: (remember_device: boolean) => void;
  readonly onStartOver: () => void;
}

export function SecondStep(props: SecondStepProps) {
  const [chosen, setChosen] = useState<SecondFactor>(props.second_factors.includes("totp") ? "totp" : "recovery_code");
  const recovery = chosen === "recovery_code";
  // the answer to the other kind of code says nothing about this one
  const [before, setBefore] = useState<Failure | Refused | null>(null);
  const error = props.error === before ? null : props.error ?? null;
  const codes = props.second_factors.length > 0;
  const { onPasskey } = props;
  const [remember, setRemember] = useState(false);
  const rememberLabel = `Skip the code here for ${props.remember_days} days`;
  return h(AuthCard, {
    title: codes ? "Enter your code" : "Use your other passkey",
    toField: codes,
    busy: props.busy === true || props.asking === true,
    problem: error,
    children: [
      codes ? h(Form, {
        // a new form for the other kind of code, so nothing typed carries over
        key: chosen,
        answer: error,
        busy: props.busy,
        onSend: (value) => props.onCode(chosen, value("code"), value("remember") === "on"),
        children: [
          recovery ? h(RecoveryInput, {}) : h(CodeInput, {}),
          props.remember_days > 0
            ? h(Check, { name: "remember", tip: "Saves typing codes for a while. Switch it on only on a device that is yours.", label: rememberLabel, onChange: setRemember })
            : null,
          h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That code is wrong.") }),
          h(Submit, { text: "Continue", tip: "Sends the code; Enter does the same.", busy: props.busy }),
        ],
      }) : h("div", { className: "form" }, [
        onPasskey === undefined ? note("p", say`This account signs in with a ${kw("passkey", "passkey")}, so use a browser that knows them.`, {},
          UNSUPPORTED) : null,
        onPasskey !== undefined && props.remember_days > 0
          ? h(Check, { name: "remember", tip: "Saves typing codes for a while. Switch it on only on a device that is yours.", label: `Skip this step here for ${props.remember_days} days`,
            onChange: setRemember })
          : null,
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
      ]),
      onPasskey === undefined ? null : h("div", { className: codes ? "auth-other" : "form" }, [
        h(Button, { text: codes ? "Use a passkey instead" : "Use a passkey", tip: say`Confirms it is you with a ${kw("passkey", "passkey")}; your browser asks for it.`, quiet: codes,
          busy: props.busy === true || props.asking === true,
          onClick: () => {
            sendingNow();
            onPasskey(remember);
          } }),
      ]),
      h("p", { className: "auth-links" }, [
        props.second_factors.length < 2 ? null
          : h(Tooltip, { text: "Lets you type the other kind of code; either one is enough.", control: true,
            children: h("button", { type: "button", className: "link-button", onClick: () => {
              setBefore(props.error ?? null);
              setRemember(false);
              setChosen(recovery ? "totp" : "recovery_code");
            } }, recovery ? "Use the authenticator app" : "Use a recovery code") }),
        h(Tooltip, { text: "Back to the first step. What you typed is not kept.", control: true,
          children: h("button", { type: "button", className: "link-button", onClick: () => {
            goBack();
            props.onStartOver();
          } }, "Start over") }),
      ]),
    ],
  });
}

/** What the server hands out to add an authenticator app. */
export interface AppSecret {
  /** The QR code as a data: image (CSP img-src), or null in the preview. */
  readonly qr: string | null;
  readonly secret: string;
}

/** The QR code, the key to type instead, and the first code that proves it worked. `back` is the way
 * out of this step. */
export function AppStep(props: { readonly app: AppSecret; readonly button: string; readonly error?: Failure | null;
  readonly busy?: boolean | undefined; readonly back: { readonly text: string; readonly onClick: () => void };
  readonly onCode: (code: string) => void }) {
  const error = props.error ?? null;
  return h("div", { className: "app-step" }, [
    note("p", "So your codes come from your phone: scan the picture, or type the key below it.", {},
      "Scan this with your authenticator app, or type the key."),
    props.app.qr === null
      ? note("div", "Your app can scan this picture; it holds the same key as the text below.",
        { className: "qr", role: "img", "aria-label": "QR code" }, "QR code")
      : h(Tooltip, { text: "Your app can scan this picture; it holds the same key as the text below.",
          children: h("img", { className: "qr", src: props.app.qr, alt: "QR code" }) }),
    note("p", "For when you can't scan the picture: type this key into your app.", { className: "secret" },
      h("code", null, props.app.secret.replace(/(.{4})(?=.)/g, "$1 "))),
    h(Form, {
      answer: error,
      busy: props.busy,
      onSend: (value) => props.onCode(value("code")),
      children: [
        h(CodeInput, {}),
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That code is wrong.") }),
        h(Submit, { text: props.button, tip: "Proves the app works before you rely on it: it counts once a code from it is right.", busy: props.busy }),
      ],
    }),
    h("p", { className: "auth-links" }, h(Tooltip, { text: "Leaves this step; nothing changes.", control: true,
      children: h("button", { type: "button", className: "link-button", onClick: props.back.onClick },
        props.back.text) })),
  ]);
}

/** The codes, shown once. One tap selects them all; going on needs "I saved them". */
export function RecoveryCodes(props: { readonly codes: readonly string[]; readonly onDone: () => void;
  readonly note?: string; readonly busy?: boolean | undefined; readonly error?: Failure | null;
  readonly onCancel?: () => void }) {
  const error = props.error ?? null;
  const [saved, setSaved] = useState(false);
  return h("div", { className: "codes" }, [
    note("p", "So you are never locked out: each is a spare code for when your app is gone. Keep them apart from your phone.", {},
      "Each works once if you lose your app. They are shown only now."),
    props.note === undefined ? null : note("p", "Your old codes stay until you finish here.", {},
      props.note),
    h("ul", { className: "code-list", "aria-label": "Recovery codes" },
      props.codes.map((code) => note("li", "One code. Press it to select it, then copy.",
        { key: code }, h("code", null, code)))),
    h(Check, { name: "saved", label: "I saved them", tip: "Press it once the codes are stored; Done works only then.", onChange: setSaved }),
    h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
    h(Tooltip, { text: "Goes on with the codes saved. Greyed out until the button above says so.", control: true,
      className: "tip-button", children: h("button", { type: "button", className: "button", disabled: !saved,
        "aria-disabled": props.busy === true ? "true" : undefined,
        onClick: () => {
          if (props.busy !== true) props.onDone();
        } }, "Done") }),
    props.onCancel === undefined ? null : h("p", { className: "auth-links" },
      h(Tooltip, { text: "Keeps your old codes and throws these new ones away.", control: true,
        children: h("button", { type: "button", className: "link-button", onClick: props.onCancel }, "Cancel") })),
  ]);
}

/** Where the setup link's page is. `reset` is a link that gives an existing user a new sign-in. */
export type SetupState =
  | { readonly step: "checking"; readonly error?: Failure }
  /** The link opens nothing: it ran out, or (anything else) it was used, replaced or never made. */
  | { readonly step: "dead"; readonly expired?: boolean }
  /** An owner exists. `link`: the page came with a link that opens nothing. */
  | { readonly step: "closed"; readonly link: boolean }
  /** Nobody is set up and the address has no link. */
  | { readonly step: "no_link" }
  /** A link is for someone who isn't signed in. */
  | { readonly step: "signed_in"; readonly error?: Failure }
  /** A passkey is offered first (D-293); `name`: a reset link's account has its name already. */
  | { readonly step: "offer"; readonly name?: string; readonly reset: boolean; readonly error?: SetupError }
  /** `passkey`: a passkey may be used instead of the password. */
  | { readonly step: "account"; readonly name?: string; readonly reset: boolean; readonly error?: SetupError;
      readonly passkey?: boolean }
  /** `warning`: a synced passkey waits for the app's code (D-159). */
  | { readonly step: "app"; readonly app: AppSecret; readonly error?: Failure; readonly warning?: string }
  /** A hardware passkey needs nothing else. `unsure`: the answer got lost, but the link is used up. */
  | { readonly step: "done"; readonly unsure?: boolean }
  | { readonly step: "codes"; readonly codes: readonly string[] };

export type SetupError = Exclude<Reply, { readonly kind: "changed" }>;

export interface SetupProps {
  readonly state: SetupState;
  readonly busy?: boolean;
  /** The browser asks for a passkey: only its own button waits. */
  readonly asking?: boolean | undefined;
  readonly onAccount: (name: string, password: string) => void;
  /** Makes a passkey for the name. */
  readonly onPasskey: (name: string) => void;
  /** Between the passkey offer and the password. */
  readonly onChoose: (passkey: boolean) => void;
  readonly onCode: (code: string) => void;
  /** Asks again whether the link works, after the server couldn't be reached. */
  readonly onRetry: () => void;
  /** Back to the first step. */
  readonly onStartOver: () => void;
  readonly onSignOut: () => void;
  /** On to the sign-in. */
  readonly onDone: () => void;
}

const WHY_DEAD = "Why this link can't be used: a new one has to be made on the server.";
const WHAT_NOW = "Nothing changes until you do it.";
const TO_SIGN_IN = "Goes to the sign-in, to use what you just set up.";

export function Setup(props: SetupProps) {
  const state = props.state;
  // from here to the end of set-up the cards change in paint (D-675); a link that opens nothing sets nothing up
  if (["offer", "account", "app", "done", "codes"].includes(state.step)) signUp(true);
  else if (state.step !== "checking") signUp(false);
  const startOver = (): void => {
    goBack();
    props.onStartOver();
  };
  switch (state.step) {
    case "checking": {
      const error = state.error ?? null;
      return h(AuthCard, { title: "Set up AFClaude", busy: props.busy, problem: error, children: error === null
        ? h("p", { className: "empty", role: "status" },
          "Checking the link…")
        : h("div", { className: "form" }, [
          h(ErrorText, { of: error, text: failureText(error, "The link was refused.") }),
          h(Button, { text: "Try again", tip: "Checks the link again; nothing is used up.", quiet: false, busy: props.busy, onClick: props.onRetry }),
        ]) });
    }
    case "dead":
      return state.expired === true
        ? h(AuthCard, { title: "This link has expired",
          children: note("p", WHY_DEAD, {}, "Links work for 24 hours. Make a new one on the server.") })
        : h(AuthCard, { title: "This link no longer works",
          children: note("p", WHY_DEAD, {},
            "It was used or replaced, or it isn't complete. Make a new one on the server.") });
    case "closed":
      return h(AuthCard, { title: "AFClaude is already set up", children: [
        note("p", WHAT_NOW, {}, state.link ? "This link no longer works. Sign in, or make a new one on the server."
          : "Sign in to use it."),
        h(Button, { text: "Sign in", tip: TO_SIGN_IN, quiet: false, onClick: props.onDone }),
      ] });
    case "no_link":
      return h(AuthCard, { title: "Set up AFClaude",
        children: note("p", WHAT_NOW, {}, "Open the whole setup link made on the server.") });
    case "signed_in": {
      const error = state.error ?? null;
      return h(AuthCard, { title: "Sign out first", busy: props.busy, problem: error, children: [
        note("p", WHAT_NOW, {}, "You're signed in. This link sets up a sign-in."),
        h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
        h(Button, { text: "Sign out", tip: "Sign out here first, then the link can be used.", busy: props.busy, onClick: props.onSignOut }),
      ] });
    }
    case "offer": {
      const error = state.error ?? null;
      const waiting = props.busy === true || props.asking === true;
      return h(AuthCard, {
        title: state.reset ? "New sign-in" : "Set up AFClaude",
        busy: waiting,
        problem: error,
        children: [
          h(Form, {
            answer: error,
            busy: waiting,
            onSend: (value) => props.onPasskey(value("username")),
            children: [
              h(Input, { label: "Your name", tip: "The name you sign in with; pick one you will remember.", name: "username",
                autocomplete: "username", maxlength: MAX_NAME,
                ...(state.name === undefined ? {} : { value: state.name, readOnly: true }) }),
              h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That name was refused.") }),
              h(Submit, { text: "Save a passkey", tip: say`Makes a ${kw("passkey", "passkey")} for this name, so you never type a password. Your browser asks where to keep it.`, busy: waiting }),
            ],
          }),
          h(KindNote, {}),
          h("p", { className: "auth-links" },
            h(Tooltip, { text: "Sets up the other way instead; either one gets you a sign-in.", control: true,
            children: h("button", { type: "button", className: "link-button", onClick: () => props.onChoose(false) },
              "Use a password instead") })),
        ],
      });
    }
    case "account": {
      const error = state.error ?? null;
      return h(AuthCard, {
        title: state.reset ? "New sign-in" : "Set up AFClaude",
        stage: 0,
        toField: true,
        busy: props.busy,
        problem: error,
        children: [
          h(Form, {
            answer: error,
            busy: props.busy,
            onSend: (value) => props.onAccount(value("username"), value("password")),
            children: [
              h(Input, { label: "Your name", tip: "The name you sign in with; pick one you will remember.", name: "username", autocomplete: "username",
                maxlength: MAX_NAME,
                ...(state.name === undefined ? {} : { value: state.name, readOnly: true }) }),
              h(NewPassword, { label: state.reset ? "New password" : "Password" }),
              h(ErrorText, { of: error,
                text: error === null ? null : failureText(error, "Name or password was refused.") }),
              h(Submit, { text: "Next", tip: "Keeps these codes and goes on to the authenticator app.", busy: props.busy }),
            ],
          }),
          state.passkey === true ? h("p", { className: "auth-links" },
            h(Tooltip, { text: "Sets up the other way instead; either one gets you a sign-in.", control: true,
            children: h("button", { type: "button", className: "link-button", onClick: () => {
              goBack();
              props.onChoose(true);
            } },
              "Use a passkey instead") })) : null,
        ],
      });
    }
    case "app":
      return h(AuthCard, { title: "Add your app", stage: 1, busy: props.busy, problem: state.error, children: [
        state.warning === undefined ? null
          : h(SetupWarning, { warning: state.warning, onDrop: startOver }),
        h(AppStep, { app: state.app, button: "Next", busy: props.busy, onCode: props.onCode,
          back: { text: "Start over", onClick: startOver },
          ...(state.error === undefined ? {} : { error: state.error }) }),
      ] });
    case "done":
      return h(AuthCard, { title: state.unsure === true ? "Try signing in" : "Your passkey is saved", children: [
        note("p", WHAT_NOW, {}, state.unsure === true
          ? "AFClaude's answer got lost, and the link is used up: your passkey should be saved. Sign in with it."
          : "Sign in with it from now on."),
        h(Button, { text: "Sign in", tip: TO_SIGN_IN, quiet: false, onClick: props.onDone }),
      ] });
    case "codes":
      return h(AuthCard, { title: "Save your recovery codes", stage: 2,
        children: h(RecoveryCodes, { codes: state.codes, onDone: props.onDone }) });
  }
}

/** The warning over the app step, until it is read. */
function SetupWarning(props: { readonly warning: string; readonly onDrop: () => void }) {
  const [read, setRead] = useState(false);
  return read ? null : h(SyncedWarning, { warning: props.warning, keep: "Use it anyway", drop: "Start over",
    onKeep: () => setRead(true), onDrop: props.onDrop });
}

/** A signed-in person whom nobody has given a role yet (design §2). */
export function NoAccess(props: { readonly error?: Failure | null; readonly busy?: boolean | undefined;
  readonly onSignOut: () => void }) {
  const error = props.error ?? null;
  // nothing follows: a set-up that ends here ends with the splash
  signUp(false);
  return h(AuthCard, { title: "No access yet", children: [
    note("p", WHAT_NOW, {}, "You're signed in. An owner has to give you access."),
    h(ErrorText, { of: error, text: error === null ? null : failureText(error, "That didn't work.") }),
    h(Button, { text: "Sign out", tip: "Ends your sign-in in this browser, so someone else can sign in.", busy: props.busy, onClick: props.onSignOut }),
  ] });
}

/** Every zone the browser knows, with the ones in use even if it doesn't list them. */
export function zones(...used: readonly string[]): readonly string[] {
  return [...new Set([...Intl.supportedValuesOf("timeZone"), ...used])].sort();
}

export function ZoneSelect(props: { readonly value: string; readonly label: string;
  readonly extra?: readonly string[]; readonly onChange: (zone: string) => void }) {
  const ref = useRef<HTMLSelectElement | null>(null);
  // shows what is in force: a choice that couldn't be saved goes back
  useLayoutEffect(() => {
    if (ref.current !== null) ref.current.value = props.value;
  });
  return note("label", "So times read right: the dashboard shows them in this zone.",
    { className: "entry" }, [
    props.label,
    h("select", {
      ref,
      name: "zone",
      onChange: (event: Event) => {
        if (event.target instanceof HTMLSelectElement) props.onChange(event.target.value);
      },
    }, zones(props.value, ...(props.extra ?? [])).map((zone) =>
      h("option", { key: zone, value: zone, selected: zone === props.value }, zone))),
  ]);
}

export interface TimeZonePopupProps {
  /** The browser's zone, offered first (D-148). */
  readonly browser: string;
  readonly current: string;
  /** This choice also moves the run hours (the first owner's, D-446). */
  readonly movesRunHours: boolean;
  /** The last try to save it failed. */
  readonly error?: Failure | null;
  readonly busy?: boolean;
  readonly onSave: (zone: string) => void;
  readonly onKeep: () => void;
}

export function TimeZonePopup(props: TimeZonePopupProps) {
  const [zone, setZone] = useState(props.browser);
  return h(Dialog, { title: "Your time zone", onClose: props.onKeep, children: [
    h(ZoneSelect, { label: "Show times in", value: zone, extra: [props.current], onChange: setZone }),
    props.movesRunHours ? note("p", say`This also moves when AFClaude may work: your hours are read in this zone.`,
      { className: "entry-hint" }, "The run hours use it too.") : null,
    h(ErrorText, { of: props.error ?? null,
      text: props.error === undefined || props.error === null ? null : failureText(props.error, "That didn't work.") }),
    h("div", { className: "actions" }, [
      h(Button, { text: "Save", tip: "Uses the chosen zone. You can change it later under Account.", quiet: false, busy: props.busy, onClick: () => props.onSave(zone) }),
      zone === props.current ? null : h(Tooltip, { text: "Leaves the zone as it is.",
        control: true, children: h("button", { type: "button", className: "button button--quiet",
          onClick: props.onKeep }, `Keep ${props.current}`) }),
    ]),
  ] });
}
