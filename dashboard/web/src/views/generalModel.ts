// Settings, Config (16_pages.md "Config", D-075, D-540, D-616) as plain data: what actions.settings() returns, which values differ
// from their default, which are not recommended and why (D-479), and changing, resetting and undoing.

import { kw, say, type Text } from "../glossary.ts";
import { visible } from "./visibility.ts";

export type Value = unknown;

export type SettingType = "number" | "auto|number" | "bool" | "boolean" | "enum" | "text" | "tz" | "window_days"
  | "component_days" | "login_rate" | "address_ranges" | "secret" | "group_map" | "path";

/** The part of one entry of actions.settings() that never changes. */
export interface Described {
  readonly key: string;
  readonly section: string;
  readonly type: string;
  readonly important: boolean;
  readonly default: Value;
  readonly min?: number;
  readonly max?: number;
  readonly choices?: readonly string[];
  readonly readonly?: boolean;
}

export interface Setting extends Described {
  readonly value: Value;
  /** The server's own line: the explanation of a setting the page has no text for yet. */
  readonly doc?: string;
  /** False: no person set this value (set-up or AFClaude did, or it can't be told); left out: not known. */
  readonly byYou?: boolean;
}

export const AUTO = "auto";

/** Whether two values are the same, whatever order an object's keys are in. */
export function same(a: Value, b: Value): boolean {
  if (a === b) return true;
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length
    && keys.every((key) => key in b && same((a as Record<string, Value>)[key], (b as Record<string, Value>)[key]));
}

export const differs = (setting: Setting): boolean => !same(setting.value, setting.default);

/** Set elsewhere, with the page that does it; found by the search, which leads there. */
export const ELSEWHERE: Readonly<Record<string, "hours" | "pause">> = {
  window_days: "hours", window_tz: "hours", reserve_threshold: "hours", last_mile_hours: "hours",
  automation_paused: "pause", automation_paused_reason: "pause",
};

/** Not in the dashboard at all (D-541): the server may still send them. */
export const GONE: ReadonlySet<string> = new Set(["pacing_min_gap", "auth_sign_in_ways"]);   // the Sign-in page has it

export const valuesOf = (settings: readonly Setting[]): Readonly<Record<string, Value>> =>
  Object.fromEntries(settings.map((setting) => [setting.key, setting.value]));

/** What Config shows with what is chosen (D-538): not what has its place elsewhere, nor what has no effect. */
export function onPage(settings: readonly Setting[]): readonly Setting[] {
  const values = valuesOf(settings);
  return settings.filter((setting) => !GONE.has(setting.key) && ELSEWHERE[setting.key] === undefined
    && visible(setting.key, values));
}

/** The types the page has a control for, or shows on the page that sets them. */
const CHANGEABLE: ReadonlySet<string> = new Set(["number", "auto|number", "bool", "enum", "text", "login_rate",
  "component_days", "address_ranges", "tz", "window_days"]);

/** Shown only: written by an action of its own, moved rather than changed (working_root), or of a type the page
 * can't change. */
export const fixed = (setting: Described): boolean => setting.readonly === true || setting.key === "working_root"
  || !CHANGEABLE.has(setting.type);

/** What "Changed by you" lists: away from its default, and not by someone else than a person. */
export const changedByYou = (setting: Setting): boolean => differs(setting) && setting.byYou !== false;

export const editable = (setting: Described): boolean => !fixed(setting) && ELSEWHERE[setting.key] === undefined;

/** A reset reaches what can be changed here and has a default to go back to ("unset" and none are not ones). */
export const resettable = (setting: Described): boolean => editable(setting)
  && setting.default !== null && setting.default !== "unset";

/** What a reset of these would change. */
export const toReset = (settings: readonly Setting[]): readonly Setting[] =>
  settings.filter((setting) => resettable(setting) && differs(setting));

// --- not recommended (D-479) ---------------------------------------------------------------------------------

export interface Unadvised {
  readonly key: string;
  /** `all`: every setting's value by key, for a rule that compares two. */
  readonly test: (value: Value, all: Readonly<Record<string, Value>>) => boolean;
  /** One sentence: what goes wrong. */
  readonly why: string;
}

const over = (limit: number) => (value: Value): boolean => typeof value === "number" && value > limit;
const under = (limit: number) => (value: Value): boolean => typeof value === "number" && value < limit;

export const UNADVISED: readonly Unadvised[] = [
  { key: "session_stop_pct", test: over(98),
    why: "At 99% the session can fill up before the hand-off is saved, and the next one pays to read everything again." },
  { key: "session_stop_pct", test: under(80),
    why: "More than a fifth of every session stays unused at night." },
  { key: "sprint_final_hour_pct", test: over(99),
    why: "At 100% the session locks until it resets, and the chat's cache can be lost." },
  { key: "sprint_keepwarm_min", test: over(49),
    why: "The cache lasts an hour, so this leaves little time if a ping is late." },
  { key: "last_stretch_target_pct", test: over(99),
    why: "At 100% your weekly limit is used up before its reset, with nothing left for you." },
  { key: "last_stretch_target_pct", test: under(95),
    why: "What is left of your weekly limit at its reset is lost." },
  { key: "last_mile_hours", test: (value) => value === 0,
    why: "With this off, whatever your weekly limit has left at its reset is lost." },
  { key: "pacing_session_cap", test: over(94),
    why: "Work can start into a nearly full session and stop again at once." },
  { key: "pacing_idle_min", test: under(15),
    why: "AFClaude may start during a short break of yours, and you share the same limits." },
  { key: "fillup_factor", test: under(1.01),
    why: "Without spare time, part of the session window stays unused when work goes slower than measured." },
  { key: "run_start_factor", test: (value) => typeof value === "number" && value > 0 && value < 1,
    why: "Below 1, work starts too late to use its session window." },
  { key: "usage_model", test: (value) => value === "linear",
    why: "Today's pace does not look ahead, so it can use more of your weekly limit than you want." },
  { key: "compaction_enabled", test: (value) => value === false,
    why: "Long chats then grow without limit, and every message in them costs more." },
  { key: "compaction_threshold_tokens", test: over(300_000),
    why: "Every message in a chat this long costs a lot of your usage." },
  { key: "compaction_threshold_tokens", test: under(100_000),
    why: "So early, chats are cut down all the time and lose track of their work." },
  { key: "stall_verify_minutes", test: over(60),
    why: "A chat that did not continue goes unnoticed for more than an hour." },
  { key: "host_disk_warn_gb", test: (value, all) => Number(value) <= Number(all["host_disk_fail_gb"]),
    why: "The warning then comes no earlier than the failure it should warn of." },
  { key: "proposal_alert_hours", test: over(168), why: "A waiting suggestion goes unnoticed for over a week." },
  { key: "log_retention_days", test: under(7),
    why: "After a few days there is nothing left to show why something failed." },
  { key: "restore_starts_paused", test: (value) => value === false,
    why: "A restored copy then starts working at once, on old information." },
  { key: "backup_keep", test: under(3), why: "There are few older states to go back to." },
  { key: "db_wal_retention_days", test: under(3), why: "A mistake noticed after a weekend can no longer be undone." },
  { key: "db_wal_alert_after_checks", test: over(10),
    why: "A broken safety copy then goes unnoticed for more than ten minutes." },
  { key: "db_wal_min_free_mb", test: under(256), why: "The disk can be full before you are warned." },
  { key: "auth_idle_timeout_min", test: over(120),
    why: "A browser you left open stays signed in for hours, for anyone who sits down at it." },
  { key: "auth_absolute_lifetime_h", test: over(48), why: "A stolen sign-in keeps working for days." },
  { key: "auth_remember_device_days", test: over(30),
    why: "Whoever gets hold of the device needs only the password for over a month." },
  { key: "auth_reauth_window_min", test: over(30),
    why: "Important changes then go through long after you last proved it is you." },
  { key: "auth_login_rate", test: (value) => Number((value as Record<string, number> | null)?.["account_failures"]) > 10,
    why: "So many tries make a password easier to guess." },
  { key: "project_create_by", test: (value) => value === "managers",
    why: "A project whose chats run on the server gives its Claude access to the whole server." },
  { key: "claude_config_mode", test: (value) => value === "shared",
    why: "AFClaude's chats then use your own Claude folder, with your settings and permissions." },
];

/** The reasons the values as they stand are not recommended, for one setting. */
export function unadvised(key: string, settings: readonly Setting[]): readonly string[] {
  const all = valuesOf(settings);
  return UNADVISED.filter((rule) => rule.key === key && key in all && rule.test(all[key], all)).map((rule) => rule.why);
}

// --- changing, resetting, undoing ----------------------------------------------------------------------------

/** Where a change was made, so that its "Saved" and "Undo" stand there: a setting's key, `group:<id>` or `all`. */
export type Place = string;

export interface Held {
  readonly settings: readonly Setting[];
  /** The last thing saved, with the values it replaced. */
  readonly done: { readonly at: Place; readonly what: string; readonly before: Readonly<Record<string, Value>> } | null;
  /** A change that was not saved, with a next step; it stays until dismissed or something else is tried. */
  readonly problem: { readonly at: Place; readonly text: string } | null;
}

export type Change =
  | { readonly kind: "set"; readonly key: string; readonly value: Value }
  | { readonly kind: "reset"; readonly keys: readonly string[]; readonly at: Place }
  | { readonly kind: "undo" }
  | { readonly kind: "dismiss" };

export const FAILED = "Not saved: the server did not answer. It is as before. Try again in a moment.";

/** What the server would refuse, said before it is asked; null: fine. */
export function refusal(setting: Described, value: Value): string | null {
  if (typeof value === "number" && setting.min !== undefined && setting.max !== undefined
    && !(value >= setting.min && value <= setting.max)) {
    return `Not saved: choose a number from ${setting.min} to ${setting.max}.`;
  }
  if (typeof value === "number" && !Number.isFinite(value)) return "Not saved: that is not a number.";
  if (setting.key === "backup_time" && !/^([01]\d|2[0-3]):[0-5]\d$/.test(String(value))) {
    return "Not saved: give a time such as 03:40.";
  }
  if (setting.key === "host_claude_tested_version" && !/^\d+(\.\d+)*$/.test(String(value))) {
    return "Not saved: give a version such as 2.1.";
  }
  return null;
}

/** The state after a change; `fails`: the server does not answer. */
export function apply(held: Held, change: Change, fails = false): Held {
  if (change.kind === "dismiss") return { ...held, problem: null };
  const at: Place = change.kind === "set" ? change.key : change.kind === "reset" ? change.at : held.done?.at ?? "all";
  const next = new Map<string, Value>();
  for (const setting of held.settings) {
    if (change.kind === "set" && setting.key === change.key && editable(setting)) {
      const why = refusal(setting, change.value);
      if (why !== null) return { ...held, done: null, problem: { at, text: why } };
      if (!same(setting.value, change.value)) next.set(setting.key, change.value);
    } else if (change.kind === "reset" && change.keys.includes(setting.key) && resettable(setting)
      && differs(setting)) {
      next.set(setting.key, setting.default);
    } else if (change.kind === "undo" && held.done !== null && setting.key in held.done.before) {
      next.set(setting.key, held.done.before[setting.key]);
    }
  }
  if (next.size === 0) return { ...held, problem: null };
  if (fails) return { ...held, done: null, problem: { at, text: FAILED } };
  const before = Object.fromEntries(held.settings.filter((setting) => next.has(setting.key))
    .map((setting) => [setting.key, setting.value]));
  const settings = held.settings.map((setting) => next.has(setting.key)
    ? { ...setting, value: next.get(setting.key) } : setting);
  const what = change.kind === "reset" ? `Reset ${next.size} setting${next.size === 1 ? "" : "s"}.` : "Saved.";
  return { settings, problem: null, done: change.kind === "undo" ? null : { at, what, before } };
}

// --- categories ----------------------------------------------------------------------------------------------

export interface Group {
  readonly id: string;
  readonly name: string;
  /** What its settings are for. */
  readonly about: Text;
  readonly settings: readonly Setting[];
}

export interface Category {
  readonly id: string;
  readonly name: string;
  readonly about: Text;
  /** Its settings in the order shown; the job time limits are all `runner_timeout_*`, in the server's order. */
  readonly keys: readonly string[];
}

/** By what a person wants to do (D-616): what one is likely to change comes first, the technical last. Those
 * set elsewhere are in here too, so that the search finds them. */
export const CATEGORIES: readonly Category[] = [
  { id: "usage", name: "Your usage", about: "How much of your Claude usage AFClaude takes, and how much stays yours.",
    keys: ["session_stop_pct", "last_stretch_target_pct", "reserve_threshold", "last_mile_hours", "usage_model",
      "pacing_session_cap", "projection_threshold", "cutoff_after_window_hours", "stage_share",
      "usage_abnormal_periods"] },
  { id: "when", name: "When it works", about: "When AFClaude starts work, and how it stays out of your way.",
    keys: ["automation_paused", "automation_paused_reason", "window_days", "window_tz", "pacing_idle_min",
      "pacing_last_mile_yield", "fillup_enabled", "fillup_factor", "run_start_factor", "window_ping",
      "runner_start_catchup"] },
  { id: "sprint", name: "Using up your week",
    about: say`For a ${kw("sprint", "sprint")}: how it ends, how hard it works and where it holds back.`,
    keys: ["sprint_end_mode", "sprint_final_hour_pct", "sprint_session_stop_pct", "sprint_keepwarm_min",
      "sprint_resume_wait_min"] },
  { id: "chats", name: "Your chats", about: "Where chats run, how you follow them and when you are told about them.",
    keys: ["remote_control_task_manager", "remote_control_continue", "remote_control_review", "remote_control_test",
      "chat_places", "chat_place_default", "ui_chat_reset_hours", "proposal_alert_hours"] },
  { id: "tidy", name: "Long and idle chats", about: "Keeps chats cheap and tidy: clearing, closing and going on.",
    keys: ["compaction_enabled", "compaction_threshold_tokens", "cleanup_finished_grace_minutes",
      "cleanup_idle_hours", "stall_take_over_idle", "stall_verify_minutes"] },
  { id: "auth", name: "Signing in", about: "Keeps others out: how long you stay signed in and when you are asked again.",
    keys: ["auth_remember_device_days", "auth_idle_timeout_min", "auth_absolute_lifetime_h",
      "auth_reauth_window_min", "auth_max_sessions_per_user", "auth_login_rate", "auth_mds_max_age_days",
      "auth_trusted_proxies", "project_create_by"] },
  { id: "copies", name: "Safety copies", about: "So your data survives: what is copied, when, and how long it stays.",
    keys: ["backup_time", "backup_keep", "backup_weekly_day", "restore_starts_paused", "db_wal_retention_days",
      "db_wal_archive_max_mb", "db_wal_min_free_mb", "db_wal_max_mb", "db_wal_lag_alert_s",
      "db_wal_alert_after_checks"] },
  { id: "disk", name: "Disk and records", about: "So the disk doesn't fill: how long records stay and when you are warned.",
    keys: ["log_retention_days", "log_retention_overrides", "picture_retention_days", "runner_runs_retention_days",
      "host_disk_warn_gb", "host_disk_fail_gb"] },
  { id: "sso", name: "Sign-in service", about: "Signing in through your own sign-in service. It is set up on the server.",
    keys: ["auth_oidc_enabled", "auth_oidc_label", "auth_oidc_issuer", "auth_oidc_client_id",
      "auth_oidc_client_secret", "auth_oidc_scopes", "auth_oidc_groups_claim", "auth_oidc_group_map",
      "auth_oidc_backchannel_logout"] },
  { id: "server", name: "Claude and server", about: "Set once: your plan, the folders AFClaude uses and what it was tried with.",
    keys: ["claude_plan", "session_hours", "claude_config_mode", "owner_session_continuation",
      "claude_transcript_retention_days", "working_root", "working_root_origin", "host_claude_tested_version",
      "memory_session_mb", "memory_total_mb", "memory_floor_mb", "memory_procs"] },
  { id: "limits", name: "Job time limits", about: "So a stuck job can't hang for ever: how long each background job may take.",
    keys: [] },
];

/** Where a setting the server has and this page has no place for yet stands, so that none is left out. */
const OTHER: Category = { id: "other", name: "Other", about: "Settings that have no group of their own yet.", keys: [] };

export function groupOf(setting: Described): string {
  if (setting.key.startsWith("runner_timeout_")) return "limits";
  return (CATEGORIES.find((category) => category.keys.includes(setting.key)) ?? OTHER).id;
}

/** Each setting given in its category, in the category's order; a category with none is left out. */
export function grouped(settings: readonly Setting[]): readonly Group[] {
  return [...CATEGORIES, OTHER].map(({ id, name, about, keys }) => ({ id, name, about,
    settings: settings.filter((setting) => groupOf(setting) === id)
      .sort((one, other) => keys.indexOf(one.key) - keys.indexOf(other.key)) }))
    .filter((group) => group.settings.length > 0);
}
