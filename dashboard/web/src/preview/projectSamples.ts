// Made-up projects for the preview's Projects pages, one set per state the page can be shown in. Names and
// colours are those of Home's samples, so a project looks the same on both.
import type { ProjectInfo, ProjectsData } from "../views/projectTypes.ts";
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
const later = (ms: number): string => new Date(Date.parse(HOME.now) + ms).toISOString();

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
  activity: "turn", decisions: 0, notes: 0,
} as const;

const homeProject = (id: string) => HOME.projects.find((project) => project.id === id)!;

const GARDEN: ProjectInfo = {
  ...base, ...homeProject("garden"), activity: "working", about: "Plan what grows where in the vegetable beds, "
    + "with reminders for sowing and watering.", phases: HOME.phases!.steps, decisions: 23, notes: 4,
};
const RECIPES: ProjectInfo = {
  ...base, ...homeProject("recipes"), activity: "you", about: "The family's recipes in one place, with photos "
    + "and a shopping list.", decisions: 17, notes: 3,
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
  decisions: 9, notes: 2, phases: phases("bike", [["Log a ride", "done", null], ["Old rides", "blocked", 16],
    ["Yearly totals", "pending", 20]]),
};
const TRIPS: ProjectInfo = {
  ...base, ...homeProject("trips"), paused: true, about: "Plans for weekends away: trains, places to stay and "
    + "what to pack.", decisions: 5, notes: 1,
  phases: phases("trip", [["Plan a trip", "done", null], ["Packing list", "finishing", 2],
    ["Costs", "pending", null]]),
};
const BACKUPS: ProjectInfo = {
  ...base, id: "photos", name: "Photo backup check", color: "#c2703a", activity: "turn",
  about: "Makes sure every photo has a second copy, and says which have none.", decisions: 6, notes: 2,
  background: {
    steps: ["List the new photos", "Look for each one in the copy", "Report the missing ones"],
    schedule: "Every Monday night", nextAt: later(5 * DAY), latestAfterDays: 10,
    last: { at: ago(2 * DAY), ok: true, text: "212 new photos, all of them copied." },
  },
};
const LINKS: ProjectInfo = {
  ...base, id: "links", name: "Dead link sweep", color: "#3f7fd1", activity: "idle",
  about: "Checks the links in the recipe box and lists the ones that no longer work.", decisions: 2, notes: 0,
  background: {
    steps: ["Open every link", "List the broken ones"], schedule: null, nextAt: null, latestAfterDays: null,
    last: { at: ago(19 * DAY), ok: false, text: "Stopped half way: the connection was lost." },
  },
};
const BLOG: ProjectInfo = {
  ...base, id: EMPTY_ID, name: "Old blog", color: "#7c8894", activity: "idle",
  about: "The travel blog of past summers, moved to plain pages.", decisions: 14, notes: 2,
};
const SELF: ProjectInfo = {
  ...base, id: "self", name: "Self-improvement", color: "#7654ff", builtIn: true, activity: "turn",
  about: "AFClaude gets better at its own work: it looks at what went wrong in earlier work and fixes it.",
  decisions: 31, notes: 6,
  background: {
    steps: ["Read what went wrong lately", "Fix what can be fixed", "Ask you about the rest"],
    schedule: "Every second week", nextAt: later(9 * DAY), latestAfterDays: 21,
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
  activity: at % 3 === 0 ? "idle" : "turn", paused: at % 5 === 4, decisions: at, notes: at % 3,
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
  return { now: HOME.now, timeZone: HOME.timeZone, role: state === "guest" ? "viewer" : "owner", projects };
}
