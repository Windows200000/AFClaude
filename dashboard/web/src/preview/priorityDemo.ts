// The Priority page over made-up data: the preview's projects, one of them split, and in one state some of
// them marked. It reorders and marks its own copy in memory.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { LinkProps } from "../views/projects.ts";
import { leavesOf, moved, takenFrom, withProjects, type Leaf, type Opened } from "../views/priorityModel.ts";
import { PriorityPage, type PriorityData } from "../views/priority.ts";
import type { ProjectInfo } from "../views/projectTypes.ts";
import { projectSample } from "./projectSamples.ts";

export const PRIORITY_STATES = [
  { id: "normal", label: "A normal day" },
  { id: "marked", label: "Some marked" },
  { id: "reordered", label: "Order changed" },
  { id: "empty", label: "Empty" },
  { id: "viewer", label: "Read-only viewer" },
] as const;

export type PriorityState = (typeof PRIORITY_STATES)[number]["id"];

const SHOWN = ["garden", "recipes", "bikes", "trips", "photos", "links"];

/** Garden planner's later phases wait behind the recipes (D-490): the list has it in two parts. */
function sampleOrder(projects: readonly ProjectInfo[]): readonly Leaf[] {
  const order = withProjects([], projects);
  const garden = order.filter((leaf) => leaf.project === "garden");
  const split = garden.findIndex((leaf) => leaf.phase?.name === "Printing");
  const recipes = leavesOf(projects.find((project) => project.id === "recipes")!);
  const at = order.findIndex((leaf) => leaf.id === recipes[0]!.id);
  return moved(order, takenFrom(order, split), at + recipes.length);
}

export function prioritySample(state: PriorityState): PriorityData {
  const all = projectSample("typical").projects;
  const projects = state === "empty" ? [] : SHOWN.map((id) => all.find((project) => project.id === id)!);
  const confirmed = state === "empty" ? [] : sampleOrder(projects);
  // the recipes' last piece dragged above their first
  const recipes = confirmed.filter((leaf) => leaf.project === "recipes");
  const order = state !== "reordered" ? confirmed : moved(confirmed, takenFrom(confirmed,
    confirmed.indexOf(recipes.at(-1)!)), confirmed.indexOf(recipes[0]!));
  return { role: state === "viewer" ? "viewer" : "owner", projects, confirmed,
    order,
    marked: new Set(state === "marked" || state === "viewer" ? ["garden", "recipes", "photos"] : []) };
}

export function PriorityDemo(props: { readonly state: PriorityState; readonly colors: (projects:
  readonly ProjectInfo[]) => readonly ProjectInfo[]; readonly link: (to: string | null) => LinkProps;
  readonly opened?: Opened;
  /** The marks the whole preview shows: the normal day starts with them, and every change goes back. */
  readonly marked?: ReadonlySet<string>; readonly onMarks?: (marked: ReadonlySet<string>) => void }) {
  const [data, setData] = useState(() => {
    const made = prioritySample(props.state);
    return props.state === "normal" && props.marked !== undefined ? { ...made, marked: props.marked } : made;
  });
  useEffect(() => {
    if (props.state !== "empty") props.onMarks?.(data.marked);
  }, [data.marked]);
  return h(PriorityPage, {
    data: { ...data, projects: props.colors(data.projects) },
    link: props.link,
    ...(props.opened === undefined ? {} : { opened: props.opened }),
    actions: {
      reorder: (order) => setData((now) => ({ ...now, order })),
      mark: (project, on) => setData((now) => {
        const marked = new Set(now.marked);
        if (on) marked.add(project);
        else marked.delete(project);
        return { ...now, marked };
      }),
    },
  });
}
