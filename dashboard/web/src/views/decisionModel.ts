// What the Decisions page shows (16_pages.md "Decisions"), as plain data. The preview fills it with made-up
// data; 6c swaps it for the API's types. The store holds only what is in force (D-158): a change overwrites,
// and `replaces` keeps the wording it had before. Nothing is edited by hand (D-513): one writes about a
// decision, and it is changed for the writer.
import type { Offer, Tidy } from "./tidyModel.ts";
import type { Message, Project, Role } from "./types.ts";

export interface Author {
  readonly name: string;
  /** The reader: their own decisions they may have changed. */
  readonly you: boolean;
}

/** What one decision does to another; it stands on the newer one. */
export type LinkKind = "replaces" | "refines" | "needs" | "conflicts";
export interface Link {
  readonly to: number;
  readonly kind: LinkKind;
  /** For "replaces": the part of the other that no longer holds; null: all of it, or not known. */
  readonly part: string | null;
}

/** Something its author said later about the same matter, word for word. */
export interface Quote {
  /** "Added later", "Clarified". */
  readonly label: string;
  readonly words: string;
  readonly at: string | null;
}

export interface Decision {
  readonly id: number;
  /** Its theme, in a few words. */
  readonly title: string;
  /** Word for word what its author said (D-242): the heart of the entry. Never rewritten, typos aside. */
  readonly words: string;
  readonly also: readonly Quote[];
  /** What holds, in full, where that says more than the title and the words. */
  readonly rule: string | null;
  /** AFClaude's reading of it, which does not bind (D-176). */
  readonly reading: string | null;
  readonly scope: string | null;
  readonly by: Author;
  /** Null: for all projects. */
  readonly project: string | null;
  readonly keywords: readonly string[];
  readonly topics: readonly string[];
  /** Where it was said, in plain words. */
  readonly source: string | null;
  /** Its state as written, where that says more than that it counts. */
  readonly status: string | null;
  /** What it replaced that is no decision of its own. */
  readonly supersedes: string | null;
  /** AFClaude's own entry, which counts only once a person confirms it (D-322). */
  readonly proposed: boolean;
  /** Said in `project` to hold everywhere, and waiting for an owner's yes (D-708); until then it holds there. */
  readonly global?: "waits";
  readonly confirmed: { readonly at: string; readonly by: string } | null;
  /** How it read before the last change. */
  readonly before: string | null;
  readonly links: readonly Link[];
  readonly at: string;
  /** The last change, from the change log. */
  readonly changed: { readonly at: string; readonly by: string } | null;
}

/** What a decision has when nothing but its words is known. */
export const BARE = {
  also: [], rule: null, reading: null, scope: null, keywords: [], topics: [], source: null, status: null,
  supersedes: null, proposed: false, confirmed: null, before: null, links: [], changed: null,
} as const;

/** The number the task-manager names it by. */
export const numberOf = (id: number): string => `D-${String(id).padStart(3, "0")}`;

/** The text in force: the full rule where there is one, else the words. */
export const inForce = (decision: Decision): string => decision.rule ?? decision.words;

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

/** What became of one proposed fix (D-599), and the word that stands there now. */
export interface Settled {
  readonly how: "taken" | "written" | "dismissed";
  readonly word: string;
}

/** What the run found for one decision: the fixed wording, or null when it could not be checked. */
export interface Fix {
  readonly words: string | null;
  /** The words as they were when the first fix was settled; before that the decision's own. */
  readonly from?: string;
  /** The fixes already settled, by their place among the fixes of this wording. */
  readonly settled?: Readonly<Record<number, Settled>>;
}

/** The last thing done here, which can be taken back (D-075). */
export interface Done {
  readonly what: "added" | "confirmed" | "kept" | "taken" | "written" | "dismissed";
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
  /** Fixes dismissed (`dismissKey`): they are not proposed again for the same words. */
  readonly dismissed?: readonly string[];
  readonly done: Done | null;
  /** Tidying up, per project (`keyOf`), and the projects a popup offers it for, while there are any (D-706,
   * D-711). The popup is the app's, not this page's (tidy.ts). */
  readonly tidy?: Readonly<Record<string, Tidy>>;
  readonly offers?: readonly Offer[];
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
  /** Says yes or no to an entry of AFClaude's own that waits for it. */
  confirm(id: number, accept: boolean): void;
  /** Looks for typos; without a project, everywhere. */
  fix(project?: string | null): void;
  retry(id: number): void;
  take(id: number): void;
  /** One fix of a decision's: taken, another word written for it, or dismissed (D-599). */
  word(id: number, at: number, how: Settled["how"], word?: string): void;
  keep(id: number): void;
  takeAll(): void;
  undo(): void;
  tidyStart(project: string): void;
  tidyDecide(project: string, suggestion: number, accept: boolean): void;
  tidyUndo(project: string, suggestion: number): void;
  /** The popup's answer; the server keeps that it was answered. */
  offerAnswer(project: string, start: boolean): void;
  /** An owner's yes or no to a global decision. */
  global(id: number, accept: boolean): void;
}

/** The key of the decisions that hold for every project, where a project's id names the others. */
export const FOR_ALL = "";

export const dismissKey = (id: number, from: string, to: string): string => `${id}\n${from}\n${to}`;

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

/** Everything a reader can look for in one entry, each with the name the page gives it. */
function fields(decision: Decision, projects: ReadonlyMap<string, string>): readonly (readonly [string, string])[] {
  const all: readonly (readonly [string, string | null])[] = [
    ["Title", decision.title],
    ["Number", `${numberOf(decision.id)} d-${decision.id}`],
    ["Words", decision.words],
    ...decision.also.map((quote) => [quote.label, quote.words] as const),
    ["What holds", decision.rule],
    ["AFClaude's reading", decision.reading],
    ["Applies to", decision.scope],
    ["Keywords", decision.keywords.join(", ")],
    ["Topics", decision.topics.join(", ")],
    ["Project", decision.project === null ? "all projects" : projects.get(decision.project) ?? ""],
    ["Decided by", decision.by.you ? "you" : decision.by.name],
    ["Said", decision.source],
    ["State", decision.status],
    ["Replaces", decision.supersedes],
    ["Replaces in part", decision.links.map((link) => link.part ?? "").join(" ")],
    ["Before", decision.before],
    ["Changed by", decision.changed?.by ?? null],
    ["Confirmed by", decision.confirmed?.by ?? null],
  ];
  return all.filter((field): field is readonly [string, string] => field[1] !== null && field[1] !== "");
}

// each entry's searchable words are put together once, however often the reader types
const words = new WeakMap<Decision, string>();

function haystack(decision: Decision, projects: ReadonlyMap<string, string>): string {
  let found = words.get(decision);
  if (found === undefined) {
    found = fields(decision, projects).map(([, text]) => text).join(" \n ").toLowerCase();
    words.set(decision, found);
  }
  return found;
}

export const typedWords = (text: string): readonly string[] =>
  text.toLowerCase().split(/\s+/).filter((word) => word !== "");

const namesOf = (data: DecisionsData): ReadonlyMap<string, string> =>
  new Map(data.projects.map((project) => [project.id, project.name]));

/** Every word typed has to be in the entry. */
export function search(data: DecisionsData, text: string): readonly Decision[] {
  const names = namesOf(data);
  const typed = typedWords(text);
  return data.decisions.filter((decision) => typed.every((word) => haystack(decision, names).includes(word)));
}

/** A piece of one field around what was found in it. */
export interface Hit {
  readonly label: string;
  readonly text: string;
}

const AROUND = 40;

/** Where the words not to be seen in the title were found: a piece of each such field. */
export function hits(data: DecisionsData, decision: Decision, typed: readonly string[]): readonly Hit[] {
  const all = fields(decision, namesOf(data));
  const found: Hit[] = [];
  const seen = (word: string, text: string): boolean => text.toLowerCase().includes(word);
  for (const word of typed) {
    if (seen(word, decision.title) || found.some((hit) => seen(word, hit.text))) continue;
    const field = all.find(([, text]) => seen(word, text));
    if (field === undefined) continue;
    const [label, text] = field;
    const at = text.toLowerCase().indexOf(word);
    const from = Math.max(0, at - AROUND);
    const to = Math.min(text.length, at + word.length + AROUND);
    found.push({ label, text: `${from > 0 ? "... " : ""}${text.slice(from, to)}${to < text.length ? " ..." : ""}` });
  }
  return found;
}

/** One line of what touches a decision. */
export interface Related {
  readonly how: string;
  readonly id: number;
  /** Null: that one is no longer kept. */
  readonly other: Decision | null;
  readonly note: string | null;
}

// the name on the newer one, then the name on the older one
const HOW: Readonly<Record<LinkKind, readonly [string, string]>> = {
  replaces: ["Replaces", "Replaced by"], conflicts: ["Clashes with", "Clashes with"],
  refines: ["Makes more exact", "Made more exact by"], needs: ["Needs", "Needed by"],
};
const ORDER = ["Replaced by", "Partly replaced by", "Replaces", "Replaces part of", "Clashes with", "Made more exact by",
  "Makes more exact", "Needs", "Needed by", "Also names", "Named in"];

/** The decisions a text names by their numbers. */
function mentions(decision: Decision): ReadonlySet<number> {
  const text = [decision.title, decision.words, ...decision.also.map((quote) => quote.words), decision.rule ?? "",
    decision.reading ?? "", decision.scope ?? "", decision.supersedes ?? ""].join(" ");
  const found = new Set([...text.matchAll(/\bD-0*(\d+)\b/g)].map((match) => Number(match[1])));
  found.delete(decision.id);
  return found;
}

/** What affects a decision and what it affects: links both ways, then the decisions named in a text. */
export function related(data: DecisionsData, decision: Decision): readonly Related[] {
  const byId = new Map(data.decisions.map((item) => [item.id, item]));
  const found: Related[] = [];
  const linked = new Set<number>();
  const add = (how: string, id: number, note: string | null): void => {
    found.push({ how, id, other: byId.get(id) ?? null, note });
    linked.add(id);
  };
  for (const link of decision.links) {
    const part = link.kind === "replaces" && link.part !== null;
    add(part ? "Replaces part of" : HOW[link.kind][0], link.to, part ? `Only this no longer holds there: ${link.part}` : null);
  }
  for (const other of data.decisions) {
    for (const link of other.links) {
      if (link.to !== decision.id) continue;
      const part = link.kind === "replaces" && link.part !== null;
      add(part ? "Partly replaced by" : HOW[link.kind][1], other.id, part ? `No longer holds here: ${link.part}` : null);
    }
  }
  const named = mentions(decision);
  for (const id of named) if (!linked.has(id)) add("Also names", id, null);
  for (const other of data.decisions) {
    if (!linked.has(other.id) && mentions(other).has(decision.id)) add("Named in", other.id, null);
  }
  return found.sort((a, b) => ORDER.indexOf(a.how) - ORDER.indexOf(b.how) || a.id - b.id);
}

/** Which decisions another has replaced, and whether only in part. */
export function replacedOnes(decisions: readonly Decision[]): ReadonlyMap<number, "all" | "part"> {
  const found = new Map<number, "all" | "part">();
  for (const decision of decisions) {
    for (const link of decision.links) {
      if (link.kind === "replaces" && found.get(link.to) !== "all") found.set(link.to, link.part === null ? "all" : "part");
    }
  }
  return found;
}

/** The others that have a keyword or topic. */
export function sharing(data: DecisionsData, decision: Decision, tag: string): readonly Decision[] {
  const wanted = tag.toLowerCase();
  return data.decisions.filter((item) => item !== decision
    && [...item.keywords, ...item.topics].some((other) => other.toLowerCase() === wanted));
}

/** The global decisions that wait for an owner (D-708). */
export const waitingGlobal = (data: DecisionsData): readonly Decision[] =>
  data.decisions.filter((decision) => decision.global === "waits");

/** Waiting for a person's yes or no: a change to it, or AFClaude's own entry. */
export const waitingIds = (data: DecisionsData): ReadonlySet<number> =>
  new Set([...data.changes.map((change) => change.decision),
    ...data.decisions.filter((decision) => decision.proposed).map((decision) => decision.id)]);

export const byNewest = <T extends { readonly at: string; readonly id: number }>(items: readonly T[]): readonly T[] =>
  [...items].sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || b.id - a.id);

/** One project's decisions: those with a change to confirm (or just answered) first, then the newest. */
export function listOf(data: DecisionsData, project: string, decisions: readonly Decision[]): readonly Decision[] {
  const waiting = new Set(waitingIds(data));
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
