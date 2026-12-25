// What the Notes page shows (design F9): what happened in the last run, what comes next, and each project's
// progress, goals and reports to read. The preview fills it with made-up data; 6c swaps it for the API's types,
// where a report arrives as sanitised HTML instead of blocks.
import type { Message, Project, Role } from "./types.ts";

export interface LastRun {
  readonly from: string;
  readonly to: string;
  readonly projects: readonly {
    readonly project: string;
    readonly done: readonly string[];
    /** What did not get done and why; null: nothing was in the way. */
    readonly stuck: string | null;
  }[];
}

export interface Upcoming {
  readonly project: string;
  readonly what: string;
}

export interface Progress {
  readonly id: string;
  readonly project: string;
  readonly at: string;
  readonly text: string;
}

export type GoalState = "done" | "doing" | "open";

export interface Goal {
  readonly id: string;
  readonly project: string;
  readonly text: string;
  readonly state: GoalState;
}

export type Block = { readonly heading: string } | { readonly text: string } | { readonly list: readonly string[] };

export interface Report {
  readonly id: string;
  readonly project: string;
  readonly title: string;
  readonly at: string;
  readonly blocks: readonly Block[];
}

/** A notice the reader has put away (D-365). */
export interface PastNotice {
  readonly id: string;
  readonly project: string | null;
  readonly title: string;
  readonly text: string;
  readonly at: string;
  readonly replies: readonly Message[];
}

export interface NotesData {
  readonly now: string;
  readonly timeZone: string;
  readonly role: Role;
  readonly projects: readonly Project[];
  readonly lastRun: LastRun | null;
  /** When work starts next; null: not known. */
  readonly nextAt: string | null;
  readonly next: readonly Upcoming[];
  readonly progress: readonly Progress[];
  readonly goals: readonly Goal[];
  readonly reports: readonly Report[];
  readonly past: readonly PastNotice[];
}

/** "Today", "Yesterday", else the weekday and date, in the reader's time zone. */
export function dayName(at: string, now: string, timeZone: string): string {
  const day = (instant: string): string =>
    new Intl.DateTimeFormat("en-CA", { timeZone, dateStyle: "short" }).format(new Date(instant));
  const days = Math.round((Date.parse(day(now)) - Date.parse(day(at))) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", timeZone })
    .format(new Date(at));
}

/** Entries grouped by their day, the newest day and entry first. */
export function byDay<T extends { readonly at: string }>(items: readonly T[], now: string, timeZone: string):
  readonly { readonly day: string; readonly items: readonly T[] }[] {
  const groups: { day: string; items: T[] }[] = [];
  for (const item of [...items].sort((a, b) => Date.parse(b.at) - Date.parse(a.at))) {
    const day = dayName(item.at, now, timeZone);
    if (groups.at(-1)?.day !== day) groups.push({ day, items: [] });
    groups.at(-1)!.items.push(item);
  }
  return groups;
}

/** In work first, then open, then done: what moves is read first. */
export const GOAL_ORDER: readonly GoalState[] = ["doing", "open", "done"];
