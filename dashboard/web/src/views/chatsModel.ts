// The Chats page's data: the owner's own Claude chats that stopped at a limit (D-041, D-299) and the chats
// AFClaude is in (D-042), who may see which, and their order. Which decision holds for a stop mirrors
// store.effective_decision: the chat's own, else its rule, else the most specific folder rule. 6c swaps the
// preview's data for the API's.
import type { Role } from "./types.ts";

export type Verdict = "continue" | "ignore";

export interface Rule {
  readonly id: number;
  /** "project": a folder and all below it; "session": one chat (store.RULE_SCOPES). */
  readonly scope: "session" | "project";
  readonly match: string;
  readonly decision: Verdict;
}

export interface Stopped {
  readonly id: string;
  /** Its title, or its first words. */
  readonly title: string;
  readonly folder: string;
  readonly stoppedAt: string;
  readonly resetAt: string;
  /** Open in Remote Control: AFClaude never takes such a chat over. */
  readonly remote: boolean;
  /** The one-off answer for this stop. */
  readonly decision: Verdict | null;
  /** Run now was asked for: it does not wait for the reset. */
  readonly now?: boolean;
}

export interface Effective {
  readonly verdict: Verdict | null;
  readonly rule: Rule | null;
}

const within = (folder: string, root: string): boolean => folder === root || folder.startsWith(`${root}/`);

export function effective(chat: Stopped, rules: readonly Rule[]): Effective {
  if (chat.decision !== null) return { verdict: chat.decision, rule: null };
  const own = rules.find((rule) => rule.scope === "session" && rule.match === chat.id);
  const folder = rules.filter((rule) => rule.scope === "project" && within(chat.folder, rule.match))
    .sort((a, b) => b.match.length - a.match.length)[0];
  const rule = own ?? folder ?? null;
  return { verdict: rule?.decision ?? null, rule };
}

/** Waits for the owner: no answer of its own, no rule, and AFClaude may take it over. */
export const waits = (chat: Stopped, rules: readonly Rule[]): boolean =>
  !chat.remote && effective(chat, rules).verdict === null;

/** The stops in the page's order: those in `first` (open when last looked) on top, each group newest first. */
export function ordered(chats: readonly Stopped[], first: ReadonlySet<string>): Stopped[] {
  return [...chats].sort((a, b) => Number(first.has(b.id)) - Number(first.has(a.id))
    || Date.parse(b.stoppedAt) - Date.parse(a.stoppedAt));
}

export interface SessionProject {
  /** Highlighted on Priority (D-503): it looks leaky wherever it is shown. */
  readonly highlighted?: boolean;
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

export type SessionKind = "manager" | "stall" | "review";
export type SessionState = "working" | "saving" | "waiting" | "done" | "unknown";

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

/** An owner sees all; everyone else only the chats of their projects, so never one without a project. */
export function visible(sessions: readonly Session[], role: Role, projects: readonly string[]): Session[] {
  return sessions.filter((session) => role === "owner"
    || (session.project !== null && projects.includes(session.project.id)));
}

const ORDER: readonly SessionState[] = ["working", "saving", "waiting", "unknown", "done"];

/** Those still there, working first, and the finished ones; within a state the latest activity first. */
export function split(sessions: readonly Session[]):
  { readonly open: Session[]; readonly done: Session[] } {
  const shown = [...sessions]
    .sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || Date.parse(b.lastAt) - Date.parse(a.lastAt));
  return { open: shown.filter((session) => session.state !== "done"),
    done: shown.filter((session) => session.state === "done") };
}
