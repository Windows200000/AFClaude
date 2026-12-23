// The form pieces of the sign-in, setup and account screens. Inputs are uncontrolled: what is
// typed (passwords, one-time codes) stays in the form until it is sent and is kept nowhere else.
import { h, type ComponentChildren } from "preact";
import { useId, useState } from "preact/hooks";

/** The password rule the server enforces (dashboard/auth/passwords.py). */
export const MIN_PASSWORD = 12;

/** Why a sign-in, setup or account step failed. `wrong` never says which part was wrong. */
export type Failure =
  | { readonly kind: "wrong" }
  | { readonly kind: "locked"; readonly minutes: number }
  | { readonly kind: "expired" }
  | { readonly kind: "away" };

export function failureText(failure: Failure, wrong: string): string {
  switch (failure.kind) {
    case "wrong": return wrong;
    case "locked": return `Too many tries. Try again in ${failure.minutes} minutes.`;
    case "expired": return "That took too long. Start over.";
    case "away": return "Can't reach AFClaude. Try again.";
  }
}

export function ErrorText(props: { readonly text: string | null }) {
  return props.text === null ? null : h("p", { className: "form-error", role: "alert" }, props.text);
}

export type FormValues = (name: string) => string;

/** A form that is only ever sent by script. `post` keeps what was typed out of the address bar
 * even if the script failed. */
export function Form(props: { readonly onSend: (value: FormValues) => void; readonly children: ComponentChildren;
  readonly label?: string }) {
  return h("form", {
    className: "form",
    method: "post",
    "aria-label": props.label,
    onSubmit: (event: Event) => {
      event.preventDefault();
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

export function Submit(props: { readonly text: string; readonly busy?: boolean }) {
  return h("button", { type: "submit", className: "button", disabled: props.busy === true }, props.text);
}
