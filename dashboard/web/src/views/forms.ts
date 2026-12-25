// The form pieces of the sign-in, setup and account screens. Inputs are uncontrolled: what is
// typed (passwords, one-time codes) stays in the form, is emptied once the answer to it arrives and is
// kept nowhere else.
import { kw, say, type Text } from "../glossary.ts";
import { Fragment, h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { around, note } from "./explain.ts";

/** The password rule the server enforces (dashboard/auth/passwords.py). */
export const MIN_PASSWORD = 12;

/** Why a sign-in, setup or account step failed. `wrong` never says which part was wrong; `minutes` is
 * missing when the server didn't say how long; `error` is anything the person can't act on. */
export type Failure =
  | { readonly kind: "wrong" }
  | { readonly kind: "locked"; readonly minutes?: number }
  | { readonly kind: "expired" }
  | { readonly kind: "away" }
  | { readonly kind: "error" };

/** A refusal that only the server can explain: it carries the server's own sentence. `calm`: nothing went wrong,
 * the person closed the browser's own request; said, but not as an error. */
export type Refused = { readonly kind: "refused"; readonly message: string; readonly calm?: true };

/** What came back for what a form sent. A new object each time, so that the same refusal twice is
 * noticed twice. */
export type Reply =
  | Failure
  | Refused
  | { readonly kind: "changed" };

function when(minutes: number | undefined): string {
  if (minutes === undefined) return "later";
  if (minutes >= 120) return `in ${Math.ceil(minutes / 60)} hours`;
  return minutes === 1 ? "in 1 minute" : `in ${minutes} minutes`;
}

/** The server's sentences start small and may lack the full stop. */
function sentence(text: string): string {
  const whole = text.charAt(0).toUpperCase() + text.slice(1);
  return /[.!?]$/.test(whole) ? whole : `${whole}.`;
}

export function failureText(failure: Failure | Refused, wrong: string): string {
  switch (failure.kind) {
    case "wrong": return wrong;
    case "locked": return `Too many tries. Try again ${when(failure.minutes)}.`;
    case "expired": return "That took too long. Start over.";
    case "away": return "Can't reach AFClaude. Try again.";
    case "error": return "Something went wrong. Try again.";
    case "refused": return sentence(failure.message);
  }
}

/** The error of a step. `of` is the answer it came from: a new one puts in a new element, so a screen
 * reader says it again even when the words are the same. */
export function ErrorText(props: { readonly text: string | null; readonly of?: object | null }) {
  const seen = useRef<{ of: object | null; count: number }>({ of: null, count: 0 });
  const of = props.of ?? null;
  if (of !== seen.current.of) seen.current = { of, count: seen.current.count + 1 };
  if (props.text === null) return null;
  const calm = of !== null && "calm" in of;
  return around(calm ? "What happened with your last step. It goes away with your next try."
    : "Why your last step did not work, so you can put it right. It goes away with your next try.",
  h("p", { className: calm ? "form-note" : "form-error", role: calm ? "status" : "alert" }, props.text),
  seen.current.count);
}

export type FormValues = (name: string) => string;

const SECRETS: readonly string[] = ["password", "current", "code"];

/** Empties the passwords and codes an answer has used up, and after a refusal goes to the first of
 * them. A server that couldn't be reached, or a passkey request that was cancelled before anything
 * was sent, used nothing: what was typed stays for another try. */
function clearSecrets(form: HTMLFormElement, reply: Reply): void {
  if (reply.kind === "away" || (reply.kind === "refused" && reply.calm === true)) return;
  const used = [...form.querySelectorAll("input")].filter((input) => SECRETS.includes(input.name));
  for (const input of used) input.value = "";
  if (reply.kind !== "changed") used[0]?.focus();
}

/** A form that is only ever sent by script. `post` keeps what was typed out of the address bar
 * even if the script failed. */
export function Form(props: { readonly onSend: (value: FormValues) => void; readonly children: ComponentChildren;
  readonly label?: string; readonly answer?: Reply | null | undefined; readonly busy?: boolean | undefined }) {
  const ref = useRef<HTMLFormElement | null>(null);
  const answer = props.answer ?? null;
  useLayoutEffect(() => {
    if (ref.current !== null && answer !== null) clearSecrets(ref.current, answer);
  }, [answer]);
  return h("form", {
    ref,
    className: "form",
    method: "post",
    "aria-label": props.label,
    onSubmit: (event: Event) => {
      event.preventDefault();
      // still waiting for the last one: a second press or Enter sends nothing
      if (props.busy === true) return;
      const form = event.currentTarget;
      if (!(form instanceof HTMLFormElement)) return;
      // reads the form each time it is called, so a caller that has to send again needs no copy of a password
      props.onSend((name) => {
        const value = new FormData(form).get(name);
        return typeof value === "string" ? value : "";
      });
    },
  }, props.children);
}

export interface InputProps {
  readonly label: string;
  readonly name: string;
  readonly type?: "text" | "password";
  readonly autocomplete: "username" | "current-password" | "new-password" | "one-time-code" | "off";
  readonly inputmode?: "numeric";
  readonly pattern?: string;
  /** What the server takes at most; required, so that no field is left open-ended. */
  readonly maxlength: number;
  readonly minlength?: number;
  readonly value?: string;
  readonly readOnly?: boolean;
  readonly hint?: string;
  /** What to type here (D-458). */
  readonly tip: Text;
}

export function Input(props: InputProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  return note("div", props.tip, { className: "entry" }, [
    h("label", { for: id }, props.label),
    h("input", {
      id,
      name: props.name,
      type: props.type ?? "text",
      autocomplete: props.autocomplete,
      autocapitalize: "none",
      spellcheck: false,
      required: true,
      inputmode: props.inputmode,
      pattern: props.pattern,
      minLength: props.minlength,
      maxLength: props.maxlength,
      defaultValue: props.value,
      readOnly: props.readOnly,
      "aria-describedby": props.hint === undefined ? undefined : hintId,
    }),
    props.hint === undefined ? null : h("span", { id: hintId, className: "entry-hint" }, props.hint),
  ]);
}

// The sign-in API's limits (dashboard/api_types.py). The server's own rule for a new password is shorter and
// it says so itself: cutting a pasted one off here would set another password than the one kept.
export const MAX_NAME = 64;
export const MAX_PASSWORD_INPUT = 512;
export const MAX_CODE = 64;

/** A new password, typed once: it can be shown to check it. It takes more than the server's rule allows
 * (dashboard/auth/passwords.py): the browser would cut a pasted one without a word, the server says why not. */
export function NewPassword(props: { readonly label: string }) {
  const [shown, setShown] = useState(false);
  return h("div", { className: "new-password" }, [
    h(Input, { label: props.label, name: "password", type: shown ? "text" : "password", autocomplete: "new-password",
      minlength: MIN_PASSWORD, maxlength: MAX_PASSWORD_INPUT, hint: `At least ${MIN_PASSWORD} characters`,
      tip: "Your password: make it long and use it nowhere else. A password manager can make it." }),
    h(Tooltip, { text: "Check for typos: shows what you typed. Press again to hide it.", control: true,
      children: h("button", { type: "button", className: "link-button", "aria-pressed": shown ? "true" : "false",
        onClick: () => setShown(!shown) }, "Show password") }),
  ]);
}

/** The six digits of an authenticator app, with spaces anywhere (dashboard/auth/totp.py). */
export const APP_CODE_PATTERN = "(?: *[0-9]){6} *";
/** 16 base32 characters, any case, spaces and hyphens anywhere, 0 and 1 read as O and I
 * (dashboard/auth/recovery.py). */
export const RECOVERY_CODE_PATTERN = "(?:[\\- ]*[A-Za-z0-7]){16}[\\- ]*";

export function CodeInput() {
  return h(Input, { label: "6-digit code", name: "code", autocomplete: "one-time-code", inputmode: "numeric",
    pattern: APP_CODE_PATTERN, maxlength: MAX_CODE,
    tip: "The code your authenticator app shows now, so only your phone can sign in. It changes every half minute." });
}

export function RecoveryInput() {
  return h(Input, { label: "Recovery code", name: "code", autocomplete: "off", pattern: RECOVERY_CODE_PATTERN,
    maxlength: MAX_CODE, tip: say`Gets you in without your app: one ${kw("recoveryCode", "recovery code")}, each works once.` });
}

/** A yes or no as a button that fills while it is yes (guideline S2: no checkbox). The form reads it as
 * `name`: "on" while filled. */
export function Check(props: { readonly name: string; readonly label: string; readonly tip: Text;
  readonly onChange?: (checked: boolean) => void;
  /** Filled from the start. */
  readonly initial?: boolean }) {
  const [on, setOn] = useState(props.initial === true);
  return h(Fragment, null, [
    h(Tooltip, { text: props.tip, control: true, className: "tip-button tip-check", children: h("button", { type: "button",
      className: "option check", "aria-pressed": on ? "true" : "false", onClick: () => {
        setOn(!on);
        props.onChange?.(!on);
      } }, [props.label, h("svg", { className: "check-tick", viewBox: "0 0 18 18", "aria-hidden": "true" },
        h("path", { d: "M3 9.5l4 4 8-9", pathLength: "1" }))]) }),
    h("input", { type: "hidden", hidden: true, name: props.name, value: on ? "on" : "" }),
  ]);
}

/** A button that waits while something is being sent. It stays focusable (`disabled` would drop the
 * keyboard focus to the page) and does nothing meanwhile. */
export function Button(props: { readonly text: string; readonly onClick: () => void; readonly busy?: boolean | undefined;
  readonly quiet?: boolean; readonly label?: string; readonly tip: Text; readonly open?: boolean;
  /** A fixed name for its paint (flow.ts), where the words change with its state. */
  readonly spot?: string }) {
  return h(Tooltip, { text: props.tip, control: true, className: "tip-button", children: h("button", {
    type: "button",
    className: props.quiet === false ? "button" : "button button--quiet",
    "aria-label": props.label,
    "data-spot": props.spot,
    "aria-disabled": props.busy === true ? "true" : undefined,
    "aria-expanded": props.open === undefined ? undefined : props.open ? "true" : "false",
    onClick: () => {
      if (props.busy !== true) props.onClick();
    },
  }, props.text) });
}

export function Submit(props: { readonly text: string; readonly busy?: boolean | undefined; readonly tip: Text }) {
  return h(Tooltip, { text: props.tip, control: true, className: "tip-button", children: h("button",
    { type: "submit", className: "button", "aria-disabled": props.busy === true ? "true" : undefined }, props.text) });
}
