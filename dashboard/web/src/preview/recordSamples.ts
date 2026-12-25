// Made-up decisions for the owner preview: invented projects and rules, nothing from a real install.
import type { Author, Change, Decision, DecisionsData } from "../views/decisionModel.ts";
import type { HomeData } from "../views/types.ts";
import { sample } from "./samples.ts";

export const DECISION_STATES = [
  { id: "normal", label: "A normal day" },
  { id: "waiting", label: "One waiting for confirmation" },
  { id: "many", label: "500 decisions" },
  { id: "empty", label: "Nothing yet" },
  { id: "guest", label: "A guest who may only look" },
] as const;

export type DecisionState = (typeof DECISION_STATES)[number]["id"];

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

function written(now: string): Decision[] {
  return ROWS.map(([days, by, project, topics, title, words, reason, replaces, links], index) => ({
    id: ROWS.length - index, title, words, by, project, topics, reason, replaces,
    // the table counts from the top, the numbers from the oldest
    links: links.map((link) => ROWS.length + 1 - link),
    at: before(now, days * DAY),
    changed: replaces === null ? null : { at: before(now, days * DAY * 0.6), by: by.you ? "you" : by.name },
  }));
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
      id: total - first.length - index, title: fill(title), words: fill(words), topics,
      by: [YOU, YOU, SAM, CLAUDE][index % 4]!, project: projects[(index * 3) % projects.length]!,
      reason: index % 3 === 0 ? "So that it stays easy to use." : null, replaces: null, links: [],
      at: before(now, (125 + index * 0.9) * DAY), changed: null,
    };
  });
  const shift = total - first.length;
  return [...first.map((item) => ({ ...item, id: item.id + shift, links: item.links.map((link) => link + shift) })),
    ...made];
}

export function decisionSample(state: DecisionState): DecisionsData {
  const base: HomeData = sample(state === "guest" ? "guest" : "typical");
  const visible = new Set<string | null>([null, ...base.projects.map((project) => project.id)]);
  const all = state === "empty" ? [] : state === "many" ? many(base.now, 500) : written(base.now);
  const shown = all.filter((decision) => visible.has(decision.project))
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
