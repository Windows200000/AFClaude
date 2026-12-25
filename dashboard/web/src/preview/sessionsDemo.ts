// The Sessions page over made-up data.
import { h } from "preact";
import { useState } from "preact/hooks";
import { SessionsPage, type SessionsData } from "../views/sessions.ts";
import type { Handoff, Session, SessionProject } from "../views/sessionsModel.ts";
import type { Role } from "../views/types.ts";

export const SESSION_STATES = [
  { id: "normal", label: "a usual day" },
  { id: "idle", label: "nothing running" },
  { id: "empty", label: "no sessions yet" },
  { id: "nolink", label: "no link to one" },
  { id: "nonotes", label: "notes missing" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
  { id: "viewer", label: "as a viewer of one project" },
] as const;
export type SessionDemoState = typeof SESSION_STATES[number]["id"];

export function sessionsRole(state: SessionDemoState): Role {
  return state === "viewer" ? "viewer" : "owner";
}

/** The made-up viewer is on the first project alone. */
export const viewerProjects = (projects: readonly SessionProject[]): string[] =>
  projects.slice(0, 1).map((project) => project.id);

const slug = (name: string): string => name.toLowerCase().replace(/[^a-z0-9]+/g, "-");

export function sessionsSample(state: SessionDemoState, now: string,
  projects: readonly SessionProject[]): SessionsData {
  if (state === "loading" || state === "failed") return { load: state };
  if (state === "empty") return { load: "ok", sessions: [] };
  const ago = (minutes: number): string => new Date(Date.parse(now) - minutes * 60_000).toISOString();
  const notes = (minutes: number, summary: string, done: readonly string[], doing: readonly string[],
    next: readonly string[]): Handoff => ({ at: ago(minutes), summary, done, doing, next });
  const project = (at: number): SessionProject => {
    const { id, name, color } = projects[at % projects.length]!;
    return { id, name, color };
  };
  const manager = (at: number, rest: Pick<Session, "state" | "startedAt" | "lastAt" | "handoff">,
    id = `manager-${at}`): Session => {
    const own = project(at);
    return { id, name: `${own.name} task-manager`, claudeName: `afc-${slug(own.name)}-task-manager`,
      kind: "manager", project: own, url: `https://claude.ai/code/made-up-${id}`, ...rest };
  };
  const sessions: Session[] = [
    manager(1, { state: "waiting", startedAt: ago(600), lastAt: ago(95), handoff: notes(100,
      "The list view is finished; it waits for your answer about the order.",
      ["The list view and its tests"], [], ["Sorting, once you have answered"]) }),
    manager(0, { state: "working", startedAt: ago(190), lastAt: ago(2), handoff: notes(75,
      "The plant list is built and tested; the bed layout is next.",
      ["Adding and editing plants", "Sorting by name"], ["The month filter"],
      ["The bed layout", "A first look on a small screen"]) }),
    { id: "stall-1", name: "Fixing the photo upload", claudeName: "afc-stall-fixing-the-photo-upload-4c1a",
      kind: "stall", project: null, state: "saving", startedAt: ago(130), lastAt: ago(6),
      url: "https://claude.ai/code/made-up-stall-1", handoff: notes(6,
        "Large photos now upload; small ones still turn sideways.", ["Large photos"], ["Turning small photos"], []) },
    manager(0, { state: "done", startedAt: ago(2_100), lastAt: ago(1_700), handoff: notes(1_700,
      "Sign-in works and is documented.", ["Sign-in", "Its short guide"], [], []) }, "manager-old"),
    { id: "review-1", name: "Last month's usage review", claudeName: "afc-review", kind: "review", project: null,
      state: "done", startedAt: ago(4_400), lastAt: ago(4_350), url: "https://claude.ai/code/made-up-review-1",
      handoff: null },
  ];
  return { load: "ok", sessions: state === "idle" ? sessions.filter((session) => session.state === "done")
    : state === "nolink" ? sessions.map((session) => session.kind === "review" ? session : { ...session, url: null })
    : state === "nonotes" ? sessions.map((session) => ({ ...session, handoff: null }))
    : sessions };
}

export function SessionsDemo(props: { readonly state: SessionDemoState; readonly now: string;
  readonly timeZone: string; readonly projects: readonly SessionProject[] }) {
  const [again, setAgain] = useState(false);
  return h(SessionsPage, {
    data: sessionsSample(again ? "normal" : props.state, props.now, props.projects),
    actions: { reload: () => setAgain(true) },
    clock: { now: props.now, timeZone: props.timeZone },
    role: sessionsRole(props.state),
    projects: viewerProjects(props.projects),
  });
}
