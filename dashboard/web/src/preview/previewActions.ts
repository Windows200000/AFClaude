// What the preview does when something is pressed: it changes its own made-up data in memory, so
// the page reacts the way the real one will. Nothing is sent anywhere; a reload starts over.
import { fileOf } from "../components/files.ts";
import type { SentFile } from "../views/types.ts";
import { saying, type HomeData, type Message, type PastItem, type Project, type Thread } from "../views/types.ts";

export type PreviewAction =
  | { readonly kind: "answer"; readonly id: string; readonly text: string;
      readonly files?: readonly SentFile[] }
  | { readonly kind: "decide"; readonly id: string; readonly accept: boolean }
  | { readonly kind: "dismissNotice"; readonly id: string }
  /** A postbox entry swiped away. */
  | { readonly kind: "dismissPost"; readonly id: string }
  | { readonly kind: "replyNotice"; readonly id: string; readonly text: string;
      readonly files?: readonly SentFile[] }
  | { readonly kind: "send"; readonly project: string; readonly text: string;
      readonly files?: readonly SentFile[] }
  | { readonly kind: "followUp"; readonly project: string; readonly thread: string; readonly text: string;
      readonly files?: readonly SentFile[] }
  | { readonly kind: "dismissThread"; readonly project: string; readonly thread: string }
  | { readonly kind: "retry"; readonly project: string; readonly thread: string }
  | { readonly kind: "togglePause" }
  /** A step of the shown plan gets done (the preview bar's own button). */
  | { readonly kind: "finishPhase" }
  | { readonly kind: "color"; readonly project: string; readonly color: string }
  /** The message sorting has decided (the preview does this by itself a moment after a send). */
  | { readonly kind: "sorted" };

/** Nothing is uploaded in the preview: a message keeps the files of this device, which show from there. */
export function sentFiles(files: readonly File[] = []): readonly SentFile[] {
  return files.map(fileOf);
}

function mine(data: HomeData, text: string, files: readonly SentFile[] = []): Message {
  return { from: "you", text, at: data.now, ...(files.length === 0 ? {} : { files }) };
}

/** A message just sent that waits to be sorted (D-246). */
export function isSorting(data: HomeData): boolean {
  return data.projects.some((project) => project.threads.some(isUnsorted));
}

const isUnsorted = (thread: Thread): boolean => thread.messages.some((message) => message.sorting === true);

/** A stand-in for the server's message sorting (D-444): a question waits for its reply, anything else is kept
 * for the next run. */
function sorted(message: Message): Message {
  if (message.sorting !== true) return message;
  const { sorting: _, ...rest } = message;
  return message.text.endsWith("?") ? rest : { ...rest, noted: true };
}

function toPast(data: HomeData, item: Omit<PastItem, "at" | "project">, project: string): readonly PastItem[] {
  return [{ ...item, project, at: data.now }, ...data.past];
}

function inProject(data: HomeData, id: string, change: (project: Project) => Project): HomeData {
  return { ...data, projects: data.projects.map((project) => (project.id === id ? change(project) : project)) };
}

function inThread(data: HomeData, projectId: string, threadId: string, change: (thread: Thread) => Thread): HomeData {
  return inProject(data, projectId, (project) => ({
    ...project,
    threads: project.threads.map((thread) => (thread.id === threadId ? change(thread) : thread)),
  }));
}

export function applyAction(data: HomeData, action: PreviewAction): HomeData {
  switch (action.kind) {
    case "answer": {
      const question = data.questions.find((item) => item.id === action.id);
      if (question === undefined) return data;
      return {
        ...data,
        questions: data.questions.filter((item) => item !== question),
        past: toPast(data, { id: question.id, text: question.text, outcome: `Answered: ${saying(mine(data, action.text, action.files))}` },
          question.project),
      };
    }
    case "decide": {
      const proposal = data.proposals.find((item) => item.id === action.id);
      if (proposal === undefined) return data;
      return {
        ...data,
        proposals: data.proposals.filter((item) => item !== proposal),
        past: toPast(data, { id: proposal.id, text: proposal.text,
          outcome: action.accept ? "Confirmed" : "Kept as it was" }, proposal.project),
      };
    }
    case "dismissNotice": {
      const notice = data.notices.find((item) => item.id === action.id);
      if (notice === undefined) return data;
      return {
        ...data,
        // for this reader alone, and only until somebody replies anew (D-635, D-636)
        notices: data.notices.map((item) => item !== notice ? item : { ...notice, dismissedAt: data.now }),
        // one that had come back is in Past once
        past: toPast({ ...data, past: data.past.filter((item) => item.id !== notice.id) },
          { id: notice.id, text: notice.title, outcome: "Put away",
            more: { text: notice.text, replies: notice.replies } }, notice.project ?? ""),
      };
    }
    case "dismissPost":
      return { ...data, post: (data.post ?? []).filter((entry) => entry.id !== action.id) };
    case "replyNotice":
      return {
        ...data,
        notices: data.notices.map((notice) => notice.id !== action.id ? notice
          : { ...notice, replies: [...notice.replies, mine(data, action.text, action.files)] }),
      };
    case "color":
      return inProject(data, action.project, (project) => ({ ...project, color: action.color }));
    case "send":
      return inProject(data, action.project, (project) => ({
        ...project,
        threads: [...project.threads, {
          id: `new-${project.threads.length}-${data.past.length}`,
          needsYou: false,
          quiet: false,
          messages: [{ ...mine(data, action.text, action.files), sorting: true }],
        }],
      }));
    case "followUp":
      return inThread(data, action.project, action.thread, (thread) => ({
        ...thread,
        needsYou: false,
        quiet: false,
        // a follow-up to a message not answered yet is sorted like a new one
        messages: [...thread.messages, thread.messages.some((message) => message.from === "assistant")
          ? mine(data, action.text, action.files) : { ...mine(data, action.text, action.files), sorting: true }],
      }));
    case "sorted":
      return {
        ...data,
        // the rest stays the very same, so only what was sorted is drawn anew
        projects: data.projects.map((project) => !project.threads.some(isUnsorted) ? project : {
          ...project,
          threads: project.threads.map((thread) =>
            isUnsorted(thread) ? { ...thread, messages: thread.messages.map(sorted) } : thread),
        }),
      };
    case "dismissThread": {
      const thread = data.projects.find((project) => project.id === action.project)?.threads
        .find((item) => item.id === action.thread);
      if (thread === undefined) return data;
      const past = toPast(data, { id: thread.id, text: saying(thread.messages[0]), outcome: "Put away" },
        action.project);
      return {
        ...inProject(data, action.project, (project) => ({
          ...project,
          threads: project.threads.filter((item) => item.id !== action.thread),
        })),
        past,
      };
    }
    case "retry":
      return inThread(data, action.project, action.thread, (thread) => ({
        ...thread,
        messages: thread.messages.map((message) => message.failed === true
          ? mine(data, message.text, message.files)
          : message),
      }));
    case "finishPhase": {
      const next = data.phases?.steps.find((phase) => phase.state !== "done");
      if (data.phases === null || next === undefined) return data;
      return {
        ...data,
        phases: {
          ...data.phases,
          steps: data.phases.steps.map((phase) => phase !== next ? phase : {
            ...phase,
            state: "done",
            etaMs: null,
            subtasks: phase.subtasks.map((subtask) => ({ ...subtask, state: "done" })),
          }),
        },
      };
    }
    case "togglePause": {
      if (data.paused === null) {
        return {
          ...data,
          paused: { since: data.now, reason: "Paused by you", byError: false },
          holding: { kind: "paused" },
        };
      }
      return {
        ...data,
        paused: null,
        runner: "idle",
        holding: { kind: "until", at: "2027-03-17T23:00:00+01:00" },
      };
    }
  }
}
