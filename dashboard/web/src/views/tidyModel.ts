// "Tidy up decisions" (D-706 to D-711) as plain data. The suggestion's shape follows what the temporary page gets
// (decision_compaction.card), so that the API can hand it over as it is. The preview fills it with made-up
// data.
//
// When the popup offers a tidy-up is the SERVER'S job (the task-manager's rules, D-711); this page only shows
// `DecisionsData.offers` while they are there, and tells the server the answer. The popup opens on whatever page
// is open, so the server has to hand the offers over with what every page loads. Expected from the server:
//   - at the first time the decisions are over the limit (the point where Claude no longer gets all the owner's
//     exact words at a start);
//   - again only after they were at least 10% below the limit in between and then went over it again;
//   - otherwise at the earliest 30 days after the last tidy-up, and only if the decisions have grown by at least
//     15% since;
//   - never twice within 14 days;
//   - once per person and occasion: one that was answered does not come back for that occasion.
//
// Who approves (also the server's job): who may write a project's decisions approves its suggestions and may
// start a tidy-up (D-192); what holds for all projects, only owners (D-708).

export type TidyKind = "remove" | "merge" | "shorten" | "categories";
export const TIDY_KINDS: readonly TidyKind[] = ["remove", "merge", "shorten", "categories"];
export const KIND_WORDS: Readonly<Record<TidyKind, string>> = {
  remove: "Remove", merge: "Merge", shorten: "Shorten", categories: "Better categories",
};
/** A sign beside each kind's word, so that the kinds never differ by colour alone. */
export const KIND_SIGNS: Readonly<Record<TidyKind, string>> = {
  remove: "✕", merge: "⇉", shorten: "✂", categories: "#",
};

/** A run of one text showing both: kept, crossed out, new, or a long unchanged stretch with its word count. */
export type Part = readonly ["same" | "del" | "ins", string] | readonly ["fold", string, number];

/** One thing a card shows: only what changes (decision_compaction.card works it out, for both dashboards). */
export type Row =
  | { readonly type: "diff"; readonly label: string; readonly parts: readonly Part[] }
  | { readonly type: "gone"; readonly label: string; readonly text: string }
  /** A merged text: each piece with the numbers it comes from, or "new". */
  | { readonly type: "from"; readonly label: string; readonly pieces: readonly (readonly [string, string])[] }
  | { readonly type: "lost"; readonly label: string; readonly texts: readonly string[] }
  | { readonly type: "note"; readonly text: string }
  | { readonly type: "list"; readonly label: string; readonly added: readonly string[];
    readonly removed: readonly string[] }
  | { readonly type: "entry"; readonly label: string; readonly title: string; readonly what: string;
    readonly text: string;
    /** Of the one that goes: Claude's other texts, each with its name. */
    readonly also: readonly (readonly [string, string])[] };

/** A piece of an old text: its runs, each with whether it goes. */
export type Piece = readonly (readonly [string, boolean])[];

/** What is in the old entries and in none afterwards (D-722), of the owner's words only (D-725). */
export interface Dropped {
  readonly who: "yours";
  readonly pieces: readonly Piece[];
}

/** An entry that holds what goes (D-726): it says the same already, or says what holds now. */
export interface ReplacedBy {
  readonly kind: "already" | "replaced";
  readonly title: string;
  readonly pieces: readonly string[];
}

/** What the server says about one suggestion. */
export interface CardData {
  readonly kind: TidyKind;
  readonly heading: string;
  /** Which entries, in one sentence. */
  readonly what: string;
  /** What changes, in plain words; the first is always about the owner's words. */
  readonly lines: readonly string[];
  readonly reason: string;
  /** What the suggestion does, in one short sentence (D-723). It, `dropped`, `replacedBy` and `globalNote` stand
   * open; the rest is behind one closed line. */
  readonly sentence: string;
  readonly dropped: readonly Dropped[];
  readonly replacedBy: readonly ReplacedBy[];
  /** Set when it changes a decision that holds for every project. */
  readonly globalNote: string | null;
  readonly rows: readonly Row[];
  /** The whole old and new texts. */
  readonly full: readonly { readonly title: string; readonly text: string }[];
  /** Characters the entries get shorter by. */
  readonly saved: number;
  readonly staleWhy: string | null;
}

export interface Suggestion extends CardData {
  readonly id: number;
  readonly status: "open" | "stale" | "approved" | "rejected";
  readonly decidedAt: string | null;
  /** AFClaude approved it by itself (D-713, D-728): never said to be the reader's yes. */
  readonly byCode?: boolean;
}

export interface Tidy {
  /** While Claude reads: what it is on. */
  readonly run: { readonly doing: string } | null;
  /** The last run's suggestions. */
  readonly suggestions: readonly Suggestion[];
  /** The server's counts: `suggestions` holds only the open ones and those approved lately. Left out (the
   * preview): counted from `suggestions`. `done` leaves out what AFClaude approved by itself. */
  readonly done?: number;
  readonly total?: number;
  readonly saved?: number;
  readonly last?: string | null;
}

export const NO_TIDY: Tidy = { run: null, suggestions: [] };

export interface Offer {
  /** The project it is about (`keyOf`). */
  readonly project: string;
  readonly occasion: "limit" | "reminder";
  /** For "reminder": how much the decisions grew since the last tidy-up, in percent. */
  readonly grown: number | null;
}

export type TidyState = "idle" | "reading" | "waiting" | "done";

/** Open suggestions, stale ones too: those still to be decided, in the run's order. */
export const openOnes = (tidy: Tidy): readonly Suggestion[] =>
  tidy.suggestions.filter((one) => one.status === "open" || one.status === "stale");

/** Approved ones, the newest first: each can be undone for a week. */
export const approvedOnes = (tidy: Tidy, now: string): readonly Suggestion[] =>
  tidy.suggestions.filter((one) => one.status === "approved" && one.decidedAt !== null
    && Date.parse(now) - Date.parse(one.decidedAt) < 7 * 86_400_000)
    .sort((a, b) => Date.parse(b.decidedAt!) - Date.parse(a.decidedAt!));

export const savedBy = (tidy: Tidy): number => tidy.saved ??
  tidy.suggestions.reduce((sum, one) => sum + (one.status === "approved" ? one.saved : 0), 0);

export function tidyState(tidy: Tidy): TidyState {
  if (tidy.run !== null) return "reading";
  if (openOnes(tidy).length > 0) return "waiting";
  return (tidy.total ?? 0) > 0 || tidy.suggestions.length > 0 ? "done" : "idle";
}

/** When the last one was decided. */
export const lastDecided = (tidy: Tidy): string | null => tidy.last !== undefined ? tidy.last :
  tidy.suggestions.reduce<string | null>((last, one) => one.decidedAt !== null
    && (last === null || Date.parse(one.decidedAt) > Date.parse(last)) ? one.decidedAt : last, null);

export const count = (n: number): string => n.toLocaleString("en-GB");

export const suggestions = (n: number): string => n === 1 ? "1 suggestion" : `${n} suggestions`;

/** A global decision's size, in plain words. */
export function sizeWords(text: string): string {
  const lines = Math.max(1, Math.ceil(text.length / 60));
  return `${count(text.length)} characters, about ${lines === 1 ? "1 line" : `${lines} lines`} of text`;
}
