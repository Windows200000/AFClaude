// Made-up tidy-up runs, popups and a waiting global decision for the owner preview (D-706 to D-711). The made-up
// suggestions keep to the rules Claude has for real ones (prompts/decision_compaction.md): the owner's own words
// shortened, purpose and conditions kept, nothing new; only what is overtaken or over is removed.
import { BARE, decisionId, numberOf, type Decision, type DecisionId, type DecisionsData } from "../views/decisionModel.ts";
import type { Suggestion, Tidy } from "../views/tidyModel.ts";
import { COMMON_CARDS, GARDEN_CARDS, type Spec } from "./tidyCards.ts";

const DAY = 86_400_000;

/** What approving a suggestion does to the sample: entries that go, and one that reads anew. */
export interface Effect {
  readonly gone: readonly DecisionId[];
  readonly change?: { readonly id: DecisionId; readonly title?: string; readonly words?: string;
    readonly topics?: readonly string[]; readonly keywords?: readonly string[] };
}

export type Effects = Readonly<Record<number, Effect>>;

function suggest(specs: readonly Spec[], decisions: readonly Decision[], from: number, at: string):
  { readonly list: Suggestion[]; readonly effects: Record<number, Effect> } {
  const list: Suggestion[] = [];
  const effects: Record<number, Effect> = {};
  for (const [index, spec] of specs.entries()) {
    const entries = spec.titles.map((title) => decisions.find((one) => one.title === title))
      .filter((one) => one !== undefined);
    if (entries.length !== spec.titles.length) continue;
    const id = from + index;
    const first = entries[0]!;
    // one that drops none of the owner's words approves itself (D-728): it stands among the approved, with Undo
    const itself = spec.stale === null && spec.card.dropped.length === 0;
    list.push({ ...spec.card, id, status: itself ? "approved" : spec.stale === null ? "open" : "stale",
      staleWhy: spec.stale, decidedAt: itself ? at : null });
    effects[id] = { gone: entries.filter((one) => spec.gone.includes(one.title)).map((one) => one.id),
      ...(spec.change === "words" ? { change: { id: first.id, words: spec.next as string } }
        : spec.change === "keywords" ? { change: { id: first.id, keywords: spec.next as string[] } } : {}) };
  }
  return { list, effects };
}

/** Entries for the suggestions (two that say one matter twice, a one-off, and one that repeats two others), there only while a tidy-up is
 * shown. */
export function doubles(now: string, from: number): readonly Decision[] {
  const entry = (number: number, title: string, words: string): Decision => ({ ...BARE, id: decisionId(number), title, words,
    by: { name: "You", you: true }, project: "garden", topics: ["care"], at: new Date(Date.parse(now) - 20 * DAY).toISOString() });
  return [entry(from, "Water in the morning", "Please water in the morning before we leave the house."),
    entry(from + 1, "No watering in the heat", "No watering when it is hot at midday, the leaves burn."),
    entry(from + 2, "Bed plan for Saturday", "Print me the bed plan for this Saturday's planting, just this once."),
    entry(from + 3, "Printed bed plan",
      "Print the bed plan with big letters. Write dates as 3 April on it. Use centimetres everywhere on it.")];
}

export function tidyOf(data: DecisionsData, how: "waiting" | "done"): {
  readonly tidy: Record<string, Tidy>; readonly effects: Effects } {
  const ago = (days: number): string => new Date(Date.parse(data.now) - days * DAY).toISOString();
  const garden = suggest(GARDEN_CARDS, data.decisions, 1, ago(0));
  const common = suggest(COMMON_CARDS, data.decisions, 40, ago(0));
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
  return { ...BARE, id: decisionId(id), title: "Never delete without asking", project: "garden", global: "waits",
    words: "Never delete anything I made without asking me first, in any project, not even drafts that look empty.",
    by: { name: "You", you: true }, topics: ["safety"], source: "Said in Garden planner",
    at: new Date(Date.parse(now) - 2 * 3_600_000).toISOString() };
}
