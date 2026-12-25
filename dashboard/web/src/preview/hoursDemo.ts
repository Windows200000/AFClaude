// The Hours page over made-up data: the actions change it here, and each can be taken back.
import { h } from "preact";
import { useState } from "preact/hooks";
import { demoUsageModel } from "./generalDemo.ts";
import { Hours, type Amount, type HoursActions, type HoursData } from "../views/hours.ts";
import { DAYS, DEFAULT_WEEK, everyDay, type Span, type Usual, type Week } from "../views/hoursModel.ts";

export const HOURS_STATES = [
  { id: "normal", label: "normal" },
  { id: "empty", label: "every day off" },
  { id: "many", label: "every day different" },
  { id: "wrong", label: "saving fails" },
  { id: "guest", label: "not the owner" },
] as const;
export type HoursState = typeof HOURS_STATES[number]["id"];

const HOUR = 60;
const WORKDAY: readonly Span[] = [[8 * HOUR, 12 * HOUR], [17 * HOUR, 22.5 * HOUR]];
const USUAL = Object.fromEntries(DAYS.map((day) => [day, day === "fri" ? [[8 * HOUR, 12 * HOUR], [17 * HOUR, 25 * HOUR]]
  : day === "sat" || day === "sun" ? [[10 * HOUR, 20 * HOUR]] : WORKDAY])) as unknown as Usual;

export const MIXED: Week = {
  mon: { start: 23 * HOUR, n: 2 }, tue: { start: 23 * HOUR, n: 2 }, wed: { start: 22.5 * HOUR, n: 2 },
  thu: { start: 23 * HOUR, n: 1 }, fri: { start: 28 * HOUR, n: 2 }, sat: { start: 26 * HOUR, n: 1 }, sun: null,
};
/** Seven different ones, some long, one over the owner's own day. */
const MANY: Week = {
  mon: { start: 23 * HOUR, n: 2 }, tue: { start: 22 * HOUR, n: 2 }, wed: { start: 23.5 * HOUR, n: 1 },
  thu: { start: 9 * HOUR, n: 2 }, fri: { start: 24.5 * HOUR, n: 2 }, sat: { start: 23 * HOUR, n: 3 },
  sun: { start: 27 * HOUR, n: 1 },
};

const FIGURES: HoursData["figures"] = {
  kept: 13, lastHours: 9,
  session: "A full session has cost 11 to 15% of your week lately.",
  miss: "Over the last 8 weeks the forecast was off by 6% of a week on average.",
};
const PAST: HoursData["past"] = {
  sat: "Last Saturday: worked until 07, two steps of Garden planner done.",
  sun: "Last Sunday: did not start, your week had no room for a full session.",
};

export const FAILED = "Not saved: the server did not answer. Your hours are as before. Try again in a moment.";

export interface HeldHours {
  readonly data: HoursData;
  readonly before: HoursData | null;
}

export function hoursSample(state: HoursState, now: string, timeZone: string, paused: boolean): HoursData {
  const week = state === "empty" ? everyDay(null) : state === "many" ? MANY : state === "normal" ? MIXED : DEFAULT_WEEK;
  return { now, timeZone, week, usual: USUAL, paused, usageModel: "pacing", kept: "auto", lastHours: "auto", figures: FIGURES,
    past: state === "empty" ? {} : PAST, problem: null, done: null };
}

export type HoursAction =
  | { readonly kind: "set"; readonly week: Week; readonly what: string }
  | { readonly kind: "keep"; readonly key: "kept" | "lastHours"; readonly value: Amount }
  | { readonly kind: "zone"; readonly timeZone: string }
  | { readonly kind: "undo" }
  | { readonly kind: "dismiss" };

export function applyHours(held: HeldHours, action: HoursAction, fails = false): HeldHours {
  if (action.kind === "undo") return held.before === null ? held : { data: held.before, before: null };
  if (action.kind === "dismiss") return { ...held, data: { ...held.data, problem: null } };
  if (fails) return { ...held, data: { ...held.data, problem: FAILED, done: null } };
  const data = { ...held.data, problem: null, done: null };
  if (action.kind === "keep") {
    return { data: { ...data, [action.key]: action.value, done: "Changed." }, before: data };
  }
  return action.kind === "set" ? { data: { ...data, week: action.week, done: action.what }, before: data }
    : { data: { ...data, timeZone: action.timeZone, done: `Times are now in ${action.timeZone}.` }, before: data };
}

export function HoursDemo(props: { readonly state: HoursState; readonly now: string; readonly timeZone: string;
  readonly paused: boolean }) {
  const [held, setHeld] = useState<HeldHours>(() =>
    ({ data: hoursSample(props.state, props.now, props.timeZone, props.paused), before: null }));
  const act = (action: HoursAction): void =>
    setHeld((current) => applyHours(current, action, props.state === "wrong"));
  const actions: HoursActions = {
    set: (week, what) => act({ kind: "set", week, what }),
    keep: (key, value) => act({ kind: "keep", key, value }),
    zone: (timeZone) => act({ kind: "zone", timeZone }),
    undo: () => act({ kind: "undo" }),
    dismiss: () => act({ kind: "dismiss" }),
  };
  return h(Hours, { data: { ...held.data, paused: props.paused, usageModel: demoUsageModel() }, actions });
}
