// Home (docs/phase6c_plan.md §4.1, §5 S4): views/home.ts over `home`, `home_questions`, `home_notices` and each
// project's `project_threads`, read every REFRESH_MS (every FAST_MS while a message of the reader's is on its
// way), and `past`, read when the page opens. Its presses write through talk.ts; putting a notice away is the
// reader's own mark (D-635).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { HomeResponse, NoticeOut, NoticesResponse, PastOut, PastResponse, QuestionOut, QuestionsResponse,
  ThreadOut, ThreadsResponse } from "../api/types.gen.ts";
import { DraftContext } from "../components/drafts.ts";
import { Home } from "../views/home.ts";
import type { Holding, HomeActions, HomeData, Meter, OwnerStatus, PastItem, Role } from "../views/types.ts";
import { REFRESH_MS, useLoaded, type Loaded } from "./load.ts";
import { message, Notes, pictures, readAll, thread } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";
import { draftsOf, newestOf, onItsWay, talkActions, threadSeen, useAway, type Away } from "./talk.ts";
import { takeKept, write } from "./write.ts";

export const NO_PAST = "The past items could not be read.";
export const NOT_PUT_AWAY = "The notice could not be put away. Nothing was changed.";
export const UNREAD: Readonly<Record<HomeResponse["unread"][number] | ThreadsResponse["unread"][number], string>> = {
  login: "The sign-in instructions could not be read.",
  holds: "Until when a held message waits could not be read.",
  paused_reason: "Why AFClaude stopped itself could not be read.",
  running: "What is being worked on right now could not be read.",
  eta: "Finish estimates could not be read or are out of date, so none are shown.",
  usage: "How much is used could not be read or is out of date, so it isn't shown.",
  next_run: "When work goes on could not be read or is out of date.",
  last_run: "What the last run did could not be read.",
  fill: "How runs fill a session could not be read.",
  threshold: "The forecast for the week could not be read.",
  context: "How heavy the task-manager's chat is could not be read.",
  split: "Who used how much of the week could not be read.",
  review: "When the next usage review is could not be read.",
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

/** What only the owner gets; null for anyone else, as the server sends it. */
function ownerStatus(home: HomeResponse): OwnerStatus | null {
  const { owner } = home;
  if (owner === null) return null;
  const { fill, forecast, cache, context, host, split, review } = owner;
  return {
    fill: fill === null ? null : { toFullMs: fill.to_full_ms, topUpAt: fill.top_up_at,
      lastRun: fill.last_run === null ? null
        : { at: fill.last_run.at, from: fill.last_run.start_pct, to: fill.last_run.end_pct } },
    forecast: forecast === null ? null : { weekEnd: forecast.week_end, threshold: forecast.threshold },
    expectedStart: owner.expected_start,
    context: context === null ? null : { tokens: context.tokens, estimated: context.estimated,
      threshold: context.threshold, amber: context.amber, breakEven: context.break_even },
    cache: cache === null ? null : { expiresAt: cache.expires_at, rereadSession: cache.reread_session,
      rereadWeek: cache.reread_week, freshSession: cache.fresh_session, freshWeek: cache.fresh_week,
      freshEstimated: cache.fresh_estimated,
      ...(cache.fresh_amber === null || cache.fresh_red === null ? {}
        : { freshAmber: cache.fresh_amber, freshRed: cache.fresh_red }),
      ...(cache.reread_amber === null || cache.reread_red === null ? {}
        : { rereadAmber: cache.reread_amber, rereadRed: cache.reread_red }) },
    host: host === null ? null : { ranAt: host.ran_at, total: host.total, issues: host.issues },
    split: split === null ? null : { afclaudePoints: split.afclaude_points, ownPoints: split.own_points },
    review,
    unread: (["split", "review"] as const).filter((part) => home.unread.includes(part)),
    noChat: owner.no_chat,
  };
}

const meter = (found: HomeResponse["usage"]["session"]): Meter | null =>
  found === null ? null : { percent: found.percent, resetsAt: found.resets_at };

function holding(found: HomeResponse["holding"]): Holding {
  if (found.kind !== "until") return { kind: found.kind };
  return found.at === null ? { kind: "unknown" } : { kind: "until", at: found.at };
}

const EMPTY = { paused: null, runner: "idle", problems: [], questions: [], proposals: [], notices: [],
  usage: { session: null, week: null, readAt: null }, holding: { kind: "unknown" }, owner: null, phases: null,
  lineup: [], lastRun: null, projects: [], past: [] } as const;

export function homeData(loaded: Loaded<Current>, past: readonly PastOut[], role: Role, timeZone: string,
    now: string): HomeData {
  const base = { ...EMPTY, now, timeZone, role };
  if (loaded.load !== "ok") return { ...base, load: loaded.load === "loading" ? "loading" : "unreachable" };
  const { home, questions, notices, threads } = loaded.value;
  const oldestFirst = [...questions].sort((a, b) => a.id - b.id);
  return {
    ...base,
    load: "ok",
    paused: home.paused === null ? null
      : { since: home.paused.since ?? now, reason: home.paused.reason, byError: home.paused.by_error },
    runner: home.runner,
    usage: { session: meter(home.usage.session), week: meter(home.usage.week), readAt: home.usage.read_at },
    holding: holding(home.holding),
    owner: ownerStatus(home),
    phases: home.plan === null ? null : { project: String(home.plan.project), steps: home.plan.steps.map((step) => ({
      id: step.id, name: step.name, state: step.state, etaMs: step.eta_ms, subtasks: step.subtasks })) },
    lineup: home.lineup.map((item) => ({ project: projectId(item.project), stage: item.stage, etaMs: item.eta_ms })),
    lastRun: home.last_run === null ? null : { from: home.last_run.started_at, to: home.last_run.ended_at,
      projects: home.last_run.projects.map((item) => ({ project: String(item.project), done: item.done,
        stuck: item.stuck })) },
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
      ...(notice.thread === null ? {} : { thread: String(notice.thread) }),
      ...(notice.pictures.length === 0 ? {} : { pictures: pictures(notice.pictures) }) })),
    projects: home.projects.map((project) => ({ id: String(project.id), name: project.name, color: project.color,
      highlighted: project.highlighted, current: project.current, canWrite: project.can_write,
      threads: (threads.get(project.id) ?? []).map(thread) })),
    past: past.map(pastItem),
  };
}

export const noticeSeen = (notice: NoticeOut): string => newestOf(notice.at, notice.replies);

/** What is shown: without what a press here took away. */
export function without(value: Current, away: Away): Current {
  return { ...value,
    questions: value.questions.filter((item) => !away.hidden(`q${item.id}`)),
    notices: value.notices.filter((item) => !away.hidden(`n${item.id}`, noticeSeen(item))),
    threads: new Map([...value.threads].map(([project, threads]) =>
      [project, threads.filter((item) => !away.hidden(`t${item.id}`, threadSeen(item)))])) };
}

/** A message of the reader's is on its way somewhere on the page (D-246). */
export const busy = (value: Current): boolean =>
  [...value.threads.values()].some((threads) => threads.some((item) => onItsWay(item.messages)))
  || value.notices.some((item) => onItsWay(item.replies));

function HomeScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => readCurrent(ctx.client.api),
    { env: ctx.live, every: REFRESH_MS, fast: busy, onSignedOut: ctx.onSignedOut });
  const [past, reloadPast] = useLoaded(() => readPast(ctx.client.api),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  const [said, setSaid] = useState<string | null>(() => takeKept(ctx.user.id));
  const away = useAway();
  const current = loaded.load === "ok" ? loaded.value : null;
  const shown: Loaded<Current> = loaded.load !== "ok" ? loaded : { load: "ok", value: without(loaded.value, away) };
  const data = homeData(shown, past.load === "ok" ? past.value : [], ctx.role, ctx.timeZone,
    new Date(ctx.live.now()).toISOString());
  const reloadAll = (): void => {
    reload();
    reloadPast();
  };
  const dismissNotice = (id: string): void => {
    const notice = current?.notices.find((item) => item.id === Number(id));
    if (notice === undefined) return;
    const seen = noticeSeen(notice);
    away.hide(`n${notice.id}`, seen);
    void write({ send: () => ctx.client.api.notice_put_away({ id: notice.id, seen_at: seen }),
      otherwise: NOT_PUT_AWAY, onSignedOut: ctx.onSignedOut,
      done: reloadAll,
      failed: () => {
        away.show(`n${notice.id}`);
        setSaid(NOT_PUT_AWAY);
      } });
  };
  const actions: HomeActions = { ...talkActions({ ctx, say: setSaid, reload: reloadAll, away,
    threads: current === null ? [] : [...current.threads.values()].flat(),
    questions: current?.questions ?? [], notices: current?.notices ?? [] }), dismissNotice, reload: reloadAll };
  const lines = loaded.load !== "ok" ? []
    : [...loaded.value.unread.map((part) => UNREAD[part]), ...(past.load === "failed" ? [NO_PAST] : [])];
  return h(Fragment, null, h(DraftContext.Provider, { value: draftsOf(ctx), children: h(Fragment, null, [
    h(Notes, { key: "notes", lines, said }),
    h(Home, { key: "home", data, actions }),
  ]) }));
}

export const screen: Screen | null = HomeScreen;
