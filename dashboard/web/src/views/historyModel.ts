// What the History page shows (F12): one record for each write (D-154), as the server words it. A secret's value
// is never part of a record.
import type { Role } from "./types.ts";

export interface HistoryProject {
  /** Highlighted on Priority (D-503): it looks leaky wherever it is shown. */
  readonly highlighted?: boolean;
  readonly id: string;
  readonly name: string;
  readonly color: string;
}

/** A person, a Claude chat (task-manager, helper or a session through MCP), or AFClaude's own runners. */
export type ActorKind = "person" | "chat" | "app";

export interface Actor {
  readonly kind: ActorKind;
  readonly name: string;
}

export type Detail =
  | { readonly kind: "values"; readonly before: string; readonly after: string }
  | { readonly kind: "secret" };

export type Undo =
  /** `does`: what undoing it will do, in one sentence. */
  | { readonly can: true; readonly does: string }
  | { readonly can: false; readonly why: string };

export interface Change {
  readonly id: string;
  readonly at: string;
  readonly actor: Actor;
  readonly project: HistoryProject | null;
  /** One plain sentence: "Stop at changed from 95% to 98%". */
  readonly say: string;
  readonly detail: Detail;
  readonly undo: Undo;
  readonly undone: { readonly by: string; readonly at: string } | null;
  /** The same thing was changed again after this: undoing would drop that. */
  readonly since: { readonly value: string; readonly by: string; readonly at: string } | null;
}

export type Undoing = { readonly state: "running" } | { readonly state: "failed"; readonly why: string };

export const KIND_WORDS: Readonly<Record<ActorKind, string>> =
  { person: "Person", chat: "Claude chat", app: "AFClaude itself" };

/** An owner sees all; everyone else only the changes of their projects, and a viewer can't take one back. */
export function visible(changes: readonly Change[], role: Role, projects: readonly string[]): Change[] {
  if (role === "owner") return [...changes];
  const mine = changes.filter((change) => change.project !== null && projects.includes(change.project.id));
  return role === "viewer"
    ? mine.map((change) => ({ ...change, undo: { can: false, why: "Your role only reads here." } }))
    : mine;
}

export function actorsOf(changes: readonly Change[]): string[] {
  return [...new Set(changes.map((change) => change.actor.name))];
}

export function projectsOf(changes: readonly Change[]): HistoryProject[] {
  const found = new Map<string, HistoryProject>();
  for (const change of changes) {
    if (change.project !== null) found.set(change.project.id, change.project);
  }
  return [...found.values()];
}

export interface Query {
  readonly text: string;
  readonly actor: string | null;
  readonly project: string | null;
}

/** Those that match, newest first. Every word typed has to be somewhere in the change. */
export function matching(changes: readonly Change[], query: Query): Change[] {
  const words = query.text.toLowerCase().split(/\s+/).filter((word) => word !== "");
  return changes.filter((change) => {
    if (query.actor !== null && change.actor.name !== query.actor) return false;
    if (query.project !== null && change.project?.id !== query.project) return false;
    const values = change.detail.kind === "values" ? `${change.detail.before} ${change.detail.after}` : "";
    const all = `${change.say} ${change.actor.name} ${change.project?.name ?? ""} ${values}`.toLowerCase();
    return words.every((word) => all.includes(word));
  }).sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

/** "Today", "Yesterday", else "Tue, 22 December" (with the year when it is another one). */
export function dayName(at: string, now: string, timeZone: string): string {
  const key = (date: Date): string =>
    new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
  const day = key(new Date(at));
  const today = key(new Date(now));
  const before = (Date.parse(`${today}T12:00:00Z`) - Date.parse(`${day}T12:00:00Z`)) / 86_400_000;
  if (before === 0) return "Today";
  if (before === 1) return "Yesterday";
  return new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short", day: "numeric", month: "long",
    ...(day.slice(0, 4) === today.slice(0, 4) ? {} : { year: "numeric" }) }).format(new Date(at));
}

export function byDay(changes: readonly Change[], now: string, timeZone: string):
  { readonly day: string; readonly changes: Change[] }[] {
  const days: { day: string; changes: Change[] }[] = [];
  for (const change of changes) {
    const day = dayName(change.at, now, timeZone);
    if (days.at(-1)?.day !== day) days.push({ day, changes: [] });
    days.at(-1)?.changes.push(change);
  }
  return days;
}

/** Several changes by one person or chat within an hour (of the newest of them) stand as one row. */
export const BURST_MS = 3_600_000;

/** Newest-first changes of one day, cut into runs by the same actor. */
export function bursts(changes: readonly Change[]): Change[][] {
  const found: Change[][] = [];
  for (const change of changes) {
    const run = found.at(-1);
    const first = run?.[0];
    if (run !== undefined && first !== undefined && first.actor.name === change.actor.name
      && first.actor.kind === change.actor.kind && Date.parse(first.at) - Date.parse(change.at) <= BURST_MS) {
      run.push(change);
    } else found.push([change]);
  }
  return found;
}
