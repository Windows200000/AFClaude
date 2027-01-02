// What the Projects pages show, as plain data: the list and each project's own page are functions of it. The
// preview fills it with made-up data (preview/projectSamples.ts); 6c swaps that for the API's types. A project
// is Home's `Project` (name, colour, conversations) with what only these pages need.
import type { ComponentChildren } from "preact";
import { DAY_NAMES, DAYS, type Day } from "./hoursModel.ts";
import type { Phase, Project, ProjectChat, Role } from "./types.ts";

import type { Place, Places } from "./places.ts";
/** What a project is doing: a pause goes before the rest, and is told apart by `paused`. */
export type Activity = "working" | "you" | "turn" | "idle";
export type ProjectState = Activity | "paused";

export interface Run {
  readonly at: string;
  readonly ok: boolean;
  /** One line: what it found or why it stopped. */
  readonly text: string;
}

export interface Done {
  readonly id: string;
  readonly at: string;
  readonly text: string;
}

export type GoalState = "done" | "doing" | "open";

export interface Goal {
  readonly id: string;
  readonly text: string;
  readonly state: GoalState;
}

export type Passage = { readonly heading: string } | { readonly text: string } | { readonly list: readonly string[] };

export interface Report {
  readonly id: string;
  readonly title: string;
  readonly at: string;
  readonly blocks: readonly Passage[];
  /** What the opened document shows instead of `blocks`: the real app's adapter reads it then. */
  readonly body?: () => ComponentChildren;
}

export interface Suggestion {
  readonly id: string;
  readonly text: string;
}

/** The nights a repeating project starts by itself, every week or every second one. */
export interface Schedule {
  readonly days: readonly Day[];
  readonly every: 1 | 2;
}

export function scheduleWords({ days, every }: Schedule): string {
  const names = DAYS.filter((day) => days.includes(day)).map((day) => DAY_NAMES[day]);
  const nights = names.length === DAYS.length ? "every night"
    : names.length === 1 ? `${names[0]} night`
      : `${names.slice(0, -1).join(", ")} and ${names.at(-1)} nights`;
  if (every === 2) return `Every second week, ${nights}`;
  return names.length === 1 ? `Every ${nights}` : nights[0]!.toUpperCase() + nights.slice(1);
}

/** A project whose work repeats a fixed flow (D-485, D-486). */
export interface Background {
  readonly steps: readonly string[];
  /** Null: only when somebody presses the button (D-487). */
  readonly schedule: Schedule | null;
  readonly last: Run | null;
  readonly nextAt: string | null;
  /** It may wait for more important work, but no longer than this; null: no limit. */
  readonly latestAfterDays: number | null;
}

export interface ProjectInfo extends Project {
  /** Of the name and description, sent back with a change of one; none in the preview. */
  readonly version?: string;
  /** What it is for: the project's description (D-301). */
  readonly about: string;
  readonly activity: Activity;
  readonly paused: boolean;
  /** Where its chats run; left out: the usual place (D-455). */
  readonly place?: Place;
  /** Who would get a way into the server if its chats moved there, as the server works it out (D-455). */
  readonly newcomers?: readonly string[];
  /** AFClaude's own project, on every install: its name and purpose are fixed, and it can't be deleted. */
  readonly builtIn: boolean;
  /** How much waits for the reader here, where the server counts it (open questions too); left out: the
   * conversations in `threads` that do. */
  readonly forYou?: number;
  readonly phases: readonly Phase[];
  /** Null: an ordinary project, worked through phase by phase. */
  readonly background: Background | null;
  /** Marked on the Priority page: it goes before everything else (D-503). */
  readonly highlighted?: boolean;
  readonly decisions: number;
  /** What was done, newest first. */
  readonly lately: readonly Done[];
  readonly goals: readonly Goal[];
  /** Every document of the project: its reports and whatever else was written down (D-084). */
  readonly reports: readonly Report[];
  /** What its agents propose and nobody has answered yet. */
  readonly suggestions: readonly Suggestion[];
  /** Its task-manager chat's size, for owners (D-298); left out or null: no chat, or not for this reader. */
  readonly chat?: ProjectChat | null;
}

export interface ProjectsData {
  readonly now: string;
  readonly timeZone: string;
  /** The reader's highest role: owners and managers may create, rename, pause and start projects. */
  readonly role: Role;
  /** Whether the reader may make a project (D-732); left out: by the role. */
  readonly canCreate?: boolean;
  /** In today's order. */
  readonly projects: readonly ProjectInfo[];
  readonly places: Places;
  /** Who can't write reads the conversations all the same, without a field (D-196). */
  readonly viewersRead?: boolean;
}

export interface NewProject {
  readonly name: string;
  readonly about: string;
  readonly background: boolean;
  /** Where its chats run; left out: the usual place. */
  readonly place?: Place;
  /** A repeating one's steps and nights; left out for a normal one. */
  readonly steps?: readonly string[];
  readonly schedule?: Schedule | null;
}

/** How a press that the server answers ended: null done; else it wasn't, and the words say why ("": nothing to
 * say, e.g. called off). What was typed stays. */
export type Pressed = Promise<string | null>;

export interface ProjectsActions {
  send(projectId: string, text: string, files?: readonly File[]): void;
  followUp(projectId: string, threadId: string, text: string, files?: readonly File[], option?: boolean): void;
  dismissThread(projectId: string, threadId: string): void;
  retry(projectId: string, threadId: string): void;
  /** `version`: ProjectInfo.version as it was when the box opened. */
  rename(projectId: string, name: string, version?: string): void | Pressed;
  describe(projectId: string, about: string, version?: string): void | Pressed;
  setPaused(projectId: string, paused: boolean): void;
  setPlace(projectId: string, place: Place): void;
  runNow(projectId: string): void;
  setSchedule(projectId: string, schedule: Schedule | null): void;
  setSteps(projectId: string, steps: readonly string[]): void;
  decideSuggestion(projectId: string, suggestionId: string, take: boolean): void | Pressed;
  /** Returns the new project's id; or, where the server is asked, how that ended (the adapter goes there). */
  create(project: NewProject): string | Pressed;
}

export const mayManage = (data: ProjectsData, project: ProjectInfo): boolean =>
  project.canManage ?? ((data.role === "owner" || data.role === "manager") && project.canWrite);

export const mayCreate = (data: ProjectsData): boolean =>
  data.canCreate ?? (data.role === "owner" || data.role === "manager");

export const stateOf = (project: ProjectInfo): ProjectState => project.paused ? "paused" : project.activity;

/** A finishing phase counts as done (D-395). */
export function progress(phases: readonly Phase[]): { readonly done: number; readonly total: number } {
  return { done: phases.filter((phase) => phase.state === "done" || phase.state === "finishing").length,
    total: phases.length };
}

/** The phase that ends next, of those with an estimate. */
export function nextFinish(phases: readonly Phase[]): { readonly phase: Phase; readonly etaMs: number } | null {
  let found: { phase: Phase; etaMs: number } | null = null;
  for (const phase of phases) {
    if (phase.state === "done" || phase.etaMs === null) continue;
    if (found === null || phase.etaMs < found.etaMs) found = { phase, etaMs: phase.etaMs };
  }
  return found;
}
