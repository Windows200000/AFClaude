// The Sessions page's data (F6): every Claude chat AFClaude started or continued, who may see which (D-299),
// their order and the filter by project.
import type { Role } from "./types.ts";

export type SessionKind = "manager" | "stall" | "review";
export type SessionState = "working" | "saving" | "waiting" | "done";

export interface SessionProject {
  readonly id: string;
  readonly name: string;
  readonly color: string;
}

/** The hand-off a chat saved for the one that goes on (D-328). */
export interface Handoff {
  readonly at: string;
  readonly summary: string;
  readonly done: readonly string[];
  readonly doing: readonly string[];
  readonly next: readonly string[];
}

export interface Session {
  readonly id: string;
  /** In plain words. */
  readonly name: string;
  /** The name it carries in Claude (D-147). */
  readonly claudeName: string;
  readonly kind: SessionKind;
  /** null: it belongs to no project. */
  readonly project: SessionProject | null;
  readonly state: SessionState;
  readonly startedAt: string;
  readonly lastAt: string;
  /** Its address in Claude, when one is known (D-042, D-269). */
  readonly url: string | null;
  readonly handoff: Handoff | null;
}

export const STATE_WORDS: Readonly<Record<SessionState, string>> =
  { working: "Working", saving: "Saving its notes", waiting: "Waiting", done: "Done and archived" };

export const KIND_WORDS: Readonly<Record<SessionKind, string>> =
  { manager: "Runs a project", stall: "A chat that had stopped", review: "A usage review" };

/** An owner sees all; everyone else only the chats of their projects, so never one without a project. */
export function visible(sessions: readonly Session[], role: Role, projects: readonly string[]): Session[] {
  return sessions.filter((session) => role === "owner"
    || (session.project !== null && projects.includes(session.project.id)));
}

/** The projects that have a chat here, each once: a filter is only offered among two or more. */
export function projectsOf(sessions: readonly Session[]): SessionProject[] {
  const found = new Map<string, SessionProject>();
  for (const session of sessions) {
    if (session.project !== null) found.set(session.project.id, session.project);
  }
  return [...found.values()];
}

const ORDER: readonly SessionState[] = ["working", "saving", "waiting", "done"];

/** Those still there, working first, and the finished ones; within a state the latest activity first. */
export function split(sessions: readonly Session[], project: string | null):
  { readonly open: Session[]; readonly done: Session[] } {
  const shown = sessions.filter((session) => project === null || session.project?.id === project)
    .sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || Date.parse(b.lastAt) - Date.parse(a.lastAt));
  return { open: shown.filter((session) => session.state !== "done"),
    done: shown.filter((session) => session.state === "done") };
}
