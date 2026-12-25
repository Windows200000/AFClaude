// An explanation everywhere (D-458): where nothing on the page explains itself, the part around the point
// does, and on bare background it says "nothing here...". One row per part, by its element.

export const NOTHING = "nothing here...";

/** Inner parts stand in the tree below outer ones, so the first match on the way up is the innermost. */
export const AREAS: readonly (readonly [string, string])[] = [
  [".topbar", "The top bar: whether AFClaude is running, what waits for you, and help."],
  [".nav", "The menu: the pages of the dashboard."],
  [".preview-banner", "The preview's own line, not part of AFClaude: it switches the made-up data."],
  [".tiles", "The short state: how much usage is left and when AFClaude runs next."],
  [".notices", "News from AFClaude that needs no answer."],
  [".inbox", "What waits for you: questions, replies and news."],
  [".thread", "One conversation with AFClaude."],
  [".item", "One thing that waits for you."],
  [".past", "What you have dealt with."],
  [".lineup", "What AFClaude works on next, in order."],
  [".project", "One project and how far it is."],
  [".phases", "The steps of a project. A step groups tasks."],
  ["article", "One entry of this list."],
  [".auth", "Signing in to the dashboard."],
  ["form", "Fields to fill in, sent by their button."],
  ["fieldset", "Settings that belong together."],
  ["section", "A part of this page."],
  ["dialog", "A window over the page. Close it to go back."],
  ["main", "This page. Tap, then hold anything on it to learn what it is."],
];

/** The part a node is in, and what it says; null: bare background. */
export function areaOf(node: unknown): { readonly element: Element; readonly text: string } | null {
  for (let at = node as Element | null; at !== null && at !== undefined; at = at.parentNode as Element | null) {
    if (typeof at.matches !== "function") continue;
    const found = AREAS.find(([selector]) => at.matches(selector));
    if (found !== undefined) return { element: at, text: found[1] };
  }
  return null;
}
