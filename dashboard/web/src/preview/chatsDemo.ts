// The Chats page over made-up data.
import { h } from "preact";
import { useState } from "preact/hooks";
import { ChatsPage, type ChatsActions, type ChatsData } from "../views/chats.ts";
import type { Handoff, Rule, Session, SessionProject, Stopped, Verdict } from "../views/chatsModel.ts";
import type { Role } from "../views/types.ts";

export const CHATS_STATES = [
  { id: "normal", label: "a usual day" },
  { id: "one", label: "one stopped" },
  { id: "idle", label: "nothing running" },
  { id: "empty", label: "nothing at all" },
  { id: "nolink", label: "no link to one" },
  { id: "wrong", label: "saving fails" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
  { id: "viewer", label: "not the owner" },
] as const;
export type ChatsState = typeof CHATS_STATES[number]["id"];

export function chatsRole(state: ChatsState): Role {
  return state === "viewer" ? "viewer" : "owner";
}

/** The made-up viewer is on the first project alone. */
export const viewerProjects = (projects: readonly SessionProject[]): string[] =>
  projects.slice(0, 1).map((project) => project.id);

export const FAILED = "Not saved: the server did not answer. Nothing changed. Try again in a moment.";

const slug = (name: string): string => name.toLowerCase().replace(/[^a-z0-9]+/g, "-");

export function chatsSample(state: ChatsState, now: string, projects: readonly SessionProject[],
  paused = false): ChatsData {
  if (state === "loading" || state === "failed") return { load: state };
  const at = (minutes: number): string => new Date(Date.parse(now) + minutes * 60_000).toISOString();
  const stop = (id: string, title: string, folder: string, stopped: number, reset: number,
    more: Partial<Stopped> = {}): Stopped => ({ id, title, folder, stoppedAt: at(-stopped), resetAt: at(reset),
    remote: false, decision: null, ...more });
  const stopped = [
    stop("a", "Sort the holiday photos by place", "~/photos", 25, 135),
    stop("b", "Why does the invoice export drop the last line?", "~/code/invoices", 70, 135),
    stop("c", "Draft the letter to the landlord", "~/notes", 190, -10),
    stop("d", "Add dark mode to the recipe page", "~/code/recipes", 300, 135, { decision: "continue" }),
    stop("e", "Rename every file in the archive", "~/scratch", 1500, -800),
    stop("f", "Plan the move week by week", "~/notes", 2900, -2000, { remote: true }),
  ];
  const notes = (minutes: number, summary: string, done: readonly string[], doing: readonly string[],
    next: readonly string[]): Handoff => ({ at: at(-minutes), summary, done, doing, next });
  const manager = (k: number, rest: Pick<Session, "state" | "handoff">, began: number, last: number,
    id = `manager-${k}`): Session => {
    const { id: key, name, color, highlighted } = projects[k % projects.length]!;
    return { id, name: `${name} task-manager`, claudeName: `afc-${slug(name)}-task-manager`, kind: "manager",
      project: { id: key, name, color, highlighted: highlighted === true }, url: `https://claude.ai/code/made-up-${id}`,
      startedAt: at(-began), lastAt: at(-last), ...rest };
  };
  const sessions: Session[] = [
    manager(1, { state: "waiting", handoff: notes(100,
      "The list view is finished; it waits for your answer about the order.",
      ["The list view and its tests"], [], ["Sorting, once you have answered"]) }, 600, 95),
    manager(0, { state: "working", handoff: notes(75, "The plant list is built and tested; the bed layout is next.",
      ["Adding and editing plants", "Sorting by name"], ["The month filter"],
      ["The bed layout", "A first look on a small screen"]) }, 190, 2),
    { id: "stall-1", name: "Fixing the photo upload", claudeName: "afc-stall-fixing-the-photo-upload-4c1a",
      kind: "stall", project: null, state: "saving", startedAt: at(-130), lastAt: at(-6),
      url: "https://claude.ai/code/made-up-stall-1", handoff: notes(6,
        "Large photos now upload; small ones still turn sideways.", ["Large photos"], ["Turning small photos"], []) },
    manager(0, { state: "done", handoff: notes(1_700, "Sign-in works and is documented.",
      ["Sign-in", "Its short guide"], [], []) }, 2_100, 1_700, "manager-old"),
    { id: "review-1", name: "Last month's usage review", claudeName: "afc-review", kind: "review", project: null,
      state: "done", startedAt: at(-4_400), lastAt: at(-4_350), url: "https://claude.ai/code/made-up-review-1",
      handoff: null },
  ];
  const nothing = state === "empty";
  return {
    load: "ok", paused, problem: null, removed: null,
    stopped: nothing ? [] : state === "one" ? stopped.slice(0, 1) : stopped,
    rules: nothing || state === "one" ? [] : [{ id: 1, scope: "project", match: "~/scratch", decision: "ignore" }],
    sessions: nothing ? [] : state === "idle" ? sessions.filter((session) => session.state === "done")
      : state === "nolink" ? sessions.map((session) => ({ ...session, url: null })) : sessions,
  };
}

export type ChatsAction =
  | { readonly kind: "decide"; readonly ids: readonly string[]; readonly verdict: Verdict | null }
  | { readonly kind: "runNow"; readonly id: string }
  | { readonly kind: "addRule"; readonly scope: Rule["scope"]; readonly match: string; readonly verdict: Verdict }
  | { readonly kind: "removeRule"; readonly id: number }
  | { readonly kind: "restoreRule" }
  | { readonly kind: "dismiss" };

export function applyChats(data: ChatsData, action: ChatsAction, fails = false): ChatsData {
  if (data.load !== "ok") return data;
  if (action.kind === "dismiss") return { ...data, problem: null };
  if (fails) return { ...data, problem: FAILED };
  const next = { ...data, problem: null, removed: null };
  if (action.kind === "decide") {
    return { ...next, stopped: data.stopped.map((chat) =>
      action.ids.includes(chat.id) ? { ...chat, decision: action.verdict, now: false } : chat) };
  }
  if (action.kind === "runNow") {
    return { ...next, stopped: data.stopped.map((chat) =>
      chat.id === action.id ? { ...chat, decision: "continue", now: true } : chat) };
  }
  if (action.kind === "addRule") {
    const id = Math.max(0, ...data.rules.map((rule) => rule.id)) + 1;
    // the same match again replaces its rule (store.add_rule); the new rule answers, not an earlier one-off
    return { ...next,
      rules: [...data.rules.filter((rule) => rule.match !== action.match),
        { id, scope: action.scope, match: action.match, decision: action.verdict }],
      stopped: data.stopped.map((chat) => chat.id === action.match || chat.folder === action.match
        ? { ...chat, decision: null } : chat) };
  }
  if (action.kind === "removeRule") {
    return { ...next, rules: data.rules.filter((rule) => rule.id !== action.id),
      removed: data.rules.find((rule) => rule.id === action.id) ?? null };
  }
  return data.removed === null ? data : { ...next, rules: [...data.rules, data.removed] };
}

export function ChatsDemo(props: { readonly state: ChatsState; readonly now: string; readonly timeZone: string;
  readonly paused: boolean; readonly projects: readonly SessionProject[] }) {
  const [data, setData] = useState(() => chatsSample(props.state, props.now, props.projects, props.paused));
  const act = (action: ChatsAction): void =>
    setData((current) => applyChats(current, action, props.state === "wrong"));
  const actions: ChatsActions = {
    decide: (ids, verdict) => act({ kind: "decide", ids, verdict }),
    runNow: (id) => act({ kind: "runNow", id }),
    addRule: (scope, match, verdict) => act({ kind: "addRule", scope, match, verdict }),
    removeRule: (id) => act({ kind: "removeRule", id }),
    restoreRule: () => act({ kind: "restoreRule" }),
    dismiss: () => act({ kind: "dismiss" }),
    reload: () => setData(chatsSample("normal", props.now, props.projects, props.paused)),
  };
  return h(ChatsPage, {
    data: data.load === "ok" ? { ...data, paused: props.paused } : data,
    actions, clock: { now: props.now, timeZone: props.timeZone }, role: chatsRole(props.state),
    projects: viewerProjects(props.projects),
  });
}
