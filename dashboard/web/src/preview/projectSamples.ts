// Made-up projects for the preview's Projects pages, one set per state the page can be shown in. Names and
// colours are those of Home's samples, so a project looks the same on both.
import type { GoalState, ProjectInfo, ProjectsData } from "../views/projectTypes.ts";
import type { Phase, PhaseState } from "../views/types.ts";
import { sample } from "./samples.ts";

export const PROJECT_STATES = [
  { id: "typical", label: "A normal day" },
  { id: "empty", label: "One empty project" },
  { id: "many", label: "Many projects" },
  { id: "first", label: "First project" },
  { id: "guest", label: "Read-only guest" },
] as const;

export type ProjectsState = (typeof PROJECT_STATES)[number]["id"];

export function isProjectsState(value: string): value is ProjectsState {
  return PROJECT_STATES.some((state) => state.id === value);
}

/** The project the "empty" state opens. */
export const EMPTY_ID = "blog";

const DAY = 24 * 60 * 60_000;
const HOME = sample("typical");
const ago = (ms: number): string => new Date(Date.parse(HOME.now) - ms).toISOString();

/** "Name:state" each; a phase's parts follow its own state. */
function phases(prefix: string, specs: readonly (readonly [string, PhaseState, number | null])[]): readonly Phase[] {
  return specs.map(([name, state, days], at) => ({
    id: `${prefix}-${at}`, name, state, etaMs: days === null ? null : days * DAY,
    subtasks: ["First part", "Second part", "Third part"].map((title, part) => ({
      id: `${prefix}-${at}-${part}`, title: `${title} of ${name.toLowerCase()}`,
      state: state === "done" ? "done" : state === "pending" ? "pending"
        : part === 0 ? "done" : part === 1 ? state : "pending",
    })),
  }));
}

const base = {
  canWrite: true, current: false, threads: [], paused: false, builtIn: false, phases: [], background: null,
  activity: "turn", decisions: 0, highlighted: false, lately: [], goals: [], reports: [], suggestions: [],
} as const;

/** "text" each, `days` apart, the newest first. */
const lately = (prefix: string, days: number, texts: readonly string[]): ProjectInfo["lately"] =>
  texts.map((text, at) => ({ id: `${prefix}-done-${at}`, at: ago((at * days + 1) * DAY), text }));

const goals = (prefix: string, specs: readonly (readonly [string, GoalState])[]): ProjectInfo["goals"] =>
  specs.map(([text, state], at) => ({ id: `${prefix}-goal-${at}`, text, state }));

const report = (id: string, title: string, days: number, text: string, list: readonly string[] = []):
  ProjectInfo["reports"][number] => ({ id, title, at: ago(days * DAY),
  blocks: [{ text }, ...(list.length === 0 ? [] : [{ heading: "In short" }, { list }])] });

const homeProject = (id: string) => HOME.projects.find((project) => project.id === id)!;

const GARDEN: ProjectInfo = {
  ...base, ...homeProject("garden"), activity: "working", place: "own", newcomers: ["Kim", "Noa"], about: "Plan what grows where in the vegetable beds, "
    + "with reminders for sowing and watering.", phases: HOME.phases!.steps, decisions: 23, highlighted: true,
  chat: { state: "ok", context: 172_000, threshold: 185_000, amber: 160_000, freshSession: 1.6, freshAmber: 2.0,
    freshRed: 2.4, freshClears: 10 },
  lately: lately("garden", 1, ["The beds are drawn to scale", "Sowing months added for 40 plants",
    "Watering reminders follow the weather", "Plant list sorted by family", "Photos can be added to a bed",
    "Frost dates for the region", "Print view for the shed wall"]),
  goals: goals("garden", [["Know what grows where", "done"], ["A reminder for every sowing", "doing"],
    ["A plan for next year", "open"], ["Plant list", "done"], ["Beds on a map", "done"]]),
  reports: [
    report("garden-soil", "What grows well in clay soil", 3, "Most of the list copes well with clay if the beds "
      + "are raised a little.", ["Beans, leeks and kale do well", "Carrots need a sandy bed"]),
    report("garden-water", "Watering with a rain barrel", 9, "One barrel covers the two small beds in a dry week."),
    report("garden-frost", "Frost dates", 16, "The last frost usually falls in the middle of April."),
    report("garden-goals", "Goals and notes", 30, "The goals as they were written down at the start."),
  ],
};
const RECIPES: ProjectInfo = {
  ...base, ...homeProject("recipes"), activity: "you", about: "The family's recipes in one place, with photos "
    + "and a shopping list.", decisions: 17,
  lately: lately("rec", 2, ["Photos shrink before they are saved", "Search finds ingredients"]),
  goals: goals("rec", [["Every family recipe in it", "done"], ["A shopping list from a week", "open"]]),
  reports: [report("rec-units", "Cups or grams", 8, "Grams throughout; cups stay as a note beside them.")],
  suggestions: [{ id: "rec-s1", text: "Keep deleted recipes for 30 days" },
    { id: "rec-s2", text: "Add a print view for one recipe" }],
  threads: [
    { id: "th-keep", needsYou: true, quiet: false, messages: [
      { from: "you", text: "Make deleting a recipe safer", at: ago(2 * DAY) },
      { from: "assistant", text: "Should a deleted recipe be kept for 30 days, in case it was a mistake?",
        at: ago(DAY) },
    ] },
    ...homeProject("recipes").threads,
  ],
  phases: phases("rec", [["Recipes", "done", null], ["Photos", "done", null], ["Search", "doing", 4],
    ["Shopping list", "pending", 11], ["Sharing", "pending", null]]),
};
const BIKES: ProjectInfo = {
  ...base, ...homeProject("bikes"), about: "A log of every ride, with distances and the bike used.",
  chat: { state: "ok", context: 64_000, threshold: 170_000, amber: 145_000, freshSession: null, freshAmber: null,
    freshRed: null, freshClears: 0 },
  decisions: 9, lately: lately("bike", 4, ["A ride can be logged from the phone"]), phases: phases("bike", [["Log a ride", "done", null], ["Old rides", "blocked", 16],
    ["Yearly totals", "pending", 20]]),
};
const TRIPS: ProjectInfo = {
  ...base, ...homeProject("trips"), paused: true, about: "Plans for weekends away: trains, places to stay and "
    + "what to pack.", decisions: 5,
  lately: lately("trip", 6, ["The packing list is nearly done"]),
  phases: phases("trip", [["Plan a trip", "done", null], ["Packing list", "finishing", 2],
    ["Costs", "pending", null]]),
};
const BACKUPS: ProjectInfo = {
  ...base, id: "photos", name: "Photo backup check", color: "#c2703a", activity: "turn",
  about: "Makes sure every photo has a second copy, and says which have none.", decisions: 6,
  lately: lately("photos", 7, ["212 new photos, all of them copied", "Two photos copied again"]),
  reports: [report("photos-copy", "Where the second copies are", 14, "All on the second disk, sorted by year.")],
  background: {
    steps: ["List the new photos", "Look for each one in the copy", "Report the missing ones"],
    schedule: { days: ["mon"], every: 1 }, nextAt: "2027-03-22T23:00:00+01:00", latestAfterDays: 10,
    last: { at: ago(2 * DAY), ok: true, text: "212 new photos, all of them copied." },
  },
};
const LINKS: ProjectInfo = {
  ...base, id: "links", name: "Dead link sweep", color: "#3f7fd1", activity: "idle",
  about: "Checks the links in the recipe box and lists the ones that no longer work.", decisions: 2,
  background: {
    steps: ["Open every link", "List the broken ones"], schedule: null, nextAt: null, latestAfterDays: null,
    last: { at: ago(19 * DAY), ok: false, text: "Stopped half way: the connection was lost." },
  },
};
const BLOG: ProjectInfo = {
  ...base, id: EMPTY_ID, name: "Old blog", color: "#7c8894", activity: "idle",
  about: "The travel blog of past summers, moved to plain pages.", decisions: 14,
  lately: lately("blog", 30, ["All posts moved to plain pages"]),
};
const SELF: ProjectInfo = {
  ...base, id: "self", name: "Self-improvement", color: "#7654ff", builtIn: true, activity: "turn",
  about: "AFClaude gets better at its own work: it looks at what went wrong in earlier work and fixes it.",
  decisions: 31, lately: lately("self", 5, ["Two small fixes, nothing to ask"]),
  background: {
    steps: ["Read what went wrong lately", "Fix what can be fixed", "Ask you about the rest"],
    schedule: { days: ["fri"], every: 2 }, nextAt: "2027-03-26T23:00:00+01:00", latestAfterDays: 21,
    last: { at: ago(5 * DAY), ok: true, text: "Two small fixes, nothing to ask." },
  },
};

const MORE = [
  ["Book club", "#b0518f"], ["Photo sorter", "#6b8f3a"], ["Budget sheet", "#2f8f76"], ["Language cards", "#a9762c"],
  ["Choir calendar", "#5a6fc0"], ["Bird list", "#8f5ca8"], ["Allotment rota", "#4f8a52"], ["Car costs", "#b35a4a"],
  ["Film diary", "#3d8aa6"], ["Knitting patterns", "#c0567a"], ["Board game scores", "#8d7a3e"],
  ["Guest list", "#6a7fa0"],
] as const;

const many = (): readonly ProjectInfo[] => MORE.map(([name, color], at) => ({
  ...base, id: `more-${at}`, name, color, about: `Everything about the ${name.toLowerCase()}.`,
  activity: at % 3 === 0 ? "idle" : "turn", paused: at % 5 === 4, decisions: at,
  phases: at % 3 === 0 ? [] : phases(`m${at}`, [["Start", "done", null], ["Lists", at % 2 === 0 ? "doing" : "pending",
    6 + at], ["Export", "pending", 14 + at]]),
}));

const TYPICAL = [GARDEN, RECIPES, BIKES, BACKUPS, TRIPS, LINKS, BLOG, SELF];

export function projectSample(state: ProjectsState): ProjectsData {
  const projects = state === "first" ? [SELF]
    : state === "empty" ? [GARDEN, BLOG, SELF]
      : state === "many" ? [...TYPICAL.slice(0, -1), ...many(), SELF]
        : state === "guest" ? TYPICAL.map((project) => ({ ...project, canWrite: false }))
          : TYPICAL;
  return { now: HOME.now, timeZone: HOME.timeZone, role: state === "guest" ? "viewer" : "owner", projects,
    places: { offered: "both", usual: "server" } };
}
