// The form pieces of the sign-in, setup and account screens. Inputs are uncontrolled: what is
// typed (passwords, one-time codes) stays in the form, is emptied once the answer to it arrives and is
// kept nowhere else.
import { h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef, useState } from "preact/hooks";

/** The password rule the server enforces (dashboard/auth/passwords.py). */
export const MIN_PASSWORD = 12;

/** Why a sign-in, setup or account step failed. `wrong` never says which part was wrong. */
export type Failure =
  | { readonly kind: "wrong" }
  | { readonly kind: "locked"; readonly minutes: number }
  | { readonly kind: "expired" }
  | { readonly kind: "away" };

/** What came back for what a form sent. A new object each time, so that the same refusal twice is
 * noticed twice. A refusal of a name or password carries the server's own sentence. */
export type Reply =
  | Failure
  | { readonly kind: "refused"; readonly message: string }
  | { readonly kind: "changed" };

export function failureText(failure: Failure, wrong: string): string {
  switch (failure.kind) {
    case "wrong": return wrong;
    case "locked": return `Too many tries. Try again in ${failure.minutes} minutes.`;
    case "expired": return "That took too long. Start over.";
    case "away": return "Can't reach AFClaude. Try again.";
  }
}

/** The error of a step. `of` is the answer it came from: a new one puts in a new element, so a screen
 * reader says it again even when the words are the same. */
export function ErrorText(props: { readonly text: string | null; readonly of?: object | null }) {
  const seen = useRef<{ of: object | null; count: number }>({ of: null, count: 0 });
  const of = props.of ?? null;
  if (of !== seen.current.of) seen.current = { of, count: seen.current.count + 1 };
  return props.text === null ? null
    : h("p", { key: seen.current.count, className: "form-error", role: "alert" }, props.text);
}

export type FormValues = (name: string) => string;

const SECRETS: readonly string[] = ["password", "current", "code"];

/** Empties the passwords and codes an answer has used up, and after a refusal goes to the first of
 * them. A server that couldn't be reached used nothing: what was typed stays for another try. */
function clearSecrets(form: HTMLFormElement, reply: Reply): void {
  if (reply.kind === "away") return;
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
      const data = new FormData(form);
      props.onSend((name) => {
        const value = data.get(name);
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
  readonly minlength?: number;
  readonly value?: string;
  readonly readOnly?: boolean;
  readonly hint?: string;
}

export function Input(props: InputProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  return h("div", { className: "entry" }, [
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
      defaultValue: props.value,
      readOnly: props.readOnly,
      "aria-describedby": props.hint === undefined ? undefined : hintId,
    }),
    props.hint === undefined ? null : h("span", { id: hintId, className: "entry-hint" }, props.hint),
  ]);
}

/** A new password, typed once: it can be shown to check it. */
export function NewPassword(props: { readonly label: string }) {
  const [shown, setShown] = useState(false);
  return h("div", { className: "new-password" }, [
    h(Input, { label: props.label, name: "password", type: shown ? "text" : "password", autocomplete: "new-password",
      minlength: MIN_PASSWORD, hint: `At least ${MIN_PASSWORD} characters` }),
    h("button", { type: "button", className: "link-button", "aria-pressed": shown ? "true" : "false",
      onClick: () => setShown(!shown) }, "Show password"),
  ]);
}

/** The six digits of an authenticator app. */
export function CodeInput() {
  return h(Input, { label: "6-digit code", name: "code", autocomplete: "one-time-code", inputmode: "numeric",
    pattern: "[0-9 ]{6,7}" });
}

export function Check(props: { readonly name: string; readonly label: string;
  readonly onChange?: (checked: boolean) => void }) {
  return h("label", { className: "check" }, [
    h("input", {
      type: "checkbox",
      name: props.name,
      onChange: (event: Event) => {
        if (event.target instanceof HTMLInputElement) props.onChange?.(event.target.checked);
      },
    }),
    h("span", null, props.label),
  ]);
}

/** A button that waits while something is being sent. It stays focusable (`disabled` would drop the
 * keyboard focus to the page) and does nothing meanwhile. */
export function Button(props: { readonly text: string; readonly onClick: () => void; readonly busy?: boolean | undefined;
  readonly quiet?: boolean; readonly label?: string }) {
  return h("button", {
    type: "button",
    className: props.quiet === false ? "button" : "button button--quiet",
    "aria-label": props.label,
    "aria-disabled": props.busy === true ? "true" : undefined,
    onClick: () => {
      if (props.busy !== true) props.onClick();
    },
  }, props.text);
}

export function Submit(props: { readonly text: string; readonly busy?: boolean | undefined }) {
  return h("button", { type: "submit", className: "button",
    "aria-disabled": props.busy === true ? "true" : undefined }, props.text);
}
