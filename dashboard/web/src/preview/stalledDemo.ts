// The Stopped page over made-up data: the actions change it here.
import { h } from "preact";
import { useState } from "preact/hooks";
import { StalledPage, type StalledActions, type StalledData } from "../views/stalled.ts";
import type { Rule, Stopped, Verdict } from "../views/stalledModel.ts";

export const STALLED_STATES = [
  { id: "normal", label: "normal" },
  { id: "empty", label: "nothing stopped" },
  { id: "many", label: "many" },
  { id: "wrong", label: "saving fails" },
  { id: "guest", label: "not the owner" },
] as const;
export type StalledState = typeof STALLED_STATES[number]["id"];

export const FAILED = "Not saved: the server did not answer. Nothing changed. Try again in a moment.";

const MINUTE = 60_000;

function written(now: string): readonly Stopped[] {
  const at = (minutes: number): string => new Date(Date.parse(now) + minutes * MINUTE).toISOString();
  const chat = (id: string, title: string, folder: string, stopped: number, reset: number,
    more: Partial<Stopped> = {}): Stopped => ({ id, title, folder, stoppedAt: at(-stopped), resetAt: at(reset),
    own: false, remote: false, decision: null, ...more });
  return [
    chat("a", "Sort the holiday photos by place", "~/photos", 25, 95),
    chat("b", "Why does the invoice export drop the last line?", "~/code/invoices", 70, 95),
    chat("c", "Draft the letter to the landlord", "~/notes", 190, -10),
    chat("d", "Add dark mode to the recipe page", "~/code/recipes", 300, 95, { decision: "continue" }),
    chat("e", "Rename every file in the archive", "~/scratch", 1500, -800),
    chat("f", "Plan the move week by week", "~/notes", 2900, -2000, { remote: true }),
    chat("g", "Watering reminders skip empty beds", "~/AFClaude-work/garden", 40, 95, { own: true }),
  ];
}

const RULES: readonly Rule[] = [{ id: 1, scope: "project", match: "~/scratch", decision: "ignore" }];

export function stalledSample(state: StalledState, now: string, timeZone: string, paused: boolean): StalledData {
  const some = written(now);
  const chats = state === "empty" ? [] : state !== "many" ? some
    : Array.from({ length: 60 }, (_, k): Stopped => {
      const base = some[k % some.length]!;
      return { ...base, id: `${base.id}${k}`, title: `${base.title} (${k + 1})`,
        stoppedAt: new Date(Date.parse(now) - (k + 1) * 47 * MINUTE).toISOString() };
    });
  return { now, timeZone, chats, rules: state === "empty" ? [] : RULES, paused, problem: null, removed: null };
}

export type StalledAction =
  | { readonly kind: "decide"; readonly id: string; readonly verdict: Verdict | null }
  | { readonly kind: "addRule"; readonly folder: string; readonly verdict: Verdict }
  | { readonly kind: "removeRule"; readonly id: number }
  | { readonly kind: "restoreRule" }
  | { readonly kind: "dismiss" };

export function applyStalled(data: StalledData, action: StalledAction, fails = false): StalledData {
  if (action.kind === "dismiss") return { ...data, problem: null };
  if (fails) return { ...data, problem: FAILED };
  const next = { ...data, problem: null, removed: null };
  if (action.kind === "decide") {
    // a rule that says the same stays; taking an answer back under a rule leaves the rule's
    return { ...next, chats: data.chats.map((chat) =>
      chat.id === action.id ? { ...chat, decision: action.verdict } : chat) };
  }
  if (action.kind === "addRule") {
    const id = Math.max(0, ...data.rules.map((rule) => rule.id)) + 1;
    // the same folder again replaces its rule (store.add_rule)
    return { ...next, rules: [...data.rules.filter((rule) => rule.match !== action.folder),
      { id, scope: "project", match: action.folder, decision: action.verdict }] };
  }
  if (action.kind === "removeRule") {
    return { ...next, rules: data.rules.filter((rule) => rule.id !== action.id),
      removed: data.rules.find((rule) => rule.id === action.id) ?? null };
  }
  return data.removed === null ? data : { ...next, rules: [...data.rules, data.removed] };
}

export function StalledDemo(props: { readonly state: StalledState; readonly now: string; readonly timeZone: string;
  readonly paused: boolean }) {
  const [data, setData] = useState(() => stalledSample(props.state, props.now, props.timeZone, props.paused));
  const act = (action: StalledAction): void =>
    setData((current) => applyStalled(current, action, props.state === "wrong"));
  const actions: StalledActions = {
    decide: (id, verdict) => act({ kind: "decide", id, verdict }),
    addRule: (folder, verdict) => act({ kind: "addRule", folder, verdict }),
    removeRule: (id) => act({ kind: "removeRule", id }),
    restoreRule: () => act({ kind: "restoreRule" }),
    dismiss: () => act({ kind: "dismiss" }),
  };
  return h(StalledPage, { data: { ...data, paused: props.paused }, actions });
}
