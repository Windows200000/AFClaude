// Small parts the project list and a project's page share: the state mark, the paint strip of phases and the
// words for both.
import { h } from "preact";
import { formatWhen } from "../format.ts";
import type { Phase, PhaseState } from "./types.ts";
import { nextFinish, type ProjectState, type ProjectsData } from "./projectTypes.ts";

export const STATE_WORDS: Readonly<Record<ProjectState, string>> = {
  working: "Working",
  you: "Waiting for you",
  turn: "Waiting its turn",
  paused: "Paused",
  idle: "Nothing to do",
};

export const STATE_TIPS: Readonly<Record<ProjectState, string>> = {
  working: "It is being worked on right now.",
  you: "It asked you something and goes on once you answer.",
  turn: "It has work, and the projects before it go first.",
  paused: "Nothing new starts until you switch it on.",
  idle: "All that was asked is done. Write to it to give it work.",
};

/** A shape and a colour per state, never the colour alone. */
export function StateMark(props: { readonly state: ProjectState }) {
  return h("span", { className: `pj-state pj-state--${props.state}` }, [
    h("span", { className: "pj-mark", "aria-hidden": "true" }),
    STATE_WORDS[props.state],
  ]);
}

const STRIP_WORDS: Readonly<Record<PhaseState, string>> = {
  done: "done", doing: "being worked on", finishing: "nearly done", blocked: "stuck", pending: "not started",
};

/** One stroke per phase, in the colour of how far it is. */
export function PhaseStrip(props: { readonly phases: readonly Phase[] }) {
  return h("span", { className: "pj-strip", role: "img",
    "aria-label": props.phases.map((phase) => `${phase.name}: ${STRIP_WORDS[phase.state]}`).join(", ") },
  props.phases.map((phase) => h("span", { key: phase.id, className: `pj-stroke pj-stroke--${phase.state}` })));
}

/** "Sharing tomorrow", "Printing 25 Mar": which phase ends next and when; null without an estimate. */
export function nextText(phases: readonly Phase[], data: Pick<ProjectsData, "now" | "timeZone">): string | null {
  const next = nextFinish(phases);
  if (next === null) return null;
  const at = new Date(Date.parse(data.now) + next.etaMs).toISOString();
  return `${next.phase.name} ${formatWhen(at, data.now, data.timeZone).day}`;
}
