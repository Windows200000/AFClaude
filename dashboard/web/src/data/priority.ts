// Priority (docs/phase6c_plan.md §4.5, §5 S8): views/priority.ts over `priority`. Reading only: a drag or a
// highlight says that it isn't built and changes nothing (phase 7a).
import { Fragment, h, type VNode } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import type { PriorityResponse } from "../api/types.gen.ts";
import { href } from "../router.ts";
import { LoadState } from "../views/loadState.ts";
import { PriorityPage, type PriorityData } from "../views/priority.ts";
import type { ProjectInfo } from "../views/projectTypes.ts";
import type { Role } from "../views/types.ts";
import { useLoaded } from "./load.ts";
import { UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export function priorityData(read: PriorityResponse, role: Role): PriorityData {
  // the list draws a project's name and colour; what else a project's page knows is not read here
  const projects = read.projects.map((project): ProjectInfo => ({ id: String(project.id), name: project.name,
    color: project.color, highlighted: project.highlighted, canWrite: false, current: false, about: "",
    activity: "idle", paused: false, builtIn: false, background: null, decisions: 0, phases: [], threads: [],
    lately: [], goals: [], reports: [], suggestions: [] }));
  const order = read.pieces.map((piece) => ({ id: piece.id, project: String(piece.project),
    phase: piece.phase_id === null ? null : { id: piece.phase_id, name: piece.phase_name ?? "" }, task: piece.task }));
  return { role, canCreate: read.can_create, projects, order, confirmed: order, marked: new Set<string>() };
}

function PriorityScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => ctx.client.api.priority(null),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  const [said, setSaid] = useState<string | null>(null);
  const line = useRef<HTMLParagraphElement>(null);
  useEffect(() => line.current?.scrollIntoView?.({ block: "nearest" }), [said]);
  if (loaded.load !== "ok") {
    return h(Fragment, null, h(LoadState, { load: loaded.load, what: "The priority list", onRetry: reload }));
  }
  const no = (): false => {
    setSaid(UNBUILT);
    return false;
  };
  return h(Fragment, null, [
    said === null ? null : h("p", { key: "said", ref: line, className: "unbuilt", role: "status" }, said),
    h(PriorityPage, { key: "priority", data: priorityData(loaded.value, ctx.role),
      link: (to: string | null) => ctx.link(to === null ? href("queue") : `${href("queue")}/${to}`),
      actions: { reorder: no, mark: no } }),
  ]);
}

export const screen: Screen | null = PriorityScreen;
