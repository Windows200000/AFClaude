// The presses of Home and a project's page that write (docs/phase7_plan.md §3.4): answer, write, reply, press a
// suggested answer, try again, put a conversation away. Each goes the one way of write.ts. A card that a press
// takes away leaves at once and comes back when it didn't get through; typed text goes back into its field.
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { ErrorCode, MessageOut, NoticeOut, QuestionOut, ThreadOut } from "../api/types.gen.ts";
import { Drafts } from "../components/drafts.ts";
import type { HomeActions } from "../views/types.ts";
import type { ScreenContext } from "./screen.ts";
import { write } from "./write.ts";

export const UNBUILT = "This isn't built yet. Nothing was changed.";
export const NOT_SENT = "That didn't get through. Try again.";
export const NOT_CHANGED = "That didn't get through. Nothing was changed.";
export const GONE = "This is no longer there. Nothing was sent.";

export const unbuilt = (typed?: string): string => typed === undefined ? UNBUILT : `${UNBUILT} What you wrote: “${typed}”`;

/** The newest thing a card shows: what is newer than this brings a put-away one back (D-636). */
export function newestOf(at: string, messages: readonly MessageOut[]): string {
  return messages.reduce((latest, item) => Date.parse(item.at) > Date.parse(latest) ? item.at : latest, at);
}

export const threadSeen = (thread: ThreadOut): string => newestOf(thread.messages[0]?.at ?? "", thread.messages);

/** A message of the reader's own is being sorted or waits for its reply (D-246, D-378): one kept for the next
 * run, one held back and a failed one are not on their way. */
export function onItsWay(messages: readonly MessageOut[]): boolean {
  const replied = messages.map((item) => item.mine).lastIndexOf(false);
  return messages.some((item, index) => item.mine && item.by === null && !item.failed && item.held_until === null
    && (item.sorting || (index > replied && !item.noted)));
}

const kept = new WeakMap<Client, Map<number, Drafts>>();

/** The typed texts of this person on this site: they outlast a page and a read that failed. */
export function draftsOf(ctx: ScreenContext): Drafts {
  const users = kept.get(ctx.client) ?? new Map<number, Drafts>();
  kept.set(ctx.client, users);
  const found = users.get(ctx.user.id) ?? new Drafts();
  users.set(ctx.user.id, found);
  return found;
}

/** The cards a press took away, by "q", "n" or "t" and the number, with the newest they showed. */
export interface Away {
  readonly hidden: (key: string, newest?: string) => boolean;
  readonly hide: (key: string, newest: string) => void;
  readonly show: (key: string) => void;
}

export function useAway(): Away {
  const [away, setAway] = useState<ReadonlyMap<string, string>>(new Map());
  return {
    hidden: (key, newest) => {
      const seen = away.get(key);
      return seen !== undefined && (newest === undefined || !(Date.parse(newest) > Date.parse(seen)));
    },
    hide: (key, newest) => setAway((old) => new Map([...old, [key, newest]])),
    show: (key) => setAway((old) => new Map([...old].filter(([other]) => other !== key))),
  };
}

export interface Talk {
  readonly ctx: ScreenContext;
  readonly say: (words: string | null) => void;
  readonly reload: () => void;
  readonly away: Away;
  /** What the page shows, as last read. */
  readonly threads: readonly ThreadOut[];
  readonly questions?: readonly QuestionOut[];
  readonly notices?: readonly NoticeOut[];
}

export type TalkActions = Pick<HomeActions,
  "answer" | "decide" | "replyNotice" | "send" | "followUp" | "dismissThread" | "retry">;

interface Sent {
  readonly send: () => Promise<ApiResult<unknown>>;
  readonly typed?: string;
  /** The field the text goes back into. */
  readonly field?: string;
  /** The card that leaves with the press. */
  readonly card?: readonly [string, string];
  readonly otherwise?: string;
}

export function talkActions(talk: Talk): TalkActions {
  const { ctx, away } = talk;
  const api = ctx.client.api;

  const press = (sent: Sent): void => {
    talk.say(null);
    if (sent.card !== undefined) away.hide(...sent.card);
    void write({
      send: sent.send, otherwise: sent.otherwise ?? NOT_SENT, gone: GONE, onSignedOut: ctx.onSignedOut,
      confirm: ctx.confirm,
      ...(sent.typed === undefined ? {} : { typed: { user: ctx.user.id, text: sent.typed } }),
      done: talk.reload,
      failed: (line, code?: ErrorCode) => {
        if (sent.card !== undefined) away.show(sent.card[0]);
        if (sent.field !== undefined && sent.typed !== undefined) draftsOf(ctx).restore(sent.field, sent.typed);
        talk.say(line);
        // it left or changed in the meantime: what is there now
        if (code === "conflict" || code === "not_found") talk.reload();
      },
    });
  };
  // files with a message aren't built: the words stay in the box
  const withFiles = (files: readonly File[] | undefined, field: string, text: string): boolean => {
    if (files === undefined || files.length === 0) return false;
    if (text !== "") draftsOf(ctx).restore(field, text);
    talk.say(unbuilt(text === "" ? undefined : text));
    return true;
  };
  const threadOf = (id: string): ThreadOut | undefined => talk.threads.find((item) => item.id === Number(id));

  return {
    answer: (id, text, files, option) => {
      const field = `question:${id}`;
      const question = talk.questions?.find((item) => item.id === Number(id));
      if (question === undefined || withFiles(files, field, text)) return;
      press({ field, typed: text, card: [`q${id}`, question.at], send: () => api.question_answer(
        option === undefined ? { text, option: null } : { text: null, option }, { question: question.id }) });
    },
    decide: (id, accept) => {
      const question = talk.questions?.find((item) => item.id === Number(id));
      const version = question?.version;
      if (question === undefined || version === null || version === undefined) return;
      press({ card: [`q${id}`, question.at], otherwise: NOT_CHANGED,
        send: () => api.question_decide({ accept, version }, { question: question.id }) });
    },
    send: (project, text, files) => {
      const field = `send:${project}`;
      if (withFiles(files, field, text)) return;
      press({ field, typed: text, send: () => api.project_message({ text }, { project: Number(project) }) });
    },
    followUp: (_project, thread, text, files, option = false) => {
      const field = `thread:${thread}`;
      if (withFiles(files, field, text)) return;
      const seen = option ? threadOf(thread)?.seen ?? 0 : null;
      press({ ...(option ? {} : { field, typed: text }),
        send: () => api.message_reply({ text, option, seen }, { message: Number(thread) }) });
    },
    replyNotice: (id, text, files, option = false) => {
      const field = `notice:${id}`;
      if (withFiles(files, field, text)) return;
      const notice = talk.notices?.find((item) => item.id === Number(id));
      const seen = option ? notice?.seen ?? 0 : null;
      press({ ...(option ? {} : { field, typed: text }),
        send: () => api.notice_reply({ text, option, seen }, { notice: Number(id) }) });
    },
    dismissThread: (_project, id) => {
      const thread = threadOf(id);
      if (thread === undefined) return;
      const seen = threadSeen(thread);
      press({ card: [`t${id}`, seen], otherwise: NOT_CHANGED,
        send: () => api.message_dismiss({ seen_at: seen }, { message: thread.id }) });
    },
    retry: (_project, id) => press({ send: () => api.message_retry({}, { message: Number(id) }) }),
  };
}
