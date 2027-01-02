// Projects, a project's page and the Personalisation page (docs/phase6c_plan.md §4.2, §4.4, §5 S7):
// views/projects.ts over `projects`, and for an opened one `project`, `project_lately` and `project_threads`.
// Writing to a project and its conversations goes through talk.ts; a new project, a name, a description and a
// suggestion are written here (docs/phase7_plan.md §3.3a); every other press that would write says so, with what
// was typed, and changes nothing.
import { Fragment, h, type ComponentChildren, type VNode } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { LatelyResponse, MessageOut, PictureOut, ProjectCard, ProjectResponse, ProjectsResponse, ThreadOut,
  ThreadsResponse } from "../api/types.gen.ts";
import { DraftContext } from "../components/drafts.ts";
import { suggest } from "../colorMath.ts";
import { mayEditShared, statusColors, type Colors } from "../palette.ts";
import { href } from "../router.ts";
import { LoadState } from "../views/loadState.ts";
import { NewProjectColor } from "../views/newProjectColor.ts";
import { Projects, NEW_PATH } from "../views/projects.ts";
import { ColoursPage } from "../views/projectSettings.ts";
import type { NewProject, Pressed, ProjectInfo, ProjectsActions, ProjectsData } from "../views/projectTypes.ts";
import type { Message, Picture, Project, ProjectChat, Role, Thread } from "../views/types.ts";
import { useColors, type ColorsStore } from "./colors.ts";
import { DocumentBody } from "./docs.ts";
import { useLoaded, type Loaded } from "./load.ts";
import { draftsOf, onItsWay, talkActions, threadSeen, unbuilt, UNBUILT, useAway } from "./talk.ts";
import { takeKept, write } from "./write.ts";
import { pictureSrc, type Screen, type ScreenContext } from "./screen.ts";

export { UNBUILT, unbuilt };
const FILES_UNREAD: Readonly<Record<Exclude<ProjectResponse["files_unread"], "">, string>> = {
  folder: "The project's folder could not be read, so its files are as they were last read.",
  part: "Part of the project's folder could not be read; those files are as they were last read.",
};
const UNREAD: Readonly<Record<ProjectsResponse["unread"][number], string>> = {
  running: "What is being worked on right now could not be read.",
  eta: "Finish estimates could not be read or are out of date, so none are shown.",
  holds: "Until when a held message waits could not be read.",
};

/** What only an opened project's page reads. */
export interface Detail {
  readonly project: ProjectResponse;
  readonly lately: LatelyResponse["items"];
  readonly threads: readonly ThreadOut[];
  readonly unread: ThreadsResponse["unread"];
}

export function pictures(found: readonly PictureOut[]): readonly Picture[] {
  return found.map((picture) => ({ label: picture.label,
    ...(picture.removed === "" ? { src: pictureSrc(picture.id) } : { src: null, removed: picture.removed }),
    alt: picture.label === "" ? "Picture" : `Picture ${picture.label}`,
    width: picture.width, height: picture.height }));
}

export function message(item: MessageOut): Message {
  const other = item.mine && item.by !== null;
  return {
    from: other ? "other" : item.mine ? "you" : "assistant", ...(other ? { by: item.by! } : {}),
    text: item.text, at: item.at,
    ...(item.failed ? { failed: true } : {}), ...(item.noted ? { noted: true } : {}),
    ...(item.sorting ? { sorting: true } : {}), ...(item.held_until === null ? {} : { heldUntil: item.held_until }),
    ...(item.pictures.length === 0 ? {} : { pictures: pictures(item.pictures) }),
    ...(item.suggestions.length === 0 ? {} : { suggestions: item.suggestions }),
  };
}

export function thread(item: ThreadOut): Thread {
  return { id: String(item.id), needsYou: item.needs_you, quiet: item.quiet, messages: item.messages.map(message) };
}

/** What is said about the project's files, if anything. */
export function filesLines(project: ProjectResponse): readonly string[] {
  return [
    ...(project.files_unread === "" ? [] : [FILES_UNREAD[project.files_unread]]),
    ...(project.files_more === 0 ? [] : [`${project.files_more} more files are left out: a project keeps at most 400.`]),
  ];
}

/** What an opened document of the list shows. */
export type ReportView = (report: string) => ComponentChildren;

function chatOf(found: ProjectResponse["clearing"]): ProjectChat | null {
  return found === null ? null : { state: found.state, context: found.context, threshold: found.threshold,
    amber: found.amber, freshSession: found.fresh_session, freshAmber: found.fresh_amber,
    freshRed: found.fresh_red, freshClears: found.fresh_clears };
}

export function projectInfo(card: ProjectCard, detail?: Detail, body?: ReportView): ProjectInfo {
  return {
    id: String(card.id), version: card.version, name: card.name, color: card.color, highlighted: card.highlighted, canWrite: card.can_write, canManage: card.can_manage,
    current: card.activity === "working", about: card.about, activity: card.activity, paused: card.paused,
    forYou: card.for_you, builtIn: card.built_in, background: null, decisions: card.decisions,
    phases: card.phases.map((phase) => ({ id: phase.id, name: phase.name, state: phase.state, etaMs: phase.eta_ms,
      subtasks: phase.subtasks })),
    threads: detail === undefined ? [] : detail.threads.map(thread),
    lately: detail === undefined ? [] : detail.lately.map((done) => ({ id: String(done.id), at: done.at,
      text: done.text })),
    goals: detail?.project.goals ?? [],
    reports: (detail?.project.reports ?? []).map((report) => ({ ...report, blocks: [],
      ...(body === undefined ? {} : { body: () => body(report.id) }) })),
    suggestions: detail?.project.suggestions ?? [],
    chat: chatOf(detail?.project.clearing ?? null),
  };
}

export function projectsData(list: ProjectsResponse, open: { readonly id: number; readonly detail: Detail } | null,
    role: Role, timeZone: string, now: string, body?: ReportView): ProjectsData {
  return { now, timeZone, role, viewersRead: true, canCreate: list.can_create,
    // chats run on the server until there are spaces of their own (#131): nothing to choose
    places: { offered: "server", usual: "server" },
    projects: list.projects.map((card) => card.id === open?.id ? projectInfo(card, open.detail, body)
      : projectInfo(card)) };
}

/** Every page of a paged list; the first refusal is the answer. */
export async function readAll<T>(read: (before: number | null) => Promise<ApiResult<{ next_before: number | null } & T>>,
    of: (page: T) => readonly unknown[]): Promise<ApiResult<unknown[]>> {
  const all: unknown[] = [];
  let before: number | null = null;
  do {
    const result: ApiResult<{ next_before: number | null } & T> = await read(before);
    if (!result.ok) return result;
    all.push(...of(result.value));
    before = result.value.next_before;
  } while (before !== null);
  return { ok: true, value: all };
}

export async function readDetail(api: Client["api"], id: number): Promise<ApiResult<Detail>> {
  const project = await api.project(null, { project: id });
  if (!project.ok) return project;
  const lately = await readAll<LatelyResponse>((before) => api.project_lately(null, { project: id, before }),
    (page) => page.items);
  if (!lately.ok) return lately;
  const unread = new Set<ThreadsResponse["unread"][number]>();
  const threads = await readAll<ThreadsResponse>((before) => api.project_threads(null, { project: id, before }),
    (page) => {
      for (const part of page.unread) unread.add(part);
      return page.threads;
    });
  if (!threads.ok) return threads;
  return { ok: true, value: { project: project.value, lately: lately.value as LatelyResponse["items"],
    threads: threads.value as ThreadOut[], unread: [...unread] } };
}

/** Lines said above a page, brought into view when a press added one. */
export function Notes(props: { readonly lines: readonly string[]; readonly said: string | null }) {
  const said = useRef<HTMLParagraphElement>(null);
  useEffect(() => said.current?.scrollIntoView?.({ block: "nearest" }), [props.said]);
  return h(Fragment, null, [
    ...props.lines.map((line) => h("p", { key: line, className: "unbuilt", role: "status" }, line)),
    props.said === null ? null : h("p", { key: "said", ref: said, className: "unbuilt", role: "status" }, props.said),
  ]);
}

/** The presses of 7b and of the later steps: each still says that it isn't built. */
function unbuiltActions(say: (words: string) => void): Pick<ProjectsActions, "setPaused" | "setPlace" | "runNow"
    | "setSchedule" | "setSteps"> {
  const no = (): void => say(unbuilt());
  return { setPaused: no, setPlace: no, runNow: no, setSchedule: no, setSteps: no };
}

export const NOT_SAVED = "This couldn't be saved. Nothing was changed.";
export const NOT_CREATED = "The project couldn't be created. Nothing was changed.";

/** One press, as a promise of how it ended (views/projectTypes.ts Pressed). */
function pressed(ctx: ScreenContext, send: () => Promise<ApiResult<unknown>>, otherwise: string, typed: string,
    done: () => void, changed?: () => void): Pressed {
  return new Promise((resolve) => {
    void write({ send, otherwise, onSignedOut: ctx.onSignedOut, confirm: ctx.confirm,
      ...(typed === "" ? {} : { typed: { user: ctx.user.id, text: typed } }),
      done: () => {
        done();
        resolve(null);
      },
      // what was typed is still in its box: the line says only why
      failed: (line, code) => {
        if (code === "conflict") changed?.();
        resolve(line === null ? "" : line.split(" What you wrote: ")[0]!);
      } });
  });
}

/** The presses of the projects' own things. `made`: a project was created, with its id. */
export function projectActions(ctx: ScreenContext, reload: () => void, made: (id: number) => void,
    color: (project: NewProject) => Promise<string | null>):
    Pick<ProjectsActions, "rename" | "describe" | "decideSuggestion" | "create"> {
  const api = ctx.client.api;
  // refused as changed meanwhile: read again, so that closing the box shows how it reads now
  const edit = (id: string, name: string | null, about: string | null, version: string): Pressed =>
    pressed(ctx, () => api.project_edit({ name, about, version }, { project: Number(id) }), NOT_SAVED,
      name ?? about ?? "", reload, reload);
  return {
    rename: (id, name, version) => edit(id, name, null, version ?? ""),
    describe: (id, about, version) => edit(id, null, about, version ?? ""),
    decideSuggestion: (_project, id, take) =>
      pressed(ctx, () => api.suggestion_review({ take }, { suggestion: Number(id) }), NOT_SAVED, "", reload),
    create: async (project) => {
      const chosen = await color(project);
      let id = 0;
      return pressed(ctx, async () => {
        const result = await api.project_add({ name: project.name, about: project.about, color: chosen });
        if (result.ok) id = result.value.id;
        return result;
      }, NOT_CREATED, [project.name, project.about].filter((text) => text !== "").join(": "), () => made(id));
    },
  };
}

/** The popup for a new project's colour (D-496), before it is made: first the one for everyone, closing it keeps
 * the colour suggested, which is the one furthest from the others; whoever makes the project gets it, owner or
 * not. Then, with own colours, one's own: `own`, to be kept once the project is there. */
function Asking(props: { readonly store: ColorsStore; readonly name: string; readonly role: Role;
  readonly done: (color: string, own: string | undefined) => void }) {
  const state = useColors(props.store);
  // a maker who may not set everyone's checks tries their own here
  const [checks, setChecks] = useState<Colors["checks"] | null>(null);
  const colors = checks === null ? state.colors : { ...state.colors, checks };
  const projects = state.projects;
  const [suggested] = useState(() => suggest(projects, colors.checks, statusColors(colors.shared)));
  const chosen = useRef(suggested);
  return h(NewProjectColor, { project: { id: "new", name: props.name, color: suggested, current: false,
    threads: [], canWrite: true }, projects, colors, role: props.role, maker: true,
    onShared: (color) => {
      chosen.current = color;
    },
    onChecks: (next, own) => {
      if (own) void props.store.change({ ...state.colors, own: { ...state.colors.own, checks: next } }, props.role);
      else if (mayEditShared(props.role)) void props.store.change({ ...state.colors, checks: next }, props.role);
      else setChecks(next);
    },
    onDone: (own, chose) => props.done(chosen.current, colors.onlyMe && chose ? own ?? "shared" : undefined) });
}

function page(ctx: ScreenContext, name: "colors" | "decisions" | "people", at?: string) {
  return ctx.link(at === undefined ? href(name) : `${href(name)}/${at}`);
}

function View(props: { readonly ctx: ScreenContext; readonly list: ProjectsResponse; readonly open: string | null;
  readonly detail: Detail | null; readonly reload: () => void }) {
  const { ctx, list, open } = props;
  const [said, setSaid] = useState<string | null>(() => takeKept(ctx.user.id));
  const away = useAway();
  const detail = props.detail === null ? null : { ...props.detail,
    threads: props.detail.threads.filter((item) => !away.hidden(`t${item.id}`, threadSeen(item))) };
  const shown = detail === null || open === null ? null : { id: Number(open), detail };
  const [asking, setAsking] = useState<{ readonly name: string;
    readonly done: (color: string, own: string | undefined) => void } | null>(null);
  const mine = useRef<string | undefined>(undefined);
  const colorFor = async (project: NewProject): Promise<string | null> => {
    if (!list.can_create) return null;
    await ctx.colors.load();
    return new Promise((resolve) => setAsking({ name: project.name, done: (color, own) => {
      setAsking(null);
      mine.current = own;
      resolve(color);
    } }));
  };
  const presses = projectActions(ctx, props.reload, (id) => {
    if (mine.current !== undefined) void ctx.colors.preference(`color:project:${id}`, mine.current);
    props.reload();
    ctx.go(`${href("queue")}/${id}`);
  }, colorFor);
  const { send, followUp, dismissThread, retry } = talkActions({ ctx, say: setSaid, reload: props.reload, away,
    threads: props.detail?.threads ?? [] });
  return h(Fragment, null, h(DraftContext.Provider, { value: draftsOf(ctx), children: h(Fragment, null, [
    h(Notes, { key: "notes", said,
      lines: [...[...new Set([...list.unread, ...(props.detail?.unread ?? [])])].map((part) => UNREAD[part]),
        ...(props.detail === null ? [] : filesLines(props.detail.project))] }),
    h(Projects, { key: "projects",
      data: projectsData(list, shown, ctx.role, ctx.timeZone, new Date(ctx.live.now()).toISOString(),
        shown === null ? undefined : (name) => h(DocumentBody, { key: name, ctx, project: shown.id, name })), open,
      link: (to) => ctx.link(to === null ? href("queue") : `${href("queue")}/${to}`),
      page: (name, at) => page(ctx, name, at),
      onCreated: () => undefined,
      actions: { ...unbuiltActions(setSaid), ...presses, send, followUp, dismissThread, retry } }),
    asking === null ? null : h(Asking, { key: "asking", store: ctx.colors, role: ctx.role, ...asking }),
  ]) }));
}

function failedOr<T>(loaded: Loaded<T>, what: string, retry: () => void): VNode | null {
  return loaded.load === "ok" ? null : h(Fragment, null, h(LoadState, { load: loaded.load, what, onRetry: retry }));
}

/** A message of the reader's is on its way in this project (D-246). */
export const busy = (detail: Detail): boolean => detail.threads.some((item) => onItsWay(item.messages));

function Opened(props: { readonly ctx: ScreenContext; readonly list: ProjectsResponse; readonly id: number;
  readonly reload: () => void }) {
  const { ctx, id } = props;
  const [loaded, reload] = useLoaded(() => readDetail(ctx.client.api, id),
    { env: ctx.live, fast: busy, onSignedOut: ctx.onSignedOut });
  return loaded.load === "ok"
    ? h(View, { ctx, list: props.list, open: String(id), detail: loaded.value, reload: () => {
      reload();
      props.reload();
    } })
    : failedOr(loaded, "The project", reload);
}

/** "/queue/3" → "3"; "/queue" → null. */
export function openedIn(path: string): string | null {
  const prefix = `${href("queue")}/`;
  return path.startsWith(prefix) ? path.slice(prefix.length) || null : null;
}

function ProjectsScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => ctx.client.api.projects(null),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load !== "ok") return failedOr(loaded, "The projects", reload);
  const open = openedIn(ctx.path);
  // one the reader has no grant on, or none at all, shows the list
  const known = loaded.value.projects.find((card) => String(card.id) === open);
  if (known !== undefined) {
    return h(Fragment, null, h(Opened, { key: known.id, ctx, list: loaded.value, id: known.id, reload }));
  }
  return h(Fragment, null, h(View, { ctx, list: loaded.value, open: open === NEW_PATH ? open : null, detail: null,
    reload }));
}

// ---- Personalisation ----------------------------------------------------------------------------

function Colours(props: { readonly ctx: ScreenContext }) {
  const { ctx } = props;
  const store = ctx.colors;
  const state = useColors(store);
  const defaults = Object.fromEntries(state.projects.map((project) => [project.id, store.defaultOf(project.id)!]));
  return h(Fragment, null, [
    h(Notes, { key: "notes", lines: [], said: state.said }),
    h(ColoursPage, { key: "colours", projects: state.projects, colors: state.colors, defaults, role: ctx.role,
      onColors: (next: Colors) => void store.change(next, ctx.role),
      onColor: (id: string, color: string) => void store.shareProject(id, color) }),
  ]);
}

function ColoursScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  // as they are now, not as the visit began
  const [loaded, reload] = useLoaded(() => ctx.colors.load(), { env: ctx.live, onSignedOut: ctx.onSignedOut });
  return loaded.load === "ok" ? h(Fragment, null, h(Colours, { ctx })) : failedOr(loaded, "The colours", reload);
}

export const screen: Screen | null = ProjectsScreen;
export const colors: Screen | null = ColoursScreen;
