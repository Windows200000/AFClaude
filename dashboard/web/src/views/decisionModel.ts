// What the Decisions page shows (16_pages.md "Decisions"), as plain data. The preview fills it with made-up
// data; 6c swaps it for the API's types. The store holds only what is in force (D-158): a change overwrites,
// and `replaces` keeps the wording it had before. Nothing is edited by hand (D-513): one writes about a
// decision, and it is changed for the writer.
import type { Message, Project, Role } from "./types.ts";

export interface Author {
  readonly name: string;
  /** The reader: their own decisions they may have changed. */
  readonly you: boolean;
}

export interface Decision {
  readonly id: number;
  /** Its theme, in a few words. */
  readonly title: string;
  /** Word for word what its author said (D-242): the heart of the entry. */
  readonly words: string;
  readonly by: Author;
  /** Null: for all projects. */
  readonly project: string | null;
  readonly topics: readonly string[];
  readonly reason: string | null;
  readonly replaces: string | null;
  readonly links: readonly number[];
  readonly at: string;
  /** The last change, from the change log. */
  readonly changed: { readonly at: string; readonly by: string } | null;
}

/** AFClaude wants to change a decision of a person, and nothing changes until it is confirmed (D-322). */
export interface Change {
  readonly id: string;
  readonly decision: number;
  readonly words: string;
  readonly why: string;
  readonly at: string;
}

/** What was written about one decision. */
export interface Talk {
  readonly messages: readonly Message[];
  /** The wording before the change just made, shown against the new one until the decision is closed. */
  readonly before: string | null;
}

/** A typo run (D-509): the decisions it goes through, and how many of them are done. */
export interface Run {
  readonly ids: readonly number[];
  readonly at: number;
}

/** What the run found for one decision: the fixed wording, or null when it could not be checked. */
export interface Fix {
  readonly words: string | null;
}

/** The last thing done here, which can be taken back (D-075). */
export interface Done {
  readonly what: "added" | "confirmed" | "kept" | "taken";
  /** The decision as it stands now; null: all corrections at once. */
  readonly decision: Decision | null;
}

export interface DecisionsData {
  readonly now: string;
  readonly timeZone: string;
  readonly role: Role;
  readonly projects: readonly Project[];
  readonly decisions: readonly Decision[];
  readonly changes: readonly Change[];
  readonly talks: Readonly<Record<number, Talk>>;
  readonly run: Run | null;
  readonly fixes: Readonly<Record<number, Fix>>;
  readonly done: Done | null;
}

export interface DecisionsActions {
  /** A new decision, said in the box. */
  add(project: string | null, words: string): void;
  /** Something written about a decision. */
  talk(id: number, text: string): void;
  /** Takes back the change made in its chat. */
  revert(id: number): void;
  /** The decision was closed: its old wording is no longer shown. */
  close(id: number): void;
  settle(changeId: string, accept: boolean): void;
  /** Looks for typos; without a project, everywhere. */
  fix(project?: string | null): void;
  retry(id: number): void;
  take(id: number): void;
  keep(id: number): void;
  takeAll(): void;
  undo(): void;
}

/** The key of the decisions that hold for every project, where a project's id names the others. */
export const FOR_ALL = "";

export const keyOf = (project: string | null): string => project ?? FOR_ALL;

/** A decision of the reader's, or one for a project they may decide in. */
export function mayAdd(data: Pick<DecisionsData, "role" | "projects">, project: string | null): boolean {
  if (data.role === "viewer") return false;
  if (data.role === "owner") return true;
  return project !== null && data.projects.some((item) => item.id === project && item.canWrite);
}

/** The owner has any decision changed; others their own. */
export const mayEdit = (data: DecisionsData, decision: Decision): boolean =>
  data.role === "owner" || (decision.by.you && mayAdd(data, decision.project));

// each entry's searchable words are put together once, however often the reader types
const words = new WeakMap<Decision, string>();

function haystack(decision: Decision, projects: ReadonlyMap<string, string>): string {
  let found = words.get(decision);
  if (found === undefined) {
    found = [`d-${decision.id}`, decision.title, decision.words, decision.reason ?? "", decision.topics.join(" "),
      decision.project === null ? "all projects" : projects.get(decision.project) ?? "",
      decision.by.you ? "you" : decision.by.name].join(" \n ").toLowerCase();
    words.set(decision, found);
  }
  return found;
}

/** Every word typed has to be in the entry. */
export function search(data: DecisionsData, text: string): readonly Decision[] {
  const names = new Map(data.projects.map((project) => [project.id, project.name]));
  const typed = text.toLowerCase().split(/\s+/).filter((word) => word !== "");
  return data.decisions.filter((decision) => typed.every((word) => haystack(decision, names).includes(word)));
}

export const byNewest = <T extends { readonly at: string; readonly id: number }>(items: readonly T[]): readonly T[] =>
  [...items].sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || b.id - a.id);

/** One project's decisions: those with a change to confirm (or just answered) first, then the newest. */
export function listOf(data: DecisionsData, project: string, decisions: readonly Decision[]): readonly Decision[] {
  const waiting = new Set(data.changes.map((change) => change.decision));
  // one just answered keeps its place, so that it can be taken back where it was
  if (data.done?.decision !== null && (data.done?.what === "confirmed" || data.done?.what === "kept")) {
    waiting.add(data.done.decision.id);
  }
  const own = byNewest(decisions.filter((decision) => keyOf(decision.project) === project));
  return [...own.filter((decision) => waiting.has(decision.id)), ...own.filter((decision) => !waiting.has(decision.id))];
}

/** The decisions a typo run goes through: those of the project the reader may have changed. */
export const inScope = (data: DecisionsData, project?: string | null): readonly number[] =>
  data.decisions.filter((decision) => mayEdit(data, decision)
    && (project === undefined || decision.project === project)).map((decision) => decision.id);

export const running = (run: Run | null): boolean => run !== null && run.at < run.ids.length;

/** How far a run is with one project's decisions; null: it has none of them. */
export function progressOf(data: DecisionsData, project: string): { readonly done: number; readonly of: number } | null {
  if (data.run === null) return null;
  const projects = new Map(data.decisions.map((decision) => [decision.id, keyOf(decision.project)]));
  const own = (ids: readonly number[]): number => ids.filter((id) => projects.get(id) === project).length;
  const of = own(data.run.ids);
  return of === 0 ? null : { done: own(data.run.ids.slice(0, data.run.at)), of };
}

/** A theme for words that were given none. */
export function headline(text: string): string {
  const first = text.trim().split(/(?<=[.!?])\s|\n/)[0] ?? "";
  return first.length <= 60 ? first.replace(/[.]$/, "") : `${first.slice(0, 57).replace(/\s+\S*$/, "")}...`;
}
