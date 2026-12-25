// Settings, General over made-up data: the registry's entries with values filled in here; changes, resets and
// their undo happen in the page's state.
import { h } from "preact";
import { useState } from "preact/hooks";
import { GeneralSettings, type GeneralActions, type GeneralData, type GeneralProps } from "../views/general.ts";
import { apply, type Change, type Held, type Setting, type Value } from "../views/generalModel.ts";
import { REGISTRY } from "./settingsRegistry.ts";

export const GENERAL_STATES = [
  { id: "normal", label: "normal" },
  { id: "default", label: "all at default" },
  { id: "unadvised", label: "not advised values" },
  { id: "wrong", label: "saving fails" },
  { id: "editor", label: "as editor" },
  { id: "viewer", label: "as viewer" },
] as const;
export type GeneralState = typeof GENERAL_STATES[number]["id"];

/** What an install has that never counts as changed by the owner: what set-up wrote. */
const SET_UP: Readonly<Record<string, Value>> = {
  working_root: "/work/afclaude", working_root_origin: "setup",
};

const CHANGED: Readonly<Record<string, Value>> = {
  claude_plan: "team", last_mile_hours: 12, session_stop_pct: 92, pacing_idle_min: 30, auth_idle_timeout_min: 60,
  log_retention_overrides: { host_exec: 14 }, backup_time: "02:30",
};

const UNWISE: Readonly<Record<string, Value>> = {
  ...CHANGED, session_stop_pct: 99, last_mile_hours: 0, last_stretch_target_pct: 100, compaction_enabled: false,
  auth_idle_timeout_min: 240, backup_keep: 1, claude_config_mode: "shared",
};

export function generalSample(state: GeneralState, paused: boolean): readonly Setting[] {
  const values = { ...SET_UP, ...(state === "default" ? { claude_plan: "team" }
    : state === "unadvised" ? UNWISE : CHANGED) };
  return REGISTRY.map((entry) => ({ ...entry, value: entry.key === "automation_paused" ? paused
    : entry.key === "automation_paused_reason" ? (paused ? "Paused by hand." : "")
      : entry.key in values ? values[entry.key] : structuredClone(entry.default) }));
}

/** How the week is judged as last chosen on General: the Hours demo follows it. */
let judged = "pacing";
export const demoUsageModel = (): string => judged;

export function GeneralDemo(props: { readonly state: GeneralState; readonly mayEdit: boolean;
  readonly paused: boolean; readonly hours: GeneralProps["hours"] }) {
  const [held, setHeld] = useState<Held>(() =>
    ({ settings: generalSample(props.state, props.paused), done: null, problem: null }));
  const act = (change: Change): void => setHeld((current) => apply(current, change, props.state === "wrong"));
  const actions: GeneralActions = {
    set: (key, value) => act({ kind: "set", key, value }),
    reset: (keys, at) => act({ kind: "reset", keys, at }),
    undo: () => act({ kind: "undo" }),
    dismiss: () => act({ kind: "dismiss" }),
  };
  judged = String(held.settings.find((setting) => setting.key === "usage_model")!.value);
  const data: GeneralData = { ...held, mayEdit: props.mayEdit,
    // the pause switch is the app's own: the value follows it
    settings: held.settings.map((setting) => setting.key === "automation_paused"
      ? { ...setting, value: props.paused } : setting) };
  return h(GeneralSettings, { data, actions, hours: props.hours });
}
