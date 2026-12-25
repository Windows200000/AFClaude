// Made-up decisions and notes for the owner preview: invented projects and rules, nothing from a real install.
import { BARE, type Author, type Change, type Decision, type DecisionsData } from "../views/decisionModel.ts";
import type { NotesData, Progress } from "../views/notesModel.ts";
import type { HomeData } from "../views/types.ts";
import { sample } from "./samples.ts";

export const DECISION_STATES = [
  { id: "normal", label: "A normal day" },
  { id: "waiting", label: "One waiting for confirmation" },
  { id: "many", label: "500 decisions" },
  { id: "empty", label: "Nothing yet" },
  { id: "guest", label: "A guest who may only look" },
] as const;

export const NOTES_STATES = [
  { id: "normal", label: "A normal day" },
  { id: "long", label: "A long history" },
  { id: "empty", label: "Nothing yet" },
  { id: "guest", label: "A guest who may only look" },
] as const;

export type DecisionState = (typeof DECISION_STATES)[number]["id"];
export type NotesState = (typeof NOTES_STATES)[number]["id"];

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const before = (now: string, ms: number): string => new Date(Date.parse(now) - ms).toISOString();

const YOU: Author = { name: "You", you: true };
const SAM: Author = { name: "Sam", you: false };
const CLAUDE: Author = { name: "AFClaude", you: false };

/** [days ago, author, project, topics, headline, words, reason, what it replaced, linked numbers] */
type Row = readonly [number, Author, string | null, readonly string[], string, string, string | null, string | null,
  readonly number[]];

const ROWS: readonly Row[] = [
  [0.2, YOU, "garden", ["look"], "Dates as day and month", "Write dates as 3 April, never as 04/03. Half of us read that the wrong way round.", "Two of us grew up with different date orders.", null, [3]],
  [1, YOU, null, ["messages"], "Short answers first", "Answer me in two or three lines. If I want the long version I will ask for it.", null, "Explain every change in full.", [11]],
  [2, YOU, "garden", ["data", "look"], "Centimetres everywhere", "Use centimetres everywhere, also for the old beds we measured in inches.", "One unit, so beds can be compared.", "Bed sizes may be typed in inches or centimetres.", [1]],
  [3, SAM, "recipes", ["look"], "Big text while cooking", "When a recipe is open the steps have to be readable from across the kitchen, even with flour on my glasses.", null, null, [6]],
  [4, CLAUDE, "recipes", ["data"], "Photos are stored twice", "Keep a small copy of every recipe photo for lists and the original for the recipe page.", "Lists loaded in 9 seconds with the originals.", null, [4]],
  [6, YOU, "recipes", ["data", "safety"], "Deleted recipes stay 30 days", "Never realy delete a recipe straight away. Keep it for a month in case somebody did it by mistkae.", "A recipe was lost once before there was a copy.", null, [19]],
  [8, YOU, null, ["safety", "money"], "Nothing that costs money", "Do not sign up for anything that costs money without asking me, not even a free trial that needs a card.", null, null, []],
  [9, YOU, "bikes", ["data"], "Miles for distances", "Show distances in miles. I think in miles when I ride.", null, null, [14]],
  [11, SAM, "trips", ["privacy"], "No live location", "The trip planner must not read where my phone is. I will type the town.", "Nobody should be able to follow where we are.", null, [10]],
  [13, CLAUDE, "trips", ["privacy"], "Share links expire", "A shared trip link stops working 14 days after the trip ends.", "Follows from not wanting to be followed.", null, [9]],
  [15, YOU, null, ["working hours"], "Nothing loud before nine", "No notices befor nine in the morning. Whatever happend at night can wait.", null, null, [2]],
  [18, YOU, "garden", ["messages"], "Frost warnings by evening", "Tell me abotu frost the evning before, not on teh morning when its too late.", null, null, [3]],
  [20, SAM, "recipes", ["data"], "Amounts per person", "Store amounts per person, then we can scale a recipe when the neighbours come.", null, null, []],
  [24, YOU, "bikes", ["data"], "Old rides are kept as they are", "Import the old rides exactly as they are in the file, even the obviously wrong ones. I will fix them myself.", "Guessed corrections would hide real mistakes.", null, [8]],
  [28, YOU, null, ["look"], "Dark by default", "Start everything dark. Light only if I switch it.", null, null, []],
  [33, YOU, "trips", ["money"], "Only free maps", "Use a map that costs nothing for the little we use it.", null, null, [7]],
  [39, CLAUDE, null, ["safety"], "A copy before every import", "Make a safety copy before anything imports or converts data.", "An import that goes wrong can then be undone.", null, [6, 14]],
  [45, SAM, "garden", ["look"], "Plants by their common names", "Show tomatoes as tomatoes, the Latin name only when I open the plant.", null, "Show the Latin name in the list.", []],
  [52, YOU, "recipes", ["safety"], "Guests only read", "Visitors can look at our recipes but must not be able to change a single word.", null, null, [6]],
  [61, YOU, null, ["working hours", "money"], "Keep the last tenth free", "Always leave me a tenth of the weekly usage, I might need it on Sunday.", null, null, [7]],
  [70, YOU, "bikes", ["look"], "One chart is enough", "I want one line that shows the year so far. No dashboard full of charts.", null, null, []],
  [84, SAM, "trips", ["data"], "Packing list per person", "Each of us has their own packing list, and there is one shared list for the tent and the stove.", null, null, []],
  [96, CLAUDE, "bikes", ["data", "safety"], "Imports can be repeated", "Importing the same file twice must not count a ride twice.", "Found while testing with the old rides.", null, [14, 17]],
  [120, YOU, "garden", ["data"], "Beds are rectangles", "Do not bother with round beds, ours are all rectangles.", null, null, []],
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
    links: [["refines", "Centimetres everywhere"]],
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
  "No live location": { keywords: ["location", "privacy"], source: "Said in a message of yours" },
  "Keep the last tenth free": {
    keywords: ["usage", "budget"], source: "Said in a chat",
    links: [["replaces", "Nothing that costs money"]],
    supersedes: "Using the whole week",
  },
};

function written(now: string): Decision[] {
  // the table counts from the top, the numbers from the oldest
  const idOf = (title: string): number => ROWS.length - ROWS.findIndex((row) => row[4] === title);
  return ROWS.map(([days, by, project, topics, title, words, reason, replaces, links], index) => {
    const extra = EXTRA[title] ?? {};
    return {
      ...BARE, id: ROWS.length - index, title, words, by, project, topics, at: before(now, days * DAY),
      reading: extra.reading ?? reason, before: replaces,
      changed: replaces === null ? null : { at: before(now, days * DAY * 0.6), by: by.you ? "you" : by.name },
      also: (extra.also ?? []).map(([label, said, ago]) => ({ label, words: said, at: before(now, ago * DAY) })),
      rule: extra.rule ?? null, scope: extra.scope ?? null, keywords: extra.keywords ?? [],
      source: extra.source ?? null, status: extra.status ?? null, supersedes: extra.supersedes ?? null,
      confirmed: extra.confirmed === undefined ? null : { at: before(now, extra.confirmed * DAY), by: "you" },
      links: [...(extra.links ?? []).map(([kind, other, part]) => ({ to: idOf(other), kind, part: part ?? null })),
        ...links.map((link) => ({ to: ROWS.length + 1 - link, kind: "refines" as const, part: null }))]
        .filter((link, at, all) => all.findIndex((one) => one.to === link.to) === at),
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
      ...BARE, id: total - first.length - index, title: fill(title), words: fill(words), topics,
      by: [YOU, YOU, SAM, CLAUDE][index % 4]!, project: projects[(index * 3) % projects.length]!,
      reading: index % 3 === 0 ? "So that it stays easy to use." : null,
      at: before(now, (125 + index * 0.9) * DAY),
    };
  });
  const shift = total - first.length;
  return [...first.map((item) => ({ ...item, id: item.id + shift,
    links: item.links.map((link) => ({ ...link, to: link.to + shift })) })),
    ...made];
}

export function decisionSample(state: DecisionState): DecisionsData {
  const base: HomeData = sample(state === "guest" ? "guest" : "typical");
  const visible = new Set<string | null>([null, ...base.projects.map((project) => project.id)]);
  const all = state === "empty" ? [] : state === "many" ? many(base.now, 500) : written(base.now);
  // one of AFClaude's own that would change what a person decided
  const proposal: Decision = { ...BARE, id: Math.max(0, ...all.map((item) => item.id)) + 1, project: "bikes",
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
  return { now: base.now, timeZone: base.timeZone, role: base.role, projects: base.projects, decisions: shown,
    changes, talks: {}, run: null, fixes: {}, done: null };
}

const PROGRESS: readonly (readonly [number, string, string])[] = [
  [11, "garden", "The time of day for reminders can be picked."],
  [12, "garden", "Watering reminders skip beds that have no plants."],
  [13, "recipes", "Photos are shrunk on upload; the list opens in about a second."],
  [14, "recipes", "The originals of all photos are kept for 30 days."],
  [35, "bikes", "340 old rides read from the file, none counted twice."],
  [36, "garden", "A plan can be shared by a link."],
  [58, "trips", "Train times can be typed in by hand."],
  [60, "recipes", "Sorting by cooking time is in the sort menu."],
  [83, "garden", "Sowing reminders send at the chosen time."],
  [106, "bikes", "A yearly total appears under the list."],
  [130, "recipes", "Recipes can be scaled to the number of people."],
  [132, "trips", "Packing lists can be copied from an earlier trip."],
];

const GOALS: readonly (readonly [string, "done" | "doing" | "open", string])[] = [
  ["garden", "done", "Keep a list of the plants and their sowing months"],
  ["garden", "done", "Lay out beds and put plants in them"],
  ["garden", "doing", "Remind of sowing and watering"],
  ["garden", "doing", "Share a plan with someone who only looks"],
  ["garden", "open", "Print one page per bed"],
  ["recipes", "done", "Add recipes with photos"],
  ["recipes", "doing", "Find a recipe by what is in the fridge"],
  ["recipes", "open", "Make a shopping list from several recipes"],
  ["bikes", "doing", "Bring in the old rides"],
  ["bikes", "open", "Show the year at a glance"],
  ["trips", "open", "Plan a trip with packing lists"],
];

export function notesSample(state: NotesState): NotesData {
  const base = sample(state === "guest" ? "guest" : "typical");
  const visible = new Set<string | null>([null, ...base.projects.map((project) => project.id)]);
  const empty = state === "empty";
  const own = <T extends { readonly project: string | null }>(items: readonly T[]): readonly T[] =>
    empty ? [] : items.filter((item) => visible.has(item.project));
  const at = (hours: number): string => before(base.now, hours * HOUR);
  const written: Progress[] = PROGRESS.map(([hours, project, text], index) =>
    ({ id: `p${index}`, project, at: at(hours), text }));
  if (state === "long") {
    for (let index = 0; index < 600; index += 1) {
      const [, project, text] = PROGRESS[index % PROGRESS.length]!;
      written.push({ id: `l${index}`, project, at: at(150 + index * 7), text });
    }
  }
  return {
    now: base.now,
    timeZone: base.timeZone,
    role: base.role,
    projects: base.projects,
    lastRun: empty ? null : {
      from: "2027-03-16T23:00:00+01:00",
      to: "2027-03-17T04:40:00+01:00",
      projects: own([
        { project: "garden", done: ["The time of day for reminders can be picked",
          "Watering reminders skip empty beds"], stuck: "Grouping the plant list waits for your answer." },
        { project: "recipes", done: ["Photos are smaller, the list opens in about a second"], stuck: null },
      ]),
    },
    nextAt: empty ? null : "2027-03-17T23:00:00+01:00",
    next: own([
      { project: "garden", what: "Let a guest only look at a shared plan" },
      { project: "garden", what: "Printing, one page per bed" },
      { project: "recipes", what: "Search by what is in the fridge" },
    ]),
    progress: own(written),
    goals: own(GOALS.map(([project, goalState, text], index) =>
      ({ id: `g${index}`, project, state: goalState, text }))),
    reports: own([
      { id: "r1", project: "garden", at: at(20), title: "Where frost warnings can come from", blocks: [
        { text: "I compared three free weather services for the next night's lowest temperature." },
        { heading: "What I found" },
        { list: ["Two of them give a value per town, one only per region.",
          "All three were within 2 degrees of each other last week.", "None of them needs a sign-up."] },
        { heading: "What I suggest" },
        { text: "Use the first one and warn below 3 degrees, so there is room for a cold corner of the garden. "
          + "Nothing is built yet." },
      ] },
      { id: "r2", project: "recipes", at: at(60), title: "Why the recipe list was slow", blocks: [
        { text: "The list loaded every photo in full size, about 4 MB each, to show it as a small square." },
        { heading: "The change" },
        { text: "A small copy is now made when a photo is added. The originals are kept and shown on the recipe." },
      ] },
      { id: "r3", project: "bikes", at: at(110), title: "What is in the old ride file", blocks: [
        { text: "340 rides over four years, all in kilometres. 6 have no date, 2 are longer than 400 km and look "
          + "like typing mistakes." },
      ] },
    ]),
    past: empty ? [] : own([
      { id: "x1", project: "garden", at: at(3 * 24), title: "Sharing needs a decision",
        text: "A shared plan can be view-only or editable; view-only is built first.",
        replies: [{ from: "you" as const, text: "View-only is right.", at: at(3 * 24 - 2) },
          { from: "assistant" as const, text: "Good, view-only it is.", at: at(3 * 24 - 2.5) }] },
      { id: "x2", project: null, at: at(6 * 24), title: "A night without a run",
        text: "Your weekly usage was nearly full, so no work was done that night.", replies: [] },
      { id: "x3", project: "recipes", at: at(9 * 24), title: "Dark mode added",
        text: "It follows the switch at the bottom of the menu.", replies: [] },
    ]),
  };
}
