// What a repeating project does and when (D-486, D-487): only on a press of its Run button, or regularly on
// chosen days, and its steps. The same two controls when the project is made and in its settings. The days
// are asked only where it runs regularly (D-538).
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { DAY_NAMES, DAYS, shortDay, type Day } from "./hoursModel.ts";
import { scheduleWords, type Schedule } from "./projectTypes.ts";

/** What "Regularly" starts with. */
export const FIRST_SCHEDULE: Schedule = { days: ["mon"], every: 1 };

function Choice(props: { readonly label: string; readonly name?: string; readonly tip: string; readonly on: boolean;
  readonly disabled?: boolean; readonly press: () => void }) {
  return h(Tooltip, { text: props.tip, control: true, className: "fe-choice-wrap",
    children: h("button", { type: "button", className: "fe-choice flow", "aria-pressed": props.on ? "true" : "false",
      "aria-label": props.name, disabled: props.disabled, onClick: props.press }, props.label) });
}

export function WhenItRuns(props: { readonly value: Schedule | null; readonly onChange: (next: Schedule | null) => void }) {
  const { value, onChange } = props;
  const toggle = (day: Day) => (): void => {
    const on = value!.days.includes(day);
    onChange({ ...value!, days: DAYS.filter((other) => other === day ? !on : value!.days.includes(other)) });
  };
  return h("div", { className: "fe-when", role: "group", "aria-label": "When it runs" }, [
    h("div", { className: "fe-row", role: "group", "data-one": true, "aria-label": "How it starts" }, [
      h(Choice, { label: "Regularly", tip: "It starts by itself, on the days you choose.", on: value !== null,
        press: () => { if (value === null) onChange(FIRST_SCHEDULE); } }),
      h(Choice, { label: "On a button press", tip: "It never starts by itself: only when somebody presses Run.",
        on: value === null, press: () => onChange(null) }),
    ]),
    value === null ? null : h("div", { key: "days", className: "fe-days", role: "group", "aria-label": "Days" },
      DAYS.map((day) => {
        const on = value.days.includes(day);
        const last = on && value.days.length === 1;
        return h(Choice, { key: day, label: shortDay(day), name: DAY_NAMES[day], on, disabled: last,
          tip: last ? "It needs at least one day." : `${on ? "Leaves out" : "Adds"} the ${DAY_NAMES[day]} night.`,
          press: toggle(day) });
      })),
    value === null ? null : h("div", { key: "every", className: "fe-row", role: "group", "data-one": true,
      "aria-label": "How often" }, ([1, 2] as const).map((every) => h(Choice, { key: every,
      label: every === 1 ? "Every week" : "Every second week", on: value.every === every,
      tip: every === 1 ? "On those days of each week." : "On those days of one week, then a week off.",
      press: () => onChange({ ...value, every }) }))),
    h("p", { key: "said", className: "fe-said", "aria-live": "polite" },
      value === null ? "Runs when you press Run." : `${scheduleWords(value)}.`),
  ]);
}

/** One step's words, taken over when the box is left or Enter is pressed; an emptied one keeps the old. */
function StepName(props: { readonly value: string; readonly number: number; readonly onSave: (next: string) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = (): void => {
    const next = draft?.trim() ?? "";
    if (next !== "" && next !== props.value) props.onSave(next);
    setDraft(null);
  };
  return h(Tooltip, { text: "The step, in your words. Change it here.", control: true, className: "fe-name",
    children: h("input", { type: "text", maxLength: 120, value: draft ?? props.value,
      "aria-label": `Step ${props.number}`,
      onInput: (event: Event) => setDraft((event.target as HTMLInputElement).value),
      onBlur: save,
      onKeyDown: (event: KeyboardEvent) => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          save();
        } else if (event.key === "Escape") setDraft(null);
      },
    }) });
}

export function StepsEditor(props: { readonly steps: readonly string[];
  readonly onChange: (next: string[]) => void;
  /** A made project keeps one step at least. */
  readonly keep?: number }) {
  const { steps, onChange, keep = 0 } = props;
  const [added, setAdded] = useState("");
  const add = (): void => {
    const next = added.trim();
    if (next === "") return;
    onChange([...steps, next]);
    setAdded("");
  };
  const move = (from: number, by: number): void => {
    const next = [...steps];
    next.splice(from + by, 0, ...next.splice(from, 1));
    onChange(next);
  };
  const small = (mark: string, name: string, tip: string, disabled: boolean, press: () => void) => h(Tooltip, {
    text: tip, control: true, children: h("button", { type: "button", className: "fe-small", "aria-label": name,
      disabled, onClick: press }, mark) });
  return h("div", { className: "fe-steps" }, [
    h("ol", { key: "list" }, steps.map((step, at) => h("li", { key: `${at} ${step}` }, [
      h("b", null, String(at + 1)),
      h(StepName, { value: step, number: at + 1,
        onSave: (next) => onChange(steps.map((other, index) => index === at ? next : other)) }),
      small("↑", `Step ${at + 1} earlier`, "Does this step before the one above.", at === 0, () => move(at, -1)),
      small("↓", `Step ${at + 1} later`, "Does this step after the one below.", at === steps.length - 1,
        () => move(at, 1)),
      small("×", `Remove step ${at + 1}`, steps.length <= keep ? "The last step stays." : "Takes this step out.",
        steps.length <= keep, () => onChange(steps.filter((_, index) => index !== at))),
    ]))),
    h("div", { key: "add", className: "fe-add" }, [
      h(Tooltip, { text: "A further step, done after the others.", control: true, className: "fe-name",
        children: h("input", { type: "text", maxLength: 120, value: added, placeholder: "Add a step",
          "aria-label": "New step",
          onInput: (event: Event) => setAdded((event.target as HTMLInputElement).value),
          // Enter adds the step, and never creates the project the box may stand in
          onKeyDown: (event: KeyboardEvent) => {
            if (event.key === "Enter" && !event.isComposing) {
              event.preventDefault();
              add();
            }
          },
        }) }),
      h(Tooltip, { text: added.trim() === "" ? "Write the step first." : "Adds it at the end.", control: true,
        children: h("button", { type: "button", className: "button button--quiet",
          "aria-disabled": added.trim() === "" ? "true" : undefined, onClick: add }, "Add") }),
    ]),
  ]);
}
