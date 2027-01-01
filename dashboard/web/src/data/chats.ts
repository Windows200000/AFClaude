// Chats (docs/phase6c_plan.md §4.6, §5 S8): views/chats.ts over `chats` and, for the finished ones, the pages of
// `chats_finished`. Reading only: every press that would write says that it isn't built (phases 7a, 7b).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { ChatsResponse, FinishedResponse } from "../api/types.gen.ts";
import { ChatsPage, type ChatsActions, type ChatsData } from "../views/chats.ts";
import type { Session } from "../views/chatsModel.ts";
import type { Role } from "../views/types.ts";
import { useLoaded } from "./load.ts";
import { readAll, UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const UNREAD = "What is being worked on right now could not be read.";
export const moreStopped = (count: number): string => `${count} older stopped chats are not shown here.`;

export interface Read {
  readonly chats: ChatsResponse;
  readonly finished: FinishedResponse["sessions"];
}

export async function readChats(api: Client["api"]): Promise<ApiResult<Read>> {
  const chats = await api.chats(null);
  if (!chats.ok) return chats;
  const finished = await readAll<FinishedResponse>((before) => api.chats_finished(null, { before }),
    (page) => page.sessions);
  if (!finished.ok) return finished;
  return { ok: true, value: { chats: chats.value, finished: finished.value as FinishedResponse["sessions"] } };
}

export function session(item: ChatsResponse["sessions"][number]): Session {
  return { id: item.id, name: item.name, claudeName: item.claude_name, kind: item.kind,
    project: item.project === null ? null : { id: String(item.project.id), name: item.project.name,
      color: item.project.color, highlighted: item.project.highlighted },
    state: item.state, startedAt: item.started_at, lastAt: item.last_at, url: item.url, handoff: item.handoff };
}

export function chatsData(read: Read, problem: string | null): Extract<ChatsData, { load: "ok" }> {
  const { owner } = read.chats;
  return { load: "ok", paused: read.chats.paused, problem, removed: null,
    stopped: (owner?.stopped ?? []).map((chat) => ({ id: chat.id, title: chat.title, folder: chat.folder,
      stoppedAt: chat.stopped_at, resetAt: chat.reset_at ?? chat.stopped_at, remote: chat.remote,
      decision: chat.decision, now: chat.now })),
    rules: owner?.rules ?? [],
    sessions: [...read.chats.sessions, ...read.finished].map(session) };
}

/** Whose page this is: the server decides who is an owner, by what it sent. */
export function pageRole(chats: ChatsResponse, role: Role): Role {
  if (chats.owner !== null) return "owner";
  return role === "owner" ? "viewer" : role;
}

/** The projects of someone who is no owner, as far as a chat shown here is of one: the server sends no others. */
export const ownProjects = (sessions: readonly Session[]): string[] =>
  [...new Set(sessions.flatMap((item) => item.project === null ? [] : [item.project.id]))];

const clock = (ctx: ScreenContext) => ({ now: new Date(ctx.live.now()).toISOString(), timeZone: ctx.timeZone });

function actionsFor(say: (words: string | null) => void, reload: () => void): ChatsActions {
  const no = (): void => say(UNBUILT);
  return { decide: no, runNow: no, addRule: no, removeRule: no, restoreRule: no, dismiss: () => say(null), reload };
}

function View(props: { readonly ctx: ScreenContext; readonly read: Read; readonly reload: () => void }) {
  const { ctx, read } = props;
  const [problem, setProblem] = useState<string | null>(null);
  const data = chatsData(read, problem);
  const more = read.chats.owner?.more_stopped ?? 0;
  const lines = [...(read.chats.unread.length === 0 ? [] : [UNREAD]), ...(more === 0 ? [] : [moreStopped(more)])];
  return h(Fragment, null, [
    ...lines.map((line) => h("p", { key: line, className: "unbuilt", role: "status" }, line)),
    h(ChatsPage, { key: "chats", data, role: pageRole(read.chats, ctx.role), projects: ownProjects(data.sessions),
      clock: clock(ctx), actions: actionsFor(setProblem, props.reload) }),
  ]);
}

function ChatsScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => readChats(ctx.client.api),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { ctx, read: loaded.value, reload }));
  // the page draws its own loading and failed states
  return h(Fragment, null, h(ChatsPage, { data: { load: loaded.load }, role: ctx.role, projects: [],
    clock: clock(ctx), actions: actionsFor(() => undefined, reload) }));
}

export const screen: Screen | null = ChatsScreen;
