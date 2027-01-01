// The History page over made-up data.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { HistoryPage, type HistoryData } from "../views/history.ts";
import type { Actor, Change, HistoryProject, Undo } from "../views/historyModel.ts";
import type { Role } from "../views/types.ts";

export const HISTORY_STATES = [
  { id: "normal", label: "a usual week" },
  { id: "empty", label: "nothing yet" },
  { id: "nothing", label: "nothing found" },
  { id: "undofail", label: "undo failed" },
  { id: "since", label: "changed again since" },
  { id: "viewer", label: "as a viewer of one project" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
] as const;
export type HistoryDemoState = typeof HISTORY_STATES[number]["id"];

export function historyRole(state: HistoryDemoState): Role {
  return state === "viewer" ? "viewer" : "owner";
}

/** How long the made-up server takes. */
const WAIT_MS = 1200;

const YOU: Actor = { kind: "person", name: "You" };
const SAM: Actor = { kind: "person", name: "Sam" };
const APP: Actor = { kind: "app", name: "AFClaude" };

function sampleChanges(now: string, projects: readonly HistoryProject[], older: boolean): Change[] {
  const ago = (hours: number): string => new Date(Date.parse(now) - hours * 3_600_000).toISOString();
  const project = (at: number): HistoryProject => {
    const { id, name, color, highlighted } = projects[at % projects.length]!;
    return { id, name, color, highlighted: highlighted === true };
  };
  const manager = (at: number): Actor => ({ kind: "chat", name: `${project(at).name} task-manager` });
  const change = (id: string, hours: number, actor: Actor, own: number | null, say: string,
    before: string, after: string, undo: Undo): Change => ({ id, at: ago(hours), actor,
    project: own === null ? null : project(own), say, detail: { kind: "values", before, after }, undo,
    undone: null, since: null });
  const back = (does: string): Undo => ({ can: true, does });
  const no = (why: string): Undo => ({ can: false, why });
  const changes: Change[] = [
    change("stop-at", 0.4, YOU, null, "Stop at changed from 95% to 98%", "95%", "98%",
      back("Stop at goes back from 98% to 95%.")),
    change("finish", 1.2, manager(0), 0, "The task “Add and edit plants” was finished", "In progress", "Done",
      no("A finished task is reopened on its project's page.")),
    change("priority", 3, SAM, 1, "The priority of “Shopping list” was raised to high", "Medium", "High",
      back("The priority goes back to medium.")),
    { ...change("token", 5, YOU, null, "The token of the server Claude chats use was replaced", "", "",
      no("A replaced token no longer works, so it can't come back.")), detail: { kind: "secret" } },
    change("sorted", 8, APP, 1, "A message was kept for the next run", "Unsorted", "Next run",
      no("The message is already being worked on.")),
    { ...change("hours", 26, SAM, null, "Hours on weekdays changed to 23:00 till 07:00", "22:00 to 07:00",
      "23:00 to 07:00", back("Weekday hours go back to 22:00 till 07:00.")),
    undone: { by: "You", at: ago(20) } },
    change("break", 26.2, SAM, null, "A break at night was added", "No break", "02:00 to 03:00",
      back("The break is removed again.")),
    change("stop-early", 26.5, SAM, null, "Stop at changed from 90% to 95%", "90%", "95%",
      no("It was changed again since.")),
    change("decision", 30, manager(1), 1, "A decision was added: recipes are shown in metric units", "None",
      "Recipes are shown in metric units", no("Decisions are changed on the Decisions page.")),
    change("prompt", 74, YOU, null, "The text AFClaude starts a run with was changed", "Standard text",
      "Your own text", back("The standard text is used again.")),
    change("project", 80, SAM, 0, "The project was renamed", "Balcony", project(0).name,
      back("The project is called Balcony again.")),
  ];
  if (older) {
    changes.push(
      change("old-added", 220, YOU, 1, "The project was added", "None", project(1).name,
        no("A project is deleted on its own page.")),
      change("old-rule", 230, YOU, null, "A rule for stopped chats was added", "No rule", "Always continue",
        back("The rule is removed again.")));
  }
  return changes;
}

/** How long the made-up person who isn't an owner has had their project. */
const MINE_FOR_MS = 48 * 3_600_000;

/** The made-up server's answer (dashboard/pages/history.py, D-620): an owner gets everything, anyone else only the
 *  changes of the projects they can read, made since they can read them, so nothing about another project, a global
 *  setting or another person; a viewer is told they can't take one back. */
function answered(changes: Change[], role: Role, mine: readonly string[], now: string): Change[] {
  if (role === "owner") return changes;
  const own = changes.filter((change) => change.project !== null && mine.includes(change.project.id)
    && Date.parse(change.at) >= Date.parse(now) - MINE_FOR_MS);
  return role === "viewer"
    ? own.map((change) => ({ ...change, undo: { can: false, why: "Your role only reads here." } }))
    : own;
}

export function historySample(state: HistoryDemoState, now: string,
  projects: readonly HistoryProject[], older = false): HistoryData {
  if (state === "loading" || state === "failed") return { load: state };
  const role = historyRole(state);
  const mine = projects.slice(0, 1).map((project) => project.id);
  // "Show older" only when the answer has something older
  const more = !older && answered(sampleChanges(now, projects, true), role, mine, now)
    .some((change) => change.id.startsWith("old-"));
  const base = { load: "ok", older: more, fetching: false, undoing: {} } as const;
  if (state === "empty") return { ...base, older: false, changes: [] };
  let changes = sampleChanges(now, projects, older);
  if (state === "since") {
    changes = changes.map((change) => change.id !== "stop-at" ? change : { ...change,
      since: { value: "90%", by: "Sam", at: new Date(Date.parse(now) - 600_000).toISOString() } });
  }
  changes = answered(changes, role, mine, now);
  return { ...base, changes, undoing: state !== "undofail" ? {}
    : { "stop-at": { state: "failed", why: "The server did not answer." } } };
}

/** An undo that worked: the change says so, and the undo is a change of its own at the top. */
export function undone(changes: readonly Change[], id: string, now: string): Change[] {
  const found = changes.find((change) => change.id === id);
  if (found === undefined || !found.undo.can) return [...changes];
  const { detail } = found;
  const own: Change = { ...found, id: `undo-${id}`, at: now, actor: YOU, say: `Undone: ${found.say}`,
    detail: detail.kind !== "values" ? detail
      : { kind: "values", before: found.since?.value ?? detail.after, after: detail.before },
    undo: { can: false, why: "Make the change again where it is set." }, undone: null, since: null };
  return [own, ...changes.map((change) => change.id === id ? { ...change, since: null,
    undone: { by: "You", at: now } } : change)];
}

export function HistoryDemo(props: { readonly state: HistoryDemoState; readonly now: string;
  readonly timeZone: string; readonly projects: readonly HistoryProject[] }) {
  const { state, now, projects } = props;
  const [data, setData] = useState(() => historySample(state, now, projects));
  const [waiting, setWaiting] = useState<{ readonly id: string } | "older" | null>(null);
  useEffect(() => {
    if (waiting === null) return undefined;
    const timer = setTimeout(() => {
      setWaiting(null);
      setData((current) => {
        if (current.load !== "ok") return current;
        if (waiting === "older") {
          const all = historySample(state, now, projects, true);
          const extra = all.load === "ok" ? all.changes.filter((change) => change.id.startsWith("old-")) : [];
          return { ...current, older: false, fetching: false, changes: [...current.changes, ...extra] };
        }
        const { [waiting.id]: _, ...rest } = current.undoing;
        return state === "undofail"
          ? { ...current, undoing: { ...rest, [waiting.id]: { state: "failed", why: "The server did not answer." } } }
          : { ...current, undoing: rest, changes: undone(current.changes, waiting.id, now) };
      });
    }, WAIT_MS);
    return () => clearTimeout(timer);
  }, [waiting]);
  return h(HistoryPage, {
    data,
    actions: {
      reload: () => setData(historySample("normal", now, projects)),
      older: () => {
        setData((current) => current.load === "ok" ? { ...current, fetching: true } : current);
        setWaiting("older");
      },
      undo: (id) => {
        setData((current) => current.load !== "ok" ? current
          : { ...current, undoing: { ...current.undoing, [id]: { state: "running" } } });
        setWaiting({ id });
      },
    },
    clock: { now, timeZone: props.timeZone },
    search: state === "nothing" ? "lighthouse" : "",
  });
}
