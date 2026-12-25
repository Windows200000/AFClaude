// The priority list (D-502 to D-505) as plain data: one flat list of the smallest pieces of work, top first.
// What looks like a project, a phase or a task is only a stretch of it, so that splitting and gluing need no
// bookkeeping: a "run" is one project's pieces that lie directly after each other. Repeating projects are not
// in the list; they go before it whenever they are due. Marks (D-503) never change the list: what runs first
// is worked out from it.
import type { ProjectInfo } from "./projectTypes.ts";

/** The smallest piece: a task, or a phase or whole project that has none. */
export interface Leaf {
  readonly id: string;
  readonly project: string;
  readonly phase: { readonly id: string; readonly name: string } | null;
  readonly task: string | null;
}

export interface Stretch {
  readonly start: number;
  /** One past the last. */
  readonly end: number;
}

export interface Run extends Stretch {
  readonly project: string;
}

export type RowKind = "run" | "phase" | "task";

/** A line of the list as shown; `start` and `end` are the pieces it stands for. */
export interface Row extends Stretch {
  /** Stays the same across moves: its kind and its first piece. */
  readonly key: string;
  readonly kind: RowKind;
  readonly project: string;
  readonly open: boolean;
  /** Only a project or a phase with something under it can be opened. */
  readonly expandable: boolean;
}

/** Ids of pieces: a run or a phase is open if any piece of it is here, so a split leaves both parts open. */
export interface Opened {
  readonly runs: ReadonlySet<string>;
  readonly phases: ReadonlySet<string>;
}

export const NOTHING_OPEN: Opened = { runs: new Set(), phases: new Set() };

function stretches<T>(items: readonly T[], of: (item: T) => string, from = 0): readonly Stretch[] {
  const found: { start: number; end: number }[] = [];
  items.forEach((item, at) => {
    const last = found.at(-1);
    if (last !== undefined && of(items[at - 1]!) === of(item)) last.end = from + at + 1;
    else found.push({ start: from + at, end: from + at + 1 });
  });
  return found;
}

export function runsOf(leaves: readonly Leaf[]): readonly Run[] {
  return stretches(leaves, (leaf) => leaf.project).map((at) => ({ ...at, project: leaves[at.start]!.project }));
}

/** The phases inside a stretch of one project. */
export function phasesOf(leaves: readonly Leaf[], run: Stretch): readonly Stretch[] {
  return stretches(leaves.slice(run.start, run.end), (leaf) => leaf.phase?.id ?? "", run.start);
}

const anyIn = (leaves: readonly Leaf[], at: Stretch, set: ReadonlySet<string>): boolean =>
  leaves.slice(at.start, at.end).some((leaf) => set.has(leaf.id));

export function rowsOf(leaves: readonly Leaf[], opened: Opened): readonly Row[] {
  const rows: Row[] = [];
  const add = (kind: RowKind, at: Stretch, expandable: boolean, open: boolean): void => {
    rows.push({ key: `${kind}:${leaves[at.start]!.id}`, kind, start: at.start, end: at.end,
      project: leaves[at.start]!.project, open, expandable });
  };
  for (const run of runsOf(leaves)) {
    const expandable = leaves.slice(run.start, run.end).some((leaf) => leaf.phase !== null);
    const open = expandable && anyIn(leaves, run, opened.runs);
    add("run", run, expandable, open);
    if (!open) continue;
    for (const phase of phasesOf(leaves, run)) {
      const tasks = leaves.slice(phase.start, phase.end).some((leaf) => leaf.task !== null);
      const unfolded = tasks && anyIn(leaves, phase, opened.phases);
      add("phase", phase, tasks, unfolded);
      if (!unfolded) continue;
      for (let at = phase.start; at < phase.end; at++) add("task", { start: at, end: at + 1 }, false, false);
    }
  }
  return rows;
}

/** Opens a row that is closed, closes an open one. */
export function toggle(leaves: readonly Leaf[], opened: Opened, row: Row): Opened {
  if (!row.expandable) return opened;
  const which = row.kind === "run" ? "runs" : "phases";
  const next = new Set(opened[which]);
  for (const leaf of leaves.slice(row.start, row.end)) {
    if (row.open) next.delete(leaf.id);
    else next.add(leaf.id);
  }
  return { ...opened, [which]: next };
}

/** What a drag of the row that starts at `start` takes along: it and everything of the same project directly
 * below it (D-504). */
export function takenFrom(leaves: readonly Leaf[], start: number): Stretch {
  const project = leaves[start]!.project;
  let end = start + 1;
  while (end < leaves.length && leaves[end]!.project === project) end++;
  return { start, end };
}

/** The list with `taken` put before what is now at `to` (the length: at the end). A place inside what is
 * taken, or right after it, changes nothing. */
export function moved(leaves: readonly Leaf[], taken: Stretch, to: number): readonly Leaf[] {
  if (to >= taken.start && to <= taken.end) return leaves;
  const block = leaves.slice(taken.start, taken.end);
  const rest = [...leaves.slice(0, taken.start), ...leaves.slice(taken.end)];
  rest.splice(to < taken.start ? to : to - block.length, 0, ...block);
  return rest;
}

/** The places the shown rows leave to put `taken`, as indices into the list; its own place counts once. */
export function places(leaves: readonly Leaf[], rows: readonly Row[], taken: Stretch): readonly number[] {
  const starts = new Set([...rows.map((row) => row.start), leaves.length]);
  return [...starts].filter((at) => at <= taken.start || at > taken.end).sort((a, b) => a - b);
}

/** One place up (-1) or down (1), or to the top or the bottom; null where there is nowhere to go. */
export function stepped(at: readonly number[], taken: Stretch, way: -1 | 1 | "top" | "bottom"): number | null {
  const above = at.filter((place) => place < taken.start);
  const below = at.filter((place) => place > taken.end);
  const found = way === -1 ? above.at(-1) : way === "top" ? above[0] : way === 1 ? below[0] : below.at(-1);
  return found ?? null;
}

/** What waits in one project: every open piece of its plan, or the project itself where there is none. */
export function leavesOf(project: ProjectInfo): readonly Leaf[] {
  const found: Leaf[] = [];
  for (const phase of project.phases) {
    if (phase.state === "done") continue;
    const at = { id: phase.id, name: phase.name };
    const tasks = phase.subtasks.filter((task) => task.state !== "done");
    if (tasks.length === 0) found.push({ id: `${project.id}/${phase.id}`, project: project.id, phase: at, task: null });
    for (const task of tasks) {
      found.push({ id: `${project.id}/${task.id}`, project: project.id, phase: at, task: task.title });
    }
  }
  return found.length === 0 ? [{ id: `${project.id}/all`, project: project.id, phase: null, task: null }] : found;
}

/** The list as the projects are now: what is gone drops out, what is new goes to the bottom (D-504). */
export function withProjects(order: readonly Leaf[], projects: readonly ProjectInfo[]): readonly Leaf[] {
  const listed = projects.filter((project) => project.background === null);
  const ids = new Set(listed.map((project) => project.id));
  const kept = order.filter((leaf) => ids.has(leaf.project));
  const there = new Set(kept.map((leaf) => leaf.project));
  return [...kept, ...listed.filter((project) => !there.has(project.id)).flatMap(leavesOf)];
}

/** The projects whose own pieces stand in another order among themselves than the task-manager last
 * confirmed (D-535), in the order of the list. Other projects moving between them, and pieces that are new or
 * gone, change nothing. */
export function reorderedInside(confirmed: readonly Leaf[], order: readonly Leaf[]): readonly string[] {
  const rank = new Map(confirmed.map((leaf, at) => [leaf.id, at]));
  const last = new Map<string, number>();
  const found = new Set<string>();
  for (const leaf of order) {
    const at = rank.get(leaf.id);
    if (at === undefined) continue;
    if (at < (last.get(leaf.project) ?? -1)) found.add(leaf.project);
    last.set(leaf.project, at);
  }
  return [...found];
}

export interface RunsFirst {
  /** Marked repeating projects: first, all at the same time. */
  readonly together: readonly string[];
  /** Then the marked projects' pieces in the list's order, parts and interleaving kept. */
  readonly leaves: readonly Leaf[];
}

/** What the marks put on top (D-503, D-505). */
export function runsFirst(order: readonly Leaf[], repeating: readonly string[], marked: ReadonlySet<string>):
  RunsFirst {
  return { together: repeating.filter((id) => marked.has(id)),
    leaves: order.filter((leaf) => marked.has(leaf.project)) };
}

/** A project's part in words: the phases it holds, by name. */
export function partWords(leaves: readonly Leaf[], run: Stretch): string {
  const names = [...new Set(phasesOf(leaves, run).map((at) => leaves[at.start]!.phase?.name)
    .filter((name) => name !== undefined))];
  if (names.length === 0) return "No plan yet";
  return names.length <= 2 ? names.join(", ") : `${names[0]} to ${names.at(-1)}`;
}

/** A shown row as measured, from the top of the page. */
export interface Measured {
  readonly start: number;
  readonly top: number;
  readonly height: number;
}

export interface Landing {
  /** The place the taken rows would go. */
  readonly to: number;
  /** Where the gap for them opens, and how high it is. */
  readonly top: number;
  readonly height: number;
  /** How far each row that is not taken moves to open it, in the rows' order (0 for the taken ones). */
  readonly shifts: readonly number[];
}

/** Where the taken rows land when their top edge is dragged to `top`: the place whose gap is nearest. Rows
 * keep their measured places; opening the gap only moves those between the old place and the new one. */
export function landing(rows: readonly Measured[], taken: Stretch, at: readonly number[], top: number): Landing {
  const inside = (row: Measured): boolean => row.start >= taken.start && row.start < taken.end;
  const block = rows.filter(inside);
  const first = block[0]!;
  const bottom = block.at(-1)!.top + block.at(-1)!.height;
  const after = rows.find((row) => row.start >= taken.end);
  const end = rows.at(-1)!.top + rows.at(-1)!.height;
  // what the block takes of the page, its margin included
  const whole = after === undefined ? bottom - first.top : after.top - first.top;
  const gapTop = (place: number): number => {
    if (place === taken.start) return first.top;
    const row = rows.find((item) => item.start >= place && !inside(item));
    if (row === undefined) return end - whole + (after === undefined ? 0 : whole - (bottom - first.top));
    return place < taken.start ? row.top : row.top - whole;
  };
  let to = taken.start;
  for (const place of at) if (Math.abs(gapTop(place) - top) < Math.abs(gapTop(to) - top)) to = place;
  return { to, top: gapTop(to), height: bottom - first.top,
    shifts: rows.map((row) => inside(row) ? 0 : row.start < taken.start && row.start >= to ? whole
      : row.start >= taken.end && row.start < to ? -whole : 0) };
}
