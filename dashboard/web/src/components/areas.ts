// An explanation everywhere (D-458): where nothing on the page explains itself, the part around the point
// does, and on bare background it says "nothing here...". One row per part, by its element.

import { kw, say, type Text } from "../glossary.ts";
export const NOTHING = "nothing here...";

/** Inner parts stand in the tree below outer ones, so the first match on the way up is the innermost. */
export const AREAS: readonly (readonly [string, Text])[] = [
  [".preview-banner", "The preview's own line, not part of AFClaude: it switches the invented examples."],
  [".tiles", say`How much you have left, and when work goes on by itself: the ${kw("nextRun", "next run")}.`],
  [".notices", say`News that needs no answer: each one is a ${kw("notice", "notice")}.`],
  [".inbox", "Only what needs you: questions, replies and news."],
  [".lineup", "What AFClaude works on next, in order."],
  [".phases", say`How far a project is, one ${kw("phase", "phase")} after the other.`],
];

/** The part a node is in, and what it says; null: bare background. */
export function areaOf(node: unknown): { readonly element: Element; readonly text: Text } | null {
  for (let at = node as Element | null; at !== null && at !== undefined; at = at.parentNode as Element | null) {
    if (typeof at.matches !== "function") continue;
    const found = AREAS.find(([selector]) => at.matches(selector));
    if (found !== undefined) return { element: at, text: found[1] };
  }
  return null;
}
