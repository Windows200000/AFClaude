// Home (docs/phase6c_plan.md §4.1, §5 S4): views/home.ts over `home`, `home_questions`, `home_notices` and each
// project's `project_threads`, read every REFRESH_MS, and `past`, read when the page opens. Usage, "Holding
// until", the owner tiles, the plan and the last run are S5: a line says they aren't shown yet. Reading only:
// every press that would write says so, with what was typed, and changes nothing (phases 7a, 7b).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { HomeResponse, NoticeOut, NoticesResponse, PastOut, PastResponse, QuestionOut, QuestionsResponse,
  ThreadOut, ThreadsResponse } from "../api/types.gen.ts";
import { Home } from "../views/home.ts";
import type { HomeActions, HomeData, PastItem, Role } from "../views/types.ts";
import { REFRESH_MS, useLoaded, type Loaded } from "./load.ts";
import { message, Notes, pictures, readAll, thread, unbuilt } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const OVERVIEW_UNBUILT = "Usage, when work goes on, the plan and the last run aren't shown here yet.";
export const NO_PAST = "The past items could not be read.";
export const UNREAD: Readonly<Record<HomeResponse["unread"][number] | ThreadsResponse["unread"][number], string>> = {
  login: "The sign-in instructions could not be read.",
  holds: "Until when a held message waits could not be read.",
  paused_reason: "Why AFClaude stopped itself could not be read.",
  running: "What is being worked on right now could not be read.",
  eta: "Finish estimates could not be read or are out of date, so none are shown.",
};

/** What is read every minute. */
export interface Current {
  readonly home: HomeResponse;
  readonly questions: readonly QuestionOut[];
  readonly notices: readonly NoticeOut[];
  /** By project id. */
  readonly threads: ReadonlyMap<number, readonly ThreadOut[]>;
  readonly unread: readonly (keyof typeof UNREAD)[];
}

export async function readCurrent(api: Client["api"]): Promise<ApiResult<Current>> {
  const home = await api.home(null);
  if (!home.ok) return home;
  const questions = await readAll<QuestionsResponse>((before) => api.home_questions(null, { before }),
    (page) => page.items);
  if (!questions.ok) return questions;
  const notices = await readAll<NoticesResponse>((before) => api.home_notices(null, { before }), (page) => page.items);
  if (!notices.ok) return notices;
  const threads = new Map<number, readonly ThreadOut[]>();
  const unread = new Set<keyof typeof UNREAD>(home.value.unread);
  for (const project of home.value.projects) {
    const found = await readAll<ThreadsResponse>(
      (before) => api.project_threads(null, { project: project.id, before }),
      (page) => {
        for (const part of page.unread) unread.add(part);
        return page.threads;
      });
    if (!found.ok) return found;
    threads.set(project.id, found.value as ThreadOut[]);
  }
  return { ok: true, value: { home: home.value, questions: questions.value as QuestionOut[],
    notices: notices.value as NoticeOut[], threads, unread: [...unread] } };
}

export async function readPast(api: Client["api"]): Promise<ApiResult<readonly PastOut[]>> {
  const found = await readAll<PastResponse>((before) => api.past(null, { before }), (page) => page.items);
  return found.ok ? { ok: true, value: found.value as PastOut[] } : found;
}

const projectId = (id: number | null): string => id === null ? "" : String(id);

export function pastItem(item: PastOut): PastItem {
  return { id: item.id, project: projectId(item.project), text: item.text, outcome: item.outcome, at: item.at,
    ...(item.more === null && item.replies.length === 0 ? {}
      : { more: { text: item.more ?? "", replies: item.replies.map(message) } }) };
}

const EMPTY = { paused: null, runner: "idle", problems: [], questions: [], proposals: [], notices: [],
  usage: { session: null, week: null, readAt: null }, holding: { kind: "unknown" }, owner: null, phases: null,
  lineup: [], lastRun: null, projects: [], past: [] } as const;

export function homeData(loaded: Loaded<Current>, past: readonly PastOut[], role: Role, timeZone: string,
    now: string): HomeData {
  const base = { ...EMPTY, now, timeZone, role, overviewUnbuilt: OVERVIEW_UNBUILT };
  if (loaded.load !== "ok") return { ...base, load: loaded.load === "loading" ? "loading" : "unreachable" };
  const { home, questions, notices, threads } = loaded.value;
  const oldestFirst = [...questions].sort((a, b) => a.id - b.id);
  return {
    ...base,
    load: "ok",
    paused: home.paused === null ? null
      : { since: home.paused.since ?? now, reason: home.paused.reason, byError: home.paused.by_error },
    runner: home.runner,
    problems: home.problems.map((problem) => ({ kind: problem.kind, since: problem.since,
      ...(problem.text === null ? {} : { text: problem.text }) })),
    questions: oldestFirst.filter((item) => !item.proposal).map((item) => ({ id: String(item.id),
      project: projectId(item.project), text: item.text, options: item.options, blocking: item.blocking, at: item.at,
      ...(item.pictures.length === 0 ? {} : { pictures: pictures(item.pictures) }) })),
    proposals: oldestFirst.filter((item) => item.proposal).map((item) => ({ id: String(item.id),
      project: projectId(item.project), text: item.text, at: item.at })),
    notices: notices.map((notice) => ({ id: String(notice.id),
      project: notice.project === null ? null : String(notice.project), title: notice.title, text: notice.text,
      at: notice.at, replies: notice.replies.map(message),
      ...(notice.pictures.length === 0 ? {} : { pictures: pictures(notice.pictures) }) })),
    projects: home.projects.map((project) => ({ id: String(project.id), name: project.name, color: project.color,
      highlighted: project.highlighted, current: project.current, canWrite: project.can_write,
      threads: (threads.get(project.id) ?? []).map(thread) })),
    past: past.map(pastItem),
  };
}

export function actionsFor(say: (words: string) => void, reload: () => void): HomeActions {
  const no = (): void => say(unbuilt());
  const typed = (text: string): void => say(unbuilt(text));
  return {
    answer: (_question, text) => typed(text), decide: no, dismissNotice: no,
    replyNotice: (_notice, text) => typed(text), send: (_project, text) => typed(text),
    followUp: (_project, _thread, text) => typed(text), dismissThread: no, retry: no, reload,
  };
}

function HomeScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => readCurrent(ctx.client.api),
    { env: ctx.live, every: REFRESH_MS, onSignedOut: ctx.onSignedOut });
  const [past, reloadPast] = useLoaded(() => readPast(ctx.client.api),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  const [said, setSaid] = useState<string | null>(null);
  const data = homeData(loaded, past.load === "ok" ? past.value : [], ctx.role, ctx.timeZone,
    new Date(ctx.live.now()).toISOString());
  const lines = loaded.load !== "ok" ? []
    : [...loaded.value.unread.map((part) => UNREAD[part]), ...(past.load === "failed" ? [NO_PAST] : [])];
  return h(Fragment, null, [
    h(Notes, { key: "notes", lines, said }),
    h(Home, { key: "home", data, actions: actionsFor(setSaid, () => {
      reload();
      reloadPast();
    }) }),
  ]);
}

export const screen: Screen | null = HomeScreen;
