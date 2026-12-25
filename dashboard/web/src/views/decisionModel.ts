// What the Decisions page shows (design F7), as plain data, and how it is searched and grouped. The preview
// fills it with made-up data; 6c swaps it for the API's types. The store holds only what is in force (D-158):
// a change overwrites, and `replaces` keeps the wording it had before.
import type { Project, Role } from "./types.ts";

export interface Author {
  readonly name: string;
  /** The reader: their own decisions they may change and delete. */
  readonly you: boolean;
}

export interface Decision {
  readonly id: number;
  readonly title: string;
  /** Word for word what its author said (D-242): the heart of the entry. */
  readonly words: string;
  readonly by: Author;
  /** The owner's, or confirmed by the owner: its words are never edited, only removed and entered again. */
  readonly fixed: boolean;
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

/** The last thing done here, which can be taken back (D-075). */
export interface Done {
  readonly what: "added" | "changed" | "deleted" | "confirmed" | "kept";
  /** The decision as it stands now; for a deleted one, as it was. */
  readonly decision: Decision;
}

export interface DecisionsData {
  readonly now: string;
  readonly timeZone: string;
  readonly role: Role;
  readonly projects: readonly Project[];
  readonly decisions: readonly Decision[];
  readonly changes: readonly Change[];
  readonly done: Done | null;
}

export interface Draft {
  readonly title: string;
  readonly words: string;
  readonly reason: string;
  readonly project: string | null;
  readonly topics: readonly string[];
}

export interface DecisionsActions {
  add(draft: Draft): void;
  change(id: number, draft: Draft): void;
  remove(id: number): void;
  settle(changeId: string, accept: boolean): void;
  undo(): void;
}

/** What is for all projects, as a choice of the project filter. */
export const FOR_ALL = "";

export interface Query {
  readonly text: string;
  /** Project ids, or `FOR_ALL`; none: every one. */
  readonly projects: readonly string[];
  readonly topics: readonly string[];
}

export const EVERYTHING: Query = { text: "", projects: [], topics: [] };

/** A decision of the reader's, or one for a project they may decide in. */
export function mayAdd(data: Pick<DecisionsData, "role" | "projects">, project: string | null): boolean {
  if (data.role === "viewer") return false;
  if (data.role === "owner") return true;
  return project !== null && data.projects.some((item) => item.id === project && item.canWrite);
}

/** The owner changes and deletes any entry; others their own. */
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

/** Newest first; every word typed has to be in the entry. */
export function search(data: DecisionsData, query: Query): readonly Decision[] {
  const names = new Map(data.projects.map((project) => [project.id, project.name]));
  const typed = query.text.toLowerCase().split(/\s+/).filter((word) => word !== "");
  return data.decisions.filter((decision) =>
    (query.projects.length === 0 || query.projects.includes(decision.project ?? FOR_ALL))
    && (query.topics.length === 0 || decision.topics.some((topic) => query.topics.includes(topic)))
    && (typed.length === 0 || typed.every((word) => haystack(decision, names).includes(word))));
}

export const byNewest = <T extends { readonly at: string; readonly id: number }>(items: readonly T[]): readonly T[] =>
  [...items].sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || b.id - a.id);

/** The topics in use, the most used first. */
export function topicsOf(decisions: readonly Decision[]): readonly string[] {
  const count = new Map<string, number>();
  for (const decision of decisions) for (const topic of decision.topics) count.set(topic, (count.get(topic) ?? 0) + 1);
  return [...count].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([topic]) => topic);
}

/** The quiet heading an entry stands under. */
export function period(at: string, now: string, timeZone: string): string {
  const days = (Date.parse(now) - Date.parse(at)) / 86_400_000;
  if (days < 7) return "The last 7 days";
  if (days < 30) return "The last 30 days";
  return new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone }).format(new Date(at));
}

/** A headline for words that were given none. */
export function headline(text: string): string {
  const first = text.trim().split(/(?<=[.!?])\s|\n/)[0] ?? "";
  return first.length <= 60 ? first.replace(/[.]$/, "") : `${first.slice(0, 57).replace(/\s+\S*$/, "")}...`;
}
