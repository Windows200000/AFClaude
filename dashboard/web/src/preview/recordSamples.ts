// Made-up decisions for the owner preview: invented projects and rules, nothing from a real install.
import { BARE, decisionId, type Author, type Change, type Decision, type DecisionId, type DecisionsData } from "../views/decisionModel.ts";
import type { HomeData } from "../views/types.ts";
import { sample } from "./samples.ts";
import { doubles, tidyOf, waitingDecision, type Effects } from "./tidySamples.ts";

/** The popup's two occasions: Home's list of states has them too (it comes on any page). */
export const OFFER_STATES = [
  { id: "offer-limit", label: "Popup: the decisions got too long" },
  { id: "offer-reminder", label: "Popup: a while since the last tidy-up" },
] as const;

export const DECISION_STATES = [
  { id: "normal", label: "A normal day" },
  { id: "waiting", label: "One waiting for confirmation" },
  { id: "many", label: "500 decisions" },
  { id: "empty", label: "Nothing yet" },
  { id: "guest", label: "A guest who may only look" },
  { id: "tidy-reading", label: "Tidy up: Claude is reading" },
  { id: "tidy-waiting", label: "Tidy up: suggestions wait" },
  { id: "tidy-done", label: "Tidy up: all decided" },
  ...OFFER_STATES,
  { id: "global", label: "A global decision waits" },
] as const;

export type DecisionState = (typeof DECISION_STATES)[number]["id"];

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const before = (now: string, ms: number): string => new Date(Date.parse(now) - ms).toISOString();

const YOU: Author = { name: "You", you: true };
const SAM: Author = { name: "Sam", you: false };
const CLAUDE: Author = { name: "AFClaude", you: false };

/** [days ago, author, project, topics, headline, words, reason, what it replaced] */
type Row = readonly [number, Author, string | null, readonly string[], string, string, string | null, string | null];

const ROWS: readonly Row[] = [
  [0.2, YOU, "garden", ["look"], "Dates as day and month", "Write dates as 3 April, never as 04/03. Half of us read that the wrong way round.", "Two of us grew up with different date orders.", null],
  [1, YOU, null, ["messages"], "Short answers first", "Answer me in two or three lines. If I want the long version I will ask for it.", null, "Explain every change in full."],
  [2, YOU, "garden", ["data", "look"], "Centimetres everywhere", "Use centimetres everywhere, also for the old beds we measured in inches.", "One unit, so beds can be compared.", "Bed sizes may be typed in inches or centimetres."],
  [3, SAM, "recipes", ["look"], "Big text while cooking", "When a recipe is open the steps have to be readable from across the kitchen, even with flour on my glasses.", null, null],
  [4, CLAUDE, "recipes", ["data"], "Photos are stored twice", "Keep a small copy of every recipe photo for lists and the original for the recipe page.", "Lists loaded in 9 seconds with the originals.", null],
  [6, YOU, "recipes", ["data", "safety"], "Deleted recipes stay 30 days", "Never realy delete a recipe straight away. Keep it for a month in case somebody did it by mistkae.", "A recipe was lost once before there was a copy.", null],
  [8, YOU, null, ["safety", "money"], "Nothing that costs money", "Do not sign up for anything that costs money without asking me, not even a free trial that needs a card.", null, null],
  [9, YOU, "bikes", ["data"], "Miles for distances", "Show distances in miles. I think in miles when I ride.", null, null],
  [11, SAM, "trips", ["privacy"], "No live location", "The trip planner must not read where my phone is. I will type the town.", "Nobody should be able to follow where we are.", null],
  [13, CLAUDE, "trips", ["privacy"], "Share links expire", "A shared trip link stops working 14 days after the trip ends.", "Follows from not wanting to be followed.", null],
  [15, YOU, null, ["working hours"], "Nothing loud before nine", "No notices befor nine in the morning. Whatever happend at night can wait.", null, null],
  [18, YOU, "garden", ["messages"], "Frost warnings by evening", "Tell me abotu frost the evning before, not on teh morning when its too late.", null, null],
  [20, SAM, "recipes", ["data"], "Amounts per person", "Store amounts per person, then we can scale a recipe when the neighbours come.", null, null],
  [24, YOU, "bikes", ["data"], "Old rides are kept as they are", "Import the old rides exactly as they are in the file, even the obviously wrong ones. I will fix them myself.", "Guessed corrections would hide real mistakes.", null],
  [28, YOU, null, ["look"], "Dark by default", "Start everything dark. Light only if I switch it.", null, null],
  [33, YOU, "trips", ["money"], "Only free maps", "Use a map that costs nothing for the little we use it.", null, null],
  [39, CLAUDE, null, ["safety"], "A copy before every import", "Make a safety copy before anything imports or converts data.", "An import that goes wrong can then be undone.", null],
  [45, SAM, "garden", ["look"], "Plants by their common names", "Show tomatoes as tomatoes, the Latin name only when I open the plant.", null, "Show the Latin name in the list."],
  [52, YOU, "recipes", ["safety"], "Guests only read", "Visitors can look at our recipes but must not be able to change a single word.", null, null],
  [61, YOU, null, ["working hours", "money"], "Keep the last tenth free", "Always leave me a tenth of the weekly usage, I might need it on Sunday.", null, null],
  [70, YOU, "bikes", ["look"], "One chart is enough", "I want one line that shows the year so far. No dashboard full of charts.", null, null],
  [84, SAM, "trips", ["data"], "Packing list per person", "Each of us has their own packing list, and there is one shared list for the tent and the stove.", null, null],
  [96, CLAUDE, "bikes", ["data", "safety"], "Imports can be repeated", "Importing the same file twice must not count a ride twice.", "Found while testing with the old rides.", null],
  [120, YOU, "garden", ["data"], "Beds are rectangles", "Do not bother with round beds, ours are all rectangles.", null, null],
];

/** What some of them carry beside the rows above, as rich as a real entry gets. Links name the other by its
 * title; `ago` of a later quote is in days. */
interface Extra {
  readonly also?: readonly (readonly [string, string, number])[];
  readonly rule?: string;
  readonly reading?: string;
  readonly scope?: string;
  readonly keywords?: readonly string[];
  readonly source?: string;
  readonly status?: string;
  readonly supersedes?: string;
  readonly confirmed?: number;
  readonly links?: readonly (readonly ["replaces" | "refines" | "needs" | "conflicts", string, string?])[];
}

const EXTRA: Readonly<Record<string, Extra>> = {
  "Dates as day and month": {
    also: [["Added later", "And the month as a word please, not a number, also on the printouts.", 0.1]],
    rule: "Dates are written as day and month, the month as a word: 3 April. The year is added once a date is "
      + "older than a year. Numbers only, like 04/03, are never used.",
    reading: "This goes for reminders and printed pages too, not only the list.",
    scope: "Everything the garden planner shows or prints",
    keywords: ["dates", "format", "print"], source: "Said in a chat",
    links: [["refines", "Plants by their common names"]],
  },
  "Centimetres everywhere": {
    also: [["Clarified", "Inches are fine while typing, as long as it shows centimetres after.", 1]],
    rule: "Every length is shown in centimetres. A size typed in inches is taken and shown in centimetres.",
    reading: "Beds measured long ago are converted once and rounded to a whole centimetre.",
    scope: "Beds, spacing and plant heights", keywords: ["units", "beds", "format"],
    source: "Said in a message of yours", supersedes: "The setting that let each person pick a unit",
    status: "Counts, but the old beds are not converted yet",
  },
  "Frost warnings by evening": {
    rule: "A warning about frost arrives the evening before, by seven, never in the morning after.",
    scope: "Reminders", keywords: ["weather", "reminders"], source: "Said in a chat",
    links: [["conflicts", "Nothing loud before nine"], ["needs", "Short answers first"]],
  },
  "Nothing loud before nine": {
    keywords: ["notices", "quiet hours", "reminders"], source: "Your answer to a question of AFClaude's",
    rule: "No notice sounds before nine in the morning; it waits until then. D-22 still decides how short it is.",
    links: [["replaces", "Short answers first", "that a warning may be a long one in the morning"]],
  },
  "Short answers first": {
    keywords: ["answers", "length"], source: "Said in a chat", scope: "All answers in chats and notices",
    reading: "Two or three lines means the first screen of a phone, not a hard count.",
  },
  "Deleted recipes stay 30 days": {
    rule: "A deleted recipe is kept for 30 days and can be brought back; after that it goes for good.",
    keywords: ["delete", "backup", "safety net"], source: "Said in a chat",
    links: [["refines", "A copy before every import"]],
  },
  "A copy before every import": {
    keywords: ["import", "backup"], confirmed: 30, source: "Proposed by AFClaude after a failed import",
    reading: "A copy is made even for a test import.",
  },
  "Photos are stored twice": {
    keywords: ["photos", "speed"], scope: "Recipe photos", status: "Built",
    links: [["needs", "Deleted recipes stay 30 days"]],
  },
  "Miles for distances": {
    keywords: ["units", "distances"], source: "Said in a chat",
    links: [["refines", "Centimetres everywhere"]],
  },
  "Old rides are kept as they are": {
    rule: "The old rides are imported exactly as they stand in the file. Nothing is corrected by guessing; "
      + "obvious mistakes are listed for you instead.",
    keywords: ["import", "old data"], source: "Said in a chat",
    links: [["needs", "A copy before every import"]],
  },
  "Only free maps": { keywords: ["maps", "cost"], links: [["refines", "Nothing that costs money"]] },
  "Share links expire": { keywords: ["location", "sharing"], links: [["refines", "No live location"]] },
  "Imports can be repeated": { keywords: ["import"], links: [["refines", "Old rides are kept as they are"]] },
  "No live location": { keywords: ["location", "privacy"], source: "Said in a message of yours" },
  "Keep the last tenth free": {
    keywords: ["usage", "budget"], source: "Said in a chat",
    supersedes: "Using the whole week",
  },
};

function written(now: string): Decision[] {
  // the table counts from the top, the numbers from the oldest
  const idOf = (title: string): DecisionId => decisionId(ROWS.length - ROWS.findIndex((row) => row[4] === title));
  return ROWS.map(([days, by, project, topics, title, words, reason, replaces], index) => {
    const extra = EXTRA[title] ?? {};
    return {
      ...BARE, id: decisionId(ROWS.length - index), title, words, by, project, topics, at: before(now, days * DAY),
      reading: extra.reading ?? reason, before: replaces,
      changed: replaces === null ? null : { at: before(now, days * DAY * 0.6), by: by.you ? "you" : by.name },
      also: (extra.also ?? []).map(([label, said, ago]) => ({ label, words: said, at: before(now, ago * DAY) })),
      rule: extra.rule ?? null, scope: extra.scope ?? null, keywords: extra.keywords ?? [],
      source: extra.source ?? null, status: extra.status ?? null, supersedes: extra.supersedes ?? null,
      confirmed: extra.confirmed === undefined ? null : { at: before(now, extra.confirmed * DAY), by: "you" },
      links: (extra.links ?? []).map(([kind, other, part]) => ({ to: idOf(other), kind, part: part ?? null })),
    };
  });
}

/** What the made-up typo check finds: the words as written, then fixed. */
const TYPOS: readonly (readonly [string, string])[] = [
  ["abotu", "about"], ["evning", "evening"], ["teh", "the"], ["its too late", "it's too late"], ["realy", "really"],
  ["mistkae", "mistake"], ["befor ", "before "], ["happend", "happened"],
];

/** The fixed wording, undefined where nothing is mistyped, null where the check failed (the first time only). */
export function typoFix(words: string, again: boolean): string | null | undefined {
  const fixed = TYPOS.reduce((text, [wrong, right]) => text.replace(wrong, right), words);
  if (fixed === words) return undefined;
  return !again && words.includes("befor ") ? null : fixed;
}

const THINGS = ["the list", "the start page", "the export", "a reminder", "the search", "a new entry", "the settings",
  "the printout", "a shared link", "the overview", "an old entry", "the sorting"];
const RULES: readonly (readonly [string, string, readonly string[]])[] = [
  ["Plain words in %", "Use plain words in %, nothing a neighbour would have to look up.", ["look", "messages"]],
  ["Ask before changing %", "Ask me before you change how % behaves, even if the new way is better.", ["safety"]],
  ["% works on a phone", "I only ever open % on my phone, so it has to work there first.", ["look"]],
  ["No numbers we don't use in %", "Leave out every number in % that nobody has ever acted on.", ["look", "data"]],
  ["Keep a copy of %", "Keep the previous version of % for a week.", ["safety", "data"]],
  ["% stays private", "What is in % is for the household only.", ["privacy"]],
  ["Newest first in %", "Put the newest at the top of %, always.", ["look"]],
];

const numbered = (id: DecisionId): number => Number(id.slice(2));

/** The highest number among the entries; 0: there are none. */
const topNumber = (decisions: readonly Decision[]): number =>
  Math.max(0, ...decisions.map((item) => numbered(item.id)));

/** The written ones and enough made ones to see how 500 behave. */
function many(now: string, total: number): Decision[] {
  const first = written(now);
  const projects = ["garden", "recipes", "bikes", "trips", null];
  const made = Array.from({ length: total - first.length }, (_, index): Decision => {
    const [title, words, topics] = RULES[index % RULES.length]!;
    const thing = THINGS[(index * 5 + Math.floor(index / 7)) % THINGS.length]!;
    const fill = (text: string): string => {
      const filled = text.replace("%", thing);
      return filled.slice(0, 1).toUpperCase() + filled.slice(1);
    };
    return {
      ...BARE, id: decisionId(total - first.length - index), title: fill(title), words: fill(words), topics,
      by: [YOU, YOU, SAM, CLAUDE][index % 4]!, project: projects[(index * 3) % projects.length]!,
      reading: index % 3 === 0 ? "So that it stays easy to use." : null,
      at: before(now, (125 + index * 0.9) * DAY),
    };
  });
  const shift = total - first.length;
  const shifted = (id: DecisionId): DecisionId => decisionId(numbered(id) + shift);
  return [...first.map((item) => ({ ...item, id: shifted(item.id),
    links: item.links.map((link) => ({ ...link, to: shifted(link.to) })) })),
    ...made];
}

export function decisionSample(state: DecisionState): DecisionsData {
  const base: HomeData = sample(state === "guest" ? "guest" : "typical");
  const visible = new Set<string | null>([null, ...base.projects.map((project) => project.id)]);
  const all = state === "empty" ? [] : state === "many" ? many(base.now, 500) : written(base.now);
  // one of AFClaude's own that would change what a person decided
  const proposal: Decision = { ...BARE, id: decisionId(topNumber(all) + 1), project: "bikes",
    title: "Show the year in the old rides", words: "Show the year beside every ride older than a year.",
    by: CLAUDE, topics: ["look"], keywords: ["dates"], proposed: true, at: before(base.now, 3 * HOUR),
    source: "Proposed by AFClaude" };
  const shown = [...all, ...(state === "waiting" ? [proposal] : [])].filter((decision) => visible.has(decision.project))
    // a guest wrote none of them
    .map((decision) => state === "guest" && decision.by.you
      ? { ...decision, by: { name: "Alex", you: false } } : decision);
  const miles = shown.find((decision) => decision.title === "Miles for distances");
  const changes: Change[] = (state === "waiting" || state === "guest") && shown.length > 0 ? [{
    id: "c1",
    decision: (miles ?? shown[0]!).id,
    words: miles === undefined ? "Write dates as 3 April, and with the year once they are older than a year."
      : "Show distances in kilometres.",
    why: miles === undefined ? "Last year's entries can't be told from this year's."
      : "All 340 old rides to be imported are in kilometres, and converting them rounds every one.",
    at: before(base.now, 5 * HOUR),
  }] : [];
  const data: DecisionsData = { now: base.now, timeZone: base.timeZone, role: base.role, projects: base.projects,
    decisions: shown, changes, talks: {}, run: null, fixes: {}, done: null };
  return withTidy(data, state).data;
}

/** The tidy-up, popup and global states on top of a normal day; `effects`: what approving does to the sample. */
export function withTidy(data: DecisionsData, state: DecisionState): { data: DecisionsData; effects: Effects } {
  const top = topNumber(data.decisions);
  const waits = state === "global" || state === "guest" ? [waitingDecision(data.now, top + 4)] : [];
  if (state === "tidy-reading") {
    return { data: { ...data, tidy: { garden: { run: { doing: "the second of three groups (data)" }, suggestions: [] } } },
      effects: {} };
  }
  if (state === "offer-limit" || state === "offer-reminder") {
    // two projects are due at "limit": one popup all the same
    return { data: { ...data, offers: state === "offer-limit"
      ? [{ project: "garden", occasion: "limit", grown: null }, { project: "recipes", occasion: "limit", grown: null }]
      : [{ project: "garden", occasion: "reminder", grown: 18 }] }, effects: {} };
  }
  if (state === "tidy-waiting" || state === "tidy-done" || state === "guest") {
    const more = { ...data, decisions: [...data.decisions, ...doubles(data.now, top + 1), ...waits] };
    const made = tidyOf(more, state === "tidy-done" ? "done" : "waiting");
    // what was approved is gone from the list
    const gone = new Set((made.tidy["garden"]?.suggestions ?? []).filter((one) => one.status === "approved")
      .flatMap((one) => made.effects[one.id]?.gone ?? []));
    return { data: { ...more, tidy: made.tidy, decisions: more.decisions.filter((item) => !gone.has(item.id)) },
      effects: made.effects };
  }
  return { data: { ...data, decisions: [...data.decisions, ...waits] }, effects: {} };
}
