// Made-up tidy-up runs, popups and a waiting global decision for the owner preview (D-706 to D-711). The made-up
// suggestions keep to the rules Claude has for real ones (prompts/decision_compaction.md): the owner's own words
// shortened, purpose and conditions kept, nothing new; only what is overtaken or over is removed.
import { BARE, numberOf, type Decision, type DecisionsData } from "../views/decisionModel.ts";
import type { Piece, Suggestion, Tidy, TidyKind } from "../views/tidyModel.ts";
import { diffWords } from "../views/typoModel.ts";

const DAY = 86_400_000;

/** What approving a suggestion does to the sample: entries that go, and one that reads anew. */
export interface Effect {
  readonly gone: readonly number[];
  readonly change?: { readonly id: number; readonly title?: string; readonly words?: string;
    readonly topics?: readonly string[]; readonly keywords?: readonly string[] };
}

export type Effects = Readonly<Record<number, Effect>>;

/** Both sides of a change, the differing runs marked; line by line where both have as many, so that each keeps
 * its line breaks. */
export function pieces(old: string, next: string): { readonly before: Piece[]; readonly after: Piece[] } {
  const olds = old.split("\n");
  const nexts = next.split("\n");
  if (olds.length > 1 && olds.length === nexts.length) {
    const sides = olds.map((line, at) => pieces(line, nexts[at]!));
    const joined = (side: "before" | "after"): Piece[] =>
      sides.flatMap((one, at) => at === 0 ? one[side] : [[false, "\n"] as const, ...one[side]]);
    return { before: joined("before"), after: joined("after") };
  }
  const before: Piece[] = [];
  const after: Piece[] = [];
  for (const part of diffWords(old, next)) {
    if (part.to === undefined) {
      before.push([false, part.space + part.from]);
      after.push([false, part.space + part.from]);
      continue;
    }
    if (part.from !== "") before.push([false, part.space], [true, part.from]);
    if (part.to !== "") after.push([false, part.space], [true, part.to]);
  }
  return { before, after };
}

const full = (decision: Decision): string => [`**${numberOf(decision.id)}: ${decision.title}**`,
  `Words: "${decision.words}"`, ...(decision.reading === null ? [] : [`Reading: ${decision.reading}`]),
  `Topics: ${decision.topics.join(", ")}`].join("\n");

interface Spec {
  readonly kind: TidyKind;
  readonly titles: readonly string[];
  readonly what: (numbers: readonly string[]) => string;
  readonly reason: string;
  /** The new text of the first entry's field; search words as a comma list. */
  readonly field?: "words" | "keywords";
  readonly next?: string;
  readonly global?: boolean;
  readonly stale?: string;
}

const GARDEN: readonly Spec[] = [
  { kind: "merge", titles: ["Water in the morning", "No watering in the heat"],
    what: (n) => `${n[0]} and ${n[1]} become one entry, ${n[0]}.`,
    reason: "Both say when to water. Your two sentences become one entry; only \"Please\" and filler go.",
    field: "words",
    next: "Water in the morning before we leave the house.\nNo watering when hot at midday, the leaves burn." },
  { kind: "shorten", titles: ["Frost warnings by evening"], what: (n) => `${n[0]}: shorter text.`,
    reason: "Your words, shorter, with the typos fixed; that the morning is too late stays.", field: "words",
    next: "Frost: tell me the evening before, not on the morning when it's too late." },
  { kind: "remove", titles: ["Bed plan for Saturday"],
    what: (n) => `${n[0]} goes away: it was a one-off that is over.`,
    reason: "A single request that was carried out: the plan was printed. It sets no rule." },
  { kind: "categories", titles: ["Plants by their common names"], what: (n) => `${n[0]}: more search words.`,
    reason: "Someone looking for the Latin name now finds it. What was decided stays.", field: "keywords",
    next: "latin name, plant names" },
  { kind: "shorten", titles: ["Dates as day and month"], what: (n) => `${n[0]}: shorter text.`,
    reason: "Only \"Write\" and \"as\" go; the reason stays.", field: "words",
    next: "Dates as 3 April, never 04/03. Half of us read that the wrong way round.",
    stale: "it has changed since this was proposed" },
];

const COMMON: readonly Spec[] = [
  { kind: "shorten", titles: ["Short answers first"], what: (n) => `${n[0]}: shorter text.`,
    reason: "Read in every project, so shorter helps everywhere; only \"me\" and filler go.", field: "words",
    next: "Answer in 2-3 lines. If I want the long version I'll ask.", global: true },
];

function suggest(specs: readonly Spec[], decisions: readonly Decision[], from: number):
  { readonly list: Suggestion[]; readonly effects: Record<number, Effect> } {
  const list: Suggestion[] = [];
  const effects: Record<number, Effect> = {};
  for (const [index, spec] of specs.entries()) {
    const entries = spec.titles.map((title) => decisions.find((one) => one.title === title))
      .filter((one) => one !== undefined);
    if (entries.length !== spec.titles.length) continue;
    const id = from + index;
    const first = entries[0]!;
    const old = spec.field === "keywords" ? first.keywords.join(", ")
      : spec.kind === "merge" ? entries.map((one) => `${numberOf(one.id)}: ${one.words}`).join("\n") : first.words;
    const next = spec.next ?? "";
    const saved = spec.kind === "remove" ? first.words.length + first.title.length
      : spec.field === "keywords" ? 0 : Math.max(0, entries.reduce((sum, one) => sum + one.words.length, 0) - next.length);
    list.push({ id, kind: spec.kind, what: spec.what(entries.map((one) => numberOf(one.id))), reason: spec.reason,
      globalNote: spec.global === true
        ? "This decision holds for all projects: it uses context in every project." : null,
      fields: spec.field === undefined ? []
        : [{ label: spec.field === "keywords" ? "Search words" : "Your words", ...pieces(old, next) }],
      saved, status: spec.stale === undefined ? "open" : "stale", staleWhy: spec.stale ?? null,
      entries: entries.map((one) => ({ id: numberOf(one.id), title: one.title, full: full(one), overtakes: false })),
      decidedAt: null });
    effects[id] = { gone: spec.kind === "remove" ? [first.id] : spec.kind === "merge" ? entries.slice(1).map((one) => one.id) : [],
      ...(spec.field === "words" ? { change: { id: first.id, words: next } }
        : spec.field === "keywords" ? { change: { id: first.id, keywords: next.split(", ") } } : {}) };
  }
  return { list, effects };
}

/** Entries for the suggestions (two that say one matter twice, and a one-off), there only while a tidy-up is
 * shown. */
export function doubles(now: string, from: number): readonly Decision[] {
  const entry = (id: number, title: string, words: string): Decision => ({ ...BARE, id, title, words,
    by: { name: "You", you: true }, project: "garden", topics: ["care"], at: new Date(Date.parse(now) - 20 * DAY).toISOString() });
  return [entry(from, "Water in the morning", "Please water in the morning before we leave the house."),
    entry(from + 1, "No watering in the heat", "No watering when it is hot at midday, the leaves burn."),
    entry(from + 2, "Bed plan for Saturday", "Print me the bed plan for this Saturday's planting, just this once.")];
}

export function tidyOf(data: DecisionsData, how: "waiting" | "done"): {
  readonly tidy: Record<string, Tidy>; readonly effects: Effects } {
  const garden = suggest(GARDEN, data.decisions, 1);
  const common = suggest(COMMON, data.decisions, 40);
  const ago = (days: number): string => new Date(Date.parse(data.now) - days * DAY).toISOString();
  const done = (list: readonly Suggestion[], status: (at: number) => "approved" | "rejected"): Suggestion[] =>
    list.map((one, at) => ({ ...one, status: status(at), staleWhy: null, decidedAt: ago(2) }));
  const earlier: Suggestion = { ...garden.list[1]!, id: 90, what: "An earlier one: shorter text.", saved: 210,
    status: "approved", decidedAt: ago(1) };
  return { tidy: how === "done"
    ? { garden: { run: null, suggestions: done([...garden.list, earlier], (at) => at === 4 ? "rejected" : "approved") } }
    : { garden: { run: null, suggestions: [earlier, ...garden.list] }, "": { run: null, suggestions: common.list } },
  effects: { ...garden.effects, ...common.effects } };
}

/** A global decision that waits for an owner (D-708), said in the garden. */
export function waitingDecision(now: string, id: number): Decision {
  return { ...BARE, id, title: "Never delete without asking", project: "garden", global: "waits",
    words: "Never delete anything I made without asking me first, in any project, not even drafts that look empty.",
    by: { name: "You", you: true }, topics: ["safety"], source: "Said in Garden planner",
    at: new Date(Date.parse(now) - 2 * 3_600_000).toISOString() };
}
