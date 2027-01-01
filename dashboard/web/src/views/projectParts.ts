// What the Projects list and a project's page share: how a project stands in a few words, and its plan as a
// block's step marks.
import { join, kw, say, type Text } from "../glossary.ts";
import { formatEta, formatWhen } from "../format.ts";
import type { Step, StepState } from "./shapes.ts";
import type { Phase, PhaseState } from "./types.ts";
import { nextFinish, progress, stateOf, type ProjectInfo, type ProjectState, type ProjectsData } from "./projectTypes.ts";

export const STATE_TIPS: Readonly<Record<ProjectState, string>> = {
  working: "It is being worked on right now.",
  you: "It asked you something and goes on once you answer.",
  turn: "It has work, and the projects before it go first.",
  paused: "Nothing new starts until you switch it on.",
  idle: "All that was asked is done. Write to it to give it work.",
};

const STEP_STATES: Readonly<Record<PhaseState, StepState>> = {
  done: "done", finishing: "finishing", doing: "doing", blocked: "blocked", pending: "open",
};

/** A step's x of y: its subtasks done, finishing counted (D-395, D-453). */
export const partsOf = (phase: Phase): { readonly done: number; readonly total: number } => ({
  done: phase.subtasks.filter((subtask) => subtask.state === "done" || subtask.state === "finishing").length,
  total: phase.subtasks.length,
});

export function steps(phases: readonly Phase[], named: boolean): readonly Step[] {
  return phases.map((phase) => ({ state: STEP_STATES[phase.state], parts: partsOf(phase),
    ...(named ? { name: phase.name } : {}) }));
}

/** "Sharing tomorrow", "Printing 25 Mar": which step ends next and when; null without an estimate. */
export function nextText(phases: readonly Phase[], data: Pick<ProjectsData, "now" | "timeZone">): string | null {
  const next = nextFinish(phases);
  if (next === null) return null;
  const at = new Date(Date.parse(data.now) + next.etaMs).toISOString();
  return `${next.phase.name} ${formatWhen(at, data.now, data.timeZone).day}`;
}

/** "Working on Reminders, ~1d": the step in hand and about how long it still takes. */
export function workingLine(project: ProjectInfo): string {
  const phase = project.phases.find((item) => item.state === "doing");
  if (phase === undefined) return "Being worked on";
  return `Working on ${phase.name}${phase.etaMs === null ? "" : `, ${formatEta(phase.etaMs)}`}`;
}

/** How many conversations wait for the reader's answer. */
export const forYou = (project: ProjectInfo): number =>
  project.forYou ?? (project.canWrite ? project.threads.filter((thread) => thread.needsYou).length : 0);

/** What a block's explanation says after its name: how it stands. */
export function standing(project: ProjectInfo): Text {
  const { done, total } = progress(project.phases);
  const plan = project.highlighted || project.background !== null || total === 0 ? null : say` ${done} of ${total} ${kw("phase", "phases")} done.`;
  const first = project.highlighted ? say` ${kw("highlight", "Highlighted")}: you get it first.` : null;
  const inHand = project.background !== null ? "" : project.phases.filter((phase) => phase.state === "doing"
    && phase.subtasks.length > 0).map((phase) => ` ${phase.name}: ${partsOf(phase).done} of ${phase.subtasks.length} done.`)
    .join("");
  return join([STATE_TIPS[stateOf(project)], plan, inHand, first], "");
}
