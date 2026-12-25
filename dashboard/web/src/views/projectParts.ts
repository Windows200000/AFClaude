// What the Projects list and a project's page share: how a project stands in a few words, and its plan as a
// block's step marks.
import { formatEta } from "../format.ts";
import type { Step } from "./shapes.ts";
import type { Phase } from "./types.ts";
import { progress, stateOf, type ProjectInfo, type ProjectState } from "./projectTypes.ts";

export const STATE_TIPS: Readonly<Record<ProjectState, string>> = {
  working: "It is being worked on right now.",
  you: "It asked you something and goes on once you answer.",
  turn: "It has work, and the projects before it go first.",
  paused: "Nothing new starts until you switch it on.",
  idle: "All that was asked is done. Write to it to give it work.",
};

/** A finishing phase counts as done (D-395); one begun and not done is half. */
export function steps(phases: readonly Phase[], named: boolean): readonly Step[] {
  return phases.map((phase) => ({
    state: phase.state === "done" || phase.state === "finishing" ? "done" : phase.state === "pending" ? "open" : "half",
    ...(named ? { name: phase.name } : {}),
  }));
}

/** "Working on Reminders, ~1d": the step in hand and about how long it still takes. */
export function workingLine(project: ProjectInfo): string {
  const phase = project.phases.find((item) => item.state === "doing");
  if (phase === undefined) return "Being worked on";
  return `Working on ${phase.name}${phase.etaMs === null ? "" : `, ${formatEta(phase.etaMs)}`}`;
}

/** How many conversations wait for the reader's answer. */
export const forYou = (project: ProjectInfo): number =>
  project.canWrite ? project.threads.filter((thread) => thread.needsYou).length : 0;

/** What a block's explanation says after its name: how it stands. */
export function standing(project: ProjectInfo): string {
  const { done, total } = progress(project.phases);
  const plan = project.background !== null || total === 0 ? "" : ` ${done} of ${total} steps of its plan done.`;
  const first = project.highlighted ? " Highlighted: it goes before everything else." : "";
  return `${STATE_TIPS[stateOf(project)]}${plan}${first}`;
}
