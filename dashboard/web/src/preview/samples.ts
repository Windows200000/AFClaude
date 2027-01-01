// Made-up data for the owner preview (docs/phase6a_plan.md §3.1, step S1): invented projects,
// questions and numbers, one set per state Home can be in. Nothing here comes from a real
// install. Times are fixed, so the page reads the same whenever it is opened.
import type { HomeData, PostEntry, Thread } from "../views/types.ts";
import { SENT } from "./sampleFiles.ts";
import { FROST, GONE, GROUPINGS } from "./samplePictures.ts";

export const SCENARIOS = [
  { id: "typical", label: "A normal day" },
  { id: "quiet", label: "Nothing waiting" },
  { id: "problem", label: "Something is wrong" },
  { id: "editor", label: "Someone who helps on two projects" },
  { id: "guest", label: "Read-only guest" },
  { id: "one", label: "Someone on one project only" },
  { id: "first", label: "First sign-in" },
  { id: "loading", label: "Still loading" },
  { id: "offline", label: "No connection" },
] as const;

export type Scenario = (typeof SCENARIOS)[number]["id"];

export function isScenario(value: string): value is Scenario {
  return SCENARIOS.some((scenario) => scenario.id === value);
}

const NOW = "2027-03-17T15:40:00+01:00";

function ago(minutes: number): string {
  return new Date(new Date(NOW).getTime() - minutes * 60_000).toISOString();
}

const HOURS = 60;
const DAYS = 24 * HOURS;
const DAY_MS = DAYS * 60_000;

/** A message kept for the next run (D-250). */
function kept(id: string, text: string, minutes: number): Thread {
  return { id, needsYou: false, quiet: false, messages: [{ from: "you", text, at: ago(minutes), noted: true }] };
}

const PRINTING: Thread = {
  id: "th-print",
  needsYou: true,
  quiet: false,
  messages: [
    { from: "you", text: "Can a plan be printed?", at: ago(55) },
    {
      from: "assistant",
      text: "Yes. One page per bed reads well; a single overview page gets very small with more than six beds. "
        + "Which one should I build?",
      at: ago(48),
      suggestions: ["Build one page per bed", "Build the overview page"],
    },
  ],
};

/** What other users did since, for the postbox (D-634). */
const POST: readonly PostEntry[] = [
  { id: "po-1", who: "Kim", what: "answered", project: "garden", at: ago(20),
    title: "Should the plan show the paths between the beds?", answer: "Yes, as thin grey lines." },
  { id: "po-2", who: "Sam", what: "changed", project: "recipes", at: ago(2 * HOURS), title: "Units in recipes",
    change: { before: "Show amounts in cups and spoons.", after: "Show amounts in grams and spoons." } },
  { id: "po-3", who: "Alex", what: "decided", project: "bikes", at: ago(6 * HOURS),
    title: "Rides under one kilometre are not counted" },
  { id: "po-4", who: "Kim", what: "decided", project: "garden", at: ago(1 * DAYS),
    title: "Reminders come in the evening, not at night" },
  { id: "po-5", who: "Alex", what: "changed", project: null, at: ago(2 * DAYS), title: "When work may start",
    change: { before: "Work may start at ten at night.", after: "Work may start at eleven at night, never on Sunday." } },
];

const TYPICAL: HomeData = {
  load: "ok",
  now: NOW,
  timeZone: "Europe/Berlin",
  role: "owner",
  paused: null,
  runner: "idle",
  problems: [],
  questions: [
    {
      id: "q-group",
      project: "garden",
      text: "How should the plant list be grouped?",
      pictures: GROUPINGS,
      options: [
        { key: "A", text: "By bed" },
        { key: "B", text: "By sowing month" },
        { key: "C", text: "By plant family" },
      ],
      blocking: true,
      at: ago(2 * HOURS),
    },
    {
      id: "q-trash",
      project: "recipes",
      text: "Should a deleted recipe be kept for 30 days, in case it was a mistake? To see how many were deleted "
        + "lately, run this on the server:\n```\nrecipe-book list --deleted --since 90-days\n```",
      options: [],
      blocking: false,
      at: ago(1 * DAYS),
    },
  ],
  proposals: [
    {
      id: "p-units",
      project: "bikes",
      text: "You chose to show distances in miles. All the old rides to be imported are in kilometres. "
        + "Show kilometres instead?",
      at: ago(5 * HOURS),
    },
  ],
  notices: [
    {
      id: "n-night",
      project: null,
      title: "Last night was skipped",
      text: "Your weekly usage was nearly full, so no work was done. It carries on tonight. To see how full it is, "
        + "run this on the server:\n```\nafclaude status\n```",
      at: ago(8 * HOURS),
      replies: [],
    },
    {
      id: "n-photos",
      project: "recipes",
      title: "Recipe photos are smaller now",
      text: "All photos were shrunk so the list loads faster. The originals are kept for 30 days; reply if you "
        + "want them back.",
      at: ago(1 * DAYS),
      replies: [
        { from: "other", by: "Sam", text: "Please keep the originals of the soups.", at: ago(20 * HOURS) },
        { from: "assistant", text: "Done: those are kept for good.", at: ago(19 * HOURS) },
      ],
    },
    {
      id: "n-train",
      project: "trips",
      title: "Train times can be added by hand",
      text: "Looking them up automatically is not possible yet.",
      pictures: [GONE],
      at: ago(3 * DAYS),
      replies: [],
    },
    {
      id: "n-frost",
      project: "garden",
      title: "Frost warnings are ready to try",
      text: "They show on the plan of every bed that has plants in it. How the warning is worked out: "
        + "https://example.org/garden-planner/help/weather/frost-warnings#how-it-is-worked-out.",
      pictures: [FROST],
      at: ago(2 * DAYS),
      // put away by the reader, and back since somebody replied (D-636)
      dismissedAt: ago(1 * DAYS),
      replies: [{ from: "other", by: "Kim", text: "The warning for bed 3 is wrong, it stands by the wall.",
        at: ago(2 * HOURS) }],
    },
  ],
  usage: {
    session: { percent: 42, resetsAt: "2027-03-17T16:20:00+01:00" },
    week: { percent: 61, resetsAt: "2027-03-21T03:00:00+01:00" },
    readAt: ago(3),
  },
  holding: { kind: "until", at: "2027-03-17T23:00:00+01:00" },
  owner: {
    fill: { toFullMs: 2 * 60 * 60_000, lastRun: { at: ago(11 * HOURS), from: 3, to: 96 }, topUpAt: null },
    forecast: { weekEnd: 78, threshold: 94 },
    expectedStart: "2027-03-18T04:00:00+01:00",
    context: { tokens: 80_000, estimated: false, threshold: 210_000, amber: 185_000, breakEven: 140_000 },
    cache: { expiresAt: "2027-03-17T16:40:00+01:00", rereadSession: 2.1, rereadWeek: 0.2,
      freshSession: 1.6, freshWeek: 0.25, freshEstimated: false, freshAmber: 2.0, freshRed: 2.4 },
    host: { ranAt: ago(12), total: 18, issues: [] },
    split: { afclaudePoints: 23, ownPoints: 38 },
    review: { at: "2027-04-02T10:00:00+02:00", label: "Next usage review" },
  },
  phases: {
    project: "garden",
    steps: [
      { id: "s1", name: "Plant list", state: "done", etaMs: null,
        subtasks: [
          { id: "s1-1", title: "Add and edit plants", state: "done" },
          { id: "s1-2", title: "Sort by name", state: "done" },
          { id: "s1-3", title: "Sowing months", state: "done" },
        ] },
      { id: "s2", name: "Bed layout", state: "done", etaMs: null,
        subtasks: [
          { id: "s2-1", title: "Draw a bed", state: "done" },
          { id: "s2-2", title: "Put plants in it", state: "done" },
        ] },
      { id: "s3", name: "Reminders", state: "finishing", etaMs: 1 * DAY_MS,
        subtasks: [
          { id: "s3-1", title: "Sowing reminders", state: "done" },
          { id: "s3-2", title: "Watering reminders", state: "done" },
          { id: "s3-3", title: "Pick the time of day", state: "finishing" },
        ] },
      { id: "s4", name: "Sharing", state: "doing", etaMs: 3 * DAY_MS,
        subtasks: [
          { id: "s4-1", title: "Share a plan by link", state: "done" },
          { id: "s4-2", title: "Let a guest only look", state: "doing" },
          { id: "s4-3", title: "Stop sharing", state: "pending" },
          { id: "s4-4", title: "Group the plant list", state: "blocked" },
        ] },
      { id: "s5", name: "Printing", state: "pending", etaMs: 7 * DAY_MS,
        subtasks: [
          { id: "s5-1", title: "One page per bed", state: "pending" },
          { id: "s5-2", title: "Page with all beds", state: "pending" },
        ] },
      { id: "s6", name: "Weather", state: "blocked", etaMs: 14 * DAY_MS,
        subtasks: [
          { id: "s6-1", title: "Read the forecast", state: "done" },
          { id: "s6-2", title: "Frost warning for planted beds", state: "blocked" },
          { id: "s6-3", title: "Rain instead of watering", state: "pending" },
        ] },
      { id: "s7", name: "Phone app", state: "pending", etaMs: null, subtasks: [] },
    ],
  },
  lineup: [
    { project: "garden", stage: "Printing", etaMs: 7 * DAY_MS },
    { project: "recipes", stage: "Search", etaMs: 9 * DAY_MS },
    { project: "bikes", stage: "Old rides", etaMs: 16 * DAY_MS },
    { project: "recipes", stage: "Shopping list", etaMs: null },
    { project: "trips", stage: "Packing list", etaMs: null },
  ],
  lastRun: { from: ago(12 * HOURS), to: ago(11 * HOURS), projects: [
    { project: "garden", stuck: null, done: ["The beds are drawn to scale", "Sowing months added for 40 plants",
      "A first print of the plan"] },
    { project: "recipes", stuck: "it needs to know whether to use cups or grams.",
      done: ["Photos shrink before they are saved"] },
  ] },
  projects: [
    {
      id: "garden",
      name: "Garden planner",
      color: "#19838f",
      current: true,
      canWrite: true,
      threads: [
        PRINTING,
        kept("th-beds", "Let me move beds by dragging them", 3 * HOURS),
        kept("th-shade", "Mark which beds are in shade", 170),
        kept("th-water", "A watering note for each plant would help", 160),
        kept("th-harvest", "Show the expected harvest month next to every plant, also for the ones sown indoors", 140),
        kept("th-search", "Search the plant list", 120),
        kept("th-metric", "Use centimetres everywhere", 95),
        kept("th-undo", "An undo for a plant moved by mistake", 70),
        kept("th-cards", "Bigger text on the plant cards", 50),
        {
          id: "th-calendar",
          needsYou: false,
          quiet: false,
          messages: [{ from: "you", text: "Could the sowing reminders also go to my calendar?", at: ago(12) }],
        },
      ],
    },
    {
      id: "recipes",
      name: "Recipe box",
      color: "#9c585f",
      current: false,
      canWrite: true,
      threads: [
        {
          id: "th-photos",
          needsYou: false,
          quiet: false,
          messages: [
            { from: "you", text: "Did the photo upload get faster?", at: ago(3 * HOURS) },
            { from: "assistant", text: "Yes, a photo now takes about 2 seconds instead of 9.", at: ago(170), files: SENT },
            { from: "assistant", text: "The old photos were shrunk too.", at: ago(140) },
          ],
        },
        {
          id: "th-sort",
          needsYou: false,
          quiet: true,
          messages: [
            { from: "you", text: "Can I sort recipes by cooking time?", at: ago(2 * DAYS) },
            { from: "assistant", text: "Yes, it is in the sort menu now.", at: ago(2 * DAYS - 6) },
          ],
        },
      ],
    },
    {
      id: "bikes",
      name: "Bike log",
      color: "#8885e1",
      current: false,
      canWrite: true,
      threads: [
        kept("th-yearly", "Add a yearly total to the overview", 1 * DAYS),
        {
          id: "th-total",
          needsYou: false,
          quiet: false,
          messages: [{
            from: "you",
            text: "Which rides are missing from last summer?",
            at: ago(95),
            heldUntil: "2027-03-17T23:00:00+01:00",
          }],
        },
      ],
    },
    {
      id: "trips",
      name: "Trip planner",
      color: "#8a8b2d",
      current: false,
      canWrite: true,
      threads: [],
    },
  ],
  post: POST,
  past: [
    { id: "h1", project: "garden", text: "Which unit for bed sizes?", outcome: "Answered: centimetres",
      at: ago(3 * DAYS) },
    { id: "h2", project: "recipes", text: "Is there a dark mode?", outcome: "Put away", at: ago(6 * DAYS) },
    { id: "h3", project: "garden", text: "Keep the last 5 versions of a plan", outcome: "Confirmed",
      at: ago(9 * DAYS) },
    { id: "h4", project: "recipes", text: "The photo folder was nearly full", outcome: "Put away", at: ago(10 * DAYS),
      more: { text: "Old pictures were made smaller, so there is room again. Nothing was deleted.", replies: [
        { from: "you", text: "Good, keep the originals on the other disk.", at: ago(10 * DAYS) },
        { from: "assistant", text: "Done: they are copied there.", at: ago(10 * DAYS) },
      ] } },
  ],
};

const QUIET: HomeData = {
  ...TYPICAL,
  post: [],
  runner: "working",
  questions: [],
  proposals: [],
  notices: [],
  holding: { kind: "now" },
  // a run is filling the session: the cache is about to run out, the rest of the week is used later
  owner: TYPICAL.owner && {
    ...TYPICAL.owner,
    fill: { toFullMs: 2 * 60 * 60_000, lastRun: { at: ago(11 * HOURS), from: 3, to: 96 },
      topUpAt: "2027-03-17T15:50:00+01:00" },
    cache: { expiresAt: "2027-03-17T15:48:00+01:00", rereadSession: 1.2, rereadWeek: 0.1,
      freshSession: 1.6, freshWeek: 0.25, freshEstimated: false, freshAmber: 2.0, freshRed: 2.4 },
    context: { tokens: 172_000, estimated: false, threshold: 185_000, amber: 160_000, breakEven: 140_000 },
  },
  phases: TYPICAL.phases,
  projects: TYPICAL.projects.map((project) => ({
    ...project,
    threads: project.threads.filter((thread) => thread.id === "th-sort"),
  })),
};

const PROBLEM: HomeData = {
  ...TYPICAL,
  runner: "problem",
  paused: { since: ago(4 * HOURS), reason: "Stopped after an error while saving. Nothing was lost",
    byError: true },
  problems: [
    { kind: "backup", since: ago(2 * DAYS) },
    { kind: "login", since: "2027-03-16T23:40:00+01:00", text: "Paste this into a terminal on the server (Remote "
      + "Control can't do it):\n```\nCLAUDE_CONFIG_DIR=/srv/afclaude/claude claude auth login\n```" },
  ],
  usage: {
    session: { percent: 8, resetsAt: "2027-03-17T19:00:00+01:00" },
    week: { percent: 93, resetsAt: "2027-03-18T04:30:00+01:00" },
    readAt: ago(4 * HOURS),
  },
  holding: { kind: "paused" },
  owner: TYPICAL.owner && {
    ...TYPICAL.owner,
    forecast: { weekEnd: 99, threshold: 94 },
    expectedStart: null,
    context: { tokens: 226_000, estimated: true, threshold: 220_000, amber: 195_000, breakEven: 140_000 },
    cache: { expiresAt: "2027-03-17T11:40:00+01:00", rereadSession: 4.3, rereadWeek: 0.4,
      freshSession: 2.1, freshWeek: 0.33, freshEstimated: false, freshAmber: 2.0, freshRed: 2.4 },
    host: {
      ranAt: ago(20),
      total: 18,
      issues: [
        { level: "fail", name: "Safety copy", detail: "no new copy for 2 days",
          fix: "check that the backup disk is connected" },
        { level: "warn", name: "Disk space", detail: "91% full", fix: "delete old logs" },
        { level: "warn", name: "Updates", detail: "a restart is waiting", fix: "restart the server when quiet" },
      ],
    },
    split: { afclaudePoints: 58, ownPoints: 35 },
  },
  projects: TYPICAL.projects.map((project) => project.id !== "bikes" ? project : {
    ...project,
    threads: [{
      id: "th-failed",
      needsYou: false,
      quiet: false,
      messages: [{ from: "you", text: "Please stop importing until I have checked the file.", at: ago(30),
        failed: true }],
    }],
  }),
};

/** An added user's Home: their projects only, and nothing of the owner's (D-298). */
const EDITOR: HomeData = {
  ...TYPICAL,
  role: "editor",
  owner: null,
  notices: [],
  // waits for the owner: shown, with nothing to press (D-322)
  proposals: [{ id: "p-water", project: "garden",
    text: "The owner chose watering reminders at eight. Half the beds get sun by seven. Remind at seven instead?",
    at: ago(9 * HOURS) }],
  past: TYPICAL.past.filter((item) => item.project !== "bikes" && item.project !== "trips"),
  // may write in one of the two, only read the other
  projects: TYPICAL.projects.filter((project) => project.id !== "bikes" && project.id !== "trips")
    .map((project) => project.id === "garden" ? project : { ...project, canWrite: false, threads: [] }),
  lineup: TYPICAL.lineup.filter((item) => item.project !== "bikes" && item.project !== "trips"),
  lastRun: TYPICAL.lastRun && { ...TYPICAL.lastRun,
    projects: TYPICAL.lastRun.projects.filter((item) => item.project !== "bikes" && item.project !== "trips") },
  questions: TYPICAL.questions.filter((question) => question.project !== "bikes"),
  // only what is about their two projects (D-620)
  post: POST.filter((entry) => entry.project === "garden" || entry.project === "recipes"),
};

/** Someone let into one project only: nothing about any other reaches them, in the postbox either. */
const ONE: HomeData = {
  ...EDITOR,
  projects: EDITOR.projects.filter((project) => project.id === "recipes").map((project) => ({ ...project, canWrite: true })),
  notices: TYPICAL.notices.filter((notice) => notice.project === "recipes"),
  questions: TYPICAL.questions.filter((question) => question.project === "recipes"),
  proposals: [],
  phases: null,
  lineup: TYPICAL.lineup.filter((item) => item.project === "recipes"),
  past: TYPICAL.past.filter((item) => item.project === "recipes"),
  lastRun: TYPICAL.lastRun && { ...TYPICAL.lastRun,
    projects: TYPICAL.lastRun.projects.filter((item) => item.project === "recipes") },
  post: POST.filter((entry) => entry.project === "recipes"),
};

/** A first sign-in: nothing from before it (D-637). */
const FIRST: HomeData = { ...EDITOR, notices: [], post: [], past: [] };

const GUEST: HomeData = {
  ...EDITOR,
  role: "viewer",
  notices: [],
  // past notices are not for someone who may only look
  past: EDITOR.past.filter((item) => item.more === undefined),
  projects: EDITOR.projects.map((project) => ({ ...project, canWrite: false, threads: [] })),
};

export function sample(scenario: Scenario): HomeData {
  switch (scenario) {
    case "typical": return TYPICAL;
    case "quiet": return QUIET;
    case "problem": return PROBLEM;
    case "editor": return EDITOR;
    case "guest": return GUEST;
    case "one": return ONE;
    case "first": return FIRST;
    case "loading": return { ...TYPICAL, load: "loading" };
    case "offline": return { ...TYPICAL, load: "unreachable", runner: "problem" };
  }
}
