// What Home shows, as plain data (docs/phase6a_plan.md §3.1): the views are functions of these
// props and nothing else. The preview fills them with made-up data (src/preview/samples.ts);
// 6c swaps them for the generated API types and keeps the views. Instants are ISO strings.

import { plain } from "../richText.ts";

/** What the reader may do, highest first in rights: owner, manager, editor, viewer (design §2). On Home
 * it is their highest on any project; what they may do in one project is `Project.canWrite`. */
export type Role = "viewer" | "editor" | "manager" | "owner";

/** A right that a role carries beyond its projects. `sharedColors`: the colours everyone sees (D-473). */
export type Permission = "sharedColors";

export const ROLE_PERMISSIONS: Readonly<Record<Role, readonly Permission[]>> = {
  owner: ["sharedColors"], manager: [], editor: [], viewer: [],
};

export const mayDo = (role: Role, what: Permission): boolean => ROLE_PERMISSIONS[role].includes(what);

export interface Option {
  readonly key: string;
  readonly text: string;
}

/** A picture that came with a question, a notice or a reply (D-428). */
export interface Picture {
  /** A letter ("A") or a short caption; a question's option with the same letter goes with it. */
  readonly label: string;
  /** Null: removed, 30 days after its item was closed (D-435). */
  readonly src: string | null;
  /** With `src` null: who removed it, when and why, where that is known (D-733). */
  readonly removed?: string;
  /** What it shows, in words. */
  readonly alt: string;
  /** Its own size in pixels, so its room is held before it loads. */
  readonly width: number;
  readonly height: number;
}

/** A file of a message, the reader's own or the task-manager's (D-579). */
export interface SentFile {
  readonly name: string;
  readonly type: string;
  /** Bytes. */
  readonly size: number;
  /** Where it is read from; null: removed after its item was closed (D-435). */
  readonly src: string | null;
  /** A text file's content (or its beginning), if it came with the data. */
  readonly text?: string;
  /** A file of this device, not uploaded. */
  readonly body?: Blob;
}

export interface Question {
  readonly id: string;
  readonly project: string;
  readonly text: string;
  readonly options: readonly Option[];
  readonly pictures?: readonly Picture[];
  readonly files?: readonly SentFile[];
  /** A task waits on the answer. */
  readonly blocking: boolean;
  readonly at: string;
}

export interface Proposal {
  readonly id: string;
  readonly project: string;
  readonly text: string;
  readonly at: string;
}

export interface Notice {
  readonly id: string;
  /** Null: about no single project. */
  readonly project: string | null;
  readonly title: string;
  readonly text: string;
  readonly at: string;
  readonly pictures?: readonly Picture[];
  readonly files?: readonly SentFile[];
  /** The replies under it that the reader may see: their own, other users' and AFClaude's (D-409, D-636). */
  readonly replies: readonly Message[];
  /** When this reader put it away, for them alone (D-635); left out: they never did. */
  readonly dismissedAt?: string;
  /** The conversation under it, where the server keeps one: what "Try again" sends. */
  readonly thread?: string;
}

/** Whether the notice shows for this reader: not put away by them, or replied to since by AFClaude or somebody
 * else, which brings it back (D-636). Their own reply never does. */
export function noticeShows(notice: Notice): boolean {
  const since = notice.dismissedAt;
  return since === undefined
    || notice.replies.some((reply) => reply.from !== "you" && Date.parse(reply.at) > Date.parse(since));
}

/** One thing another user did, in the postbox until this reader swipes it away (D-634). Which of them the
 * reader gets is decided on the server. */
export interface PostEntry {
  /** One per change: a later change of the same decision is a new entry. */
  readonly id: string;
  /** The other user's name. */
  readonly who: string;
  readonly what: "decided" | "changed" | "undone" | "answered";
  /** Null: about no single project. */
  readonly project: string | null;
  readonly at: string;
  /** The decision's title, or the question. */
  readonly title: string;
  /** "changed": the decision's words before and now. */
  readonly change?: { readonly before: string; readonly after: string };
  /** "answered": what they answered. */
  readonly answer?: string;
}

export interface Message {
  /** "other": another user's reply (D-636), named in `by`. */
  readonly from: "you" | "assistant" | "other";
  readonly by?: string;
  readonly text: string;
  readonly at: string;
  /** The files that went with it. */
  readonly files?: readonly SentFile[];
  readonly pictures?: readonly Picture[];
  /** Answers AFClaude offers with its reply (D-440): each says with a verb what it approves. */
  readonly suggestions?: readonly string[];
  /** The rest only for the reader's own messages that have no reply yet. */
  readonly failed?: boolean;
  /** Kept back until then (the task-manager can't take it sooner). */
  readonly heldUntil?: string;
  /** Read and kept for later; no reply needed now. */
  readonly noted?: boolean;
  /** Just sent: whether it is answered now or kept for later is not decided yet (D-246). */
  readonly sorting?: boolean;
}

export interface Thread {
  readonly id: string;
  readonly messages: readonly Message[];
  /** The assistant's last reply asks for an answer (D-324): it moves to "Needs your input". */
  readonly needsYou: boolean;
  /** No message for a while: the card is folded. */
  readonly quiet: boolean;
}

export interface Project {
  /** Highlighted on Priority (D-503): it looks leaky wherever it is shown. */
  readonly highlighted?: boolean;
  readonly id: string;
  readonly name: string;
  /** "#rrggbb": how the project is recognised everywhere (D-457). */
  readonly color: string;
  readonly current: boolean;
  readonly threads: readonly Thread[];
  /** The reader may send messages here. */
  readonly canWrite: boolean;
  /** The reader manages this project, as the server says; left out (the preview): it goes by `role`. */
  readonly canManage?: boolean;
}

export interface Meter {
  readonly percent: number;
  /** Null while no window is open: it starts with the next use. */
  readonly resetsAt: string | null;
}

export type Holding =
  | { readonly kind: "now" }
  | { readonly kind: "until"; readonly at: string }
  | { readonly kind: "paused" }
  /** The next start could not be worked out. */
  | { readonly kind: "unknown" };

export type PhaseState = "done" | "doing" | "finishing" | "blocked" | "pending";

/** One part of a phase, shown when its tile is opened (D-453). */
export interface Subtask {
  readonly id: string;
  readonly title: string;
  readonly state: PhaseState;
}

export interface Phase {
  readonly id: string;
  readonly name: string;
  readonly state: PhaseState;
  /** Estimated time until it is done, cumulative; null when unknown. */
  readonly etaMs: number | null;
  /** Empty: the tile does not open. */
  readonly subtasks: readonly Subtask[];
}

export interface LineupItem {
  /** The project's id, as in every `project` here. */
  readonly project: string;
  readonly stage: string;
  readonly etaMs: number | null;
}

export interface PastItem {
  readonly id: string;
  readonly project: string;
  readonly text: string;
  readonly outcome: string;
  readonly at: string;
  /** A notice put away: what it said and what was replied under it, read by opening the row (D-365). */
  readonly more?: { readonly text: string; readonly replies: readonly Message[] };
}

/** What the last run did (16_pages.md, "Home"). */
export interface LastRun {
  readonly from: string;
  readonly to: string;
  readonly projects: readonly {
    readonly project: string;
    readonly done: readonly string[];
    /** What did not get done and why; null: nothing was in the way. */
    readonly stuck: string | null;
  }[];
}

/** The task-manager's chat: its size, the size it is reset at, the size a reset pays off from. */
export interface ContextStatus {
  readonly tokens: number;
  /** Worked out, not read from the chat's own count. */
  readonly estimated: boolean;
  readonly threshold: number;
  /** Amber from here, red at `threshold` (D-618); null: only red. */
  readonly amber: number | null;
  readonly breakEven: number;
}

/** One project's task-manager chat, as its own sessions measured it (D-603, D-608). Null: not measured. */
export interface ProjectChat {
  readonly state: "ok" | "unread" | "error";
  readonly context: number | null;
  /** Its own clearing point, red from there; amber from `amber` (D-618). */
  readonly threshold: number | null;
  readonly amber: number | null;
  /** Percent of a session a start after a clear costs; null: no clear yet. */
  readonly freshSession: number | null;
  /** Amber and red from here, against the project's usual cost; null: too few clears to know it. */
  readonly freshAmber: number | null;
  readonly freshRed: number | null;
  readonly freshClears: number;
}

/** The prompt cache of that chat (D-237): until when it holds, what reading the chat again
 * costs, and what its first message after a clear costs (D-700; estimated until it was cleared
 * once), in percent of a session and of the week. */
export interface CacheStatus {
  readonly expiresAt: string;
  readonly rereadSession: number;
  readonly rereadWeek: number;
  readonly freshSession: number;
  readonly freshWeek: number;
  readonly freshEstimated: boolean;
  /** From which cost after a clear it is amber and red, against the usual one; left out: too few clears. */
  readonly freshAmber?: number;
  readonly freshRed?: number;
  /** From which re-read cost it is amber and red, from the chat's clearing point (D-618, D-684). */
  readonly rereadAmber?: number;
  readonly rereadRed?: number;
}

export interface HostIssue {
  readonly level: "warn" | "fail";
  readonly name: string;
  readonly detail: string;
  readonly fix: string | null;
}

export interface HostStatus {
  readonly ranAt: string;
  readonly total: number;
  readonly issues: readonly HostIssue[];
}

/** What only the owner sees besides the usage lines and "Holding until" (D-298). A part is null
 * when there is nothing to show: its tile says so, it is not left away. */
export interface OwnerStatus {
  /** How runs fill the session: typical time to full, the last run, a planned top-up. */
  readonly fill: {
    readonly toFullMs: number | null;
    readonly lastRun: { readonly at: string; readonly from: number; readonly to: number } | null;
    readonly topUpAt: string | null;
  } | null;
  /** Expected weekly usage at the reset and the line AFClaude holds back above, percent. */
  readonly forecast: { readonly weekEnd: number; readonly threshold: number } | null;
  /** The next start if the owner keeps using Claude as usual (D-200's second line). */
  readonly expectedStart: string | null;
  readonly context: ContextStatus | null;
  readonly cache: CacheStatus | null;
  readonly host: HostStatus | null;
  /** This week's usage in weekly percent points; null until there are enough readings. */
  readonly split: { readonly afclaudePoints: number; readonly ownPoints: number } | null;
  readonly review: { readonly at: string; readonly label: string } | null;
  /** Parts that could not be read just now: their tile says so (D-235). */
  readonly unread?: readonly ("split" | "review")[];
  /** There is no task-manager chat, so there is nothing to measure. */
  readonly noChat?: boolean;
}

export interface Problem {
  readonly kind: "login" | "backup";
  readonly since: string;
  /** For a login: the server's own words with the commands to copy (owner_text.login_text); without them the
   * card says where to sign in. */
  readonly text?: string;
}

export interface HomeData {
  readonly load: "ok" | "loading" | "unreachable";
  readonly now: string;
  readonly timeZone: string;
  readonly role: Role;
  /** `byError`: AFClaude stopped itself, so the reason is news; else a person pressed pause. */
  readonly paused: { readonly since: string; readonly reason: string; readonly byError: boolean } | null;
  readonly runner: "working" | "idle" | "problem";
  readonly problems: readonly Problem[];
  readonly questions: readonly Question[];
  readonly proposals: readonly Proposal[];
  /** Every notice the reader may see; one they put away is left out by `noticeShows`. */
  readonly notices: readonly Notice[];
  /** The postbox's entries for this reader, newest first; left out: none are known yet. */
  readonly post?: readonly PostEntry[];
  readonly usage: { readonly session: Meter | null; readonly week: Meter | null; readonly readAt: string | null };
  readonly holding: Holding;
  /** Null for anyone but the owner: the server does not send it then (D-298). */
  readonly owner: OwnerStatus | null;
  readonly phases: { readonly project: string; readonly steps: readonly Phase[] } | null;
  readonly lineup: readonly LineupItem[];
  /** Null: nothing has run yet. */
  readonly lastRun: LastRun | null;
  readonly projects: readonly Project[];
  readonly past: readonly PastItem[];
}

/** What the reader can do on Home; the preview changes its made-up data, 6c calls the API. */
export interface HomeActions {
  /** `option`: the index of the option the reader clicked and sent as it was; left out: typed words. */
  answer(questionId: string, text: string, files?: readonly File[], option?: number): void;
  decide(proposalId: string, accept: boolean): void;
  dismissNotice(noticeId: string): void;
  /** `option`: a press on a suggested answer, not typed words. */
  replyNotice(noticeId: string, text: string, files?: readonly File[], option?: boolean): void;
  /** A message to a project (D-444): the server's sorting decides when it is taken up. */
  send(projectId: string, text: string, files?: readonly File[]): void;
  followUp(projectId: string, threadId: string, text: string, files?: readonly File[], option?: boolean): void;
  dismissThread(projectId: string, threadId: string): void;
  retry(projectId: string, threadId: string): void;
  reload(): void;
}

/** The project of an id; null for what belongs to none. */
export function projectOf(data: HomeData, id: string | null): Project | null {
  return data.projects.find((project) => project.id === id) ?? null;
}

/** The reader may answer and decide in this project; what belongs to no project is the owner's. */
export function mayAnswer(data: HomeData, projectId: string): boolean {
  return data.role === "owner" || data.projects.some((project) => project.id === projectId && project.canWrite);
}

/** Who confirms a change to a decision (permissions.py decision.confirm): the owner, and for a project's own its
 * editors and managers (D-735). `project` null: for all projects. */
export const mayConfirm = (data: { readonly role: Role;
  readonly projects: readonly { readonly id: string; readonly canWrite: boolean }[] }, project: string | null): boolean =>
  data.role === "owner" || (data.role !== "viewer" && data.projects.some((item) => item.id === project && item.canWrite));

/** What a message says in one line: its text, or for one that is only files their names. */
export function saying(message: Message | undefined): string {
  if (message === undefined) return "";
  if (message.text !== "") return plain(message.text);
  return [...(message.files ?? []).map((file) => file.name), ...(message.pictures ?? []).map((picture) => picture.label)].join(", ");
}

const lastAt = (times: readonly string[]): number => Math.max(...times.map((at) => Date.parse(at)));

/** The most recently active first; of two at the same instant the one added later. */
export function newestFirst<T>(items: readonly T[], times: (item: T) => readonly string[]): readonly T[] {
  return [...items].reverse().sort((a, b) => lastAt(times(b)) - lastAt(times(a)));
}

export const threadTimes = (thread: Thread): readonly string[] => thread.messages.map((message) => message.at);

/** Threads waiting for the reader (the "Replies waiting for you" box). */
export function repliesForYou(data: HomeData): readonly { readonly project: Project; readonly thread: Thread }[] {
  return newestFirst(data.projects.flatMap((project) =>
    project.canWrite ? project.threads.filter((thread) => thread.needsYou).map((thread) => ({ project, thread })) : []),
  (reply) => threadTimes(reply.thread));
}
