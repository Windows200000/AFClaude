// The Priority page (D-502 to D-505): one list of what is worked on, top first, each project's stretch a solid
// area of its colour. Arrows open its phases and their tasks; anything is dragged by its grip, or moved with
// the arrow keys, and takes what of the same project lies directly below. Marked projects are shown on top and
// run first; the list itself never changes by that. The logic is priorityModel.ts.
import { h } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Icon } from "../components/icons.ts";
import { MARKED_HOST, Splatter } from "../components/marked.ts";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say } from "../glossary.ts";
import { leaving, motionLevel } from "../motion.ts";
import { note } from "./explain.ts";
import { themed } from "./parts.ts";
import { landing, moved, NOTHING_OPEN, partWords, places, reorderedInside, rowsOf, runsFirst, runsOf, stepped, takenFrom,
  toggle, type Leaf, type Measured, type Opened, type Row, type Stretch } from "./priorityModel.ts";
import { NEW_PATH, type LinkProps } from "./projects.ts";
import type { ProjectInfo } from "./projectTypes.ts";
import type { Role } from "./types.ts";

export interface PriorityData {
  readonly role: Role;
  /** The New project button (D-732); left out: by the role. */
  readonly canCreate?: boolean;
  readonly projects: readonly ProjectInfo[];
  /** The list, top first; only projects that don't repeat. */
  readonly order: readonly Leaf[];
  /** Ids of the marked projects. */
  readonly marked: ReadonlySet<string>;
  /** The list as the task-managers last saw it: where a project's own order differs, its plan waits for them
   * (D-535). */
  readonly confirmed: readonly Leaf[];
}

export interface PriorityActions {
  /** false: nothing was changed, so the page says nothing of a change. */
  reorder(order: readonly Leaf[]): void | false;
  mark(project: string, on: boolean): void | false;
}

export interface PriorityProps {
  readonly data: PriorityData;
  readonly actions: PriorityActions;
  /** A link back to the Projects page, and to the form of a new project (`NEW_PATH`). */
  readonly link: (to: string | null) => LinkProps;
  /** Rows open at the start (tests, the preview). */
  readonly opened?: Opened;
}

/** How close to the window's edge a drag scrolls the page, and how fast at the very edge (px a frame). */
const EDGE = 90;
const SPEED = 14;
/** A pointer that moved less than this is a press, not a drag. */
const DRAG_PX = 4;

interface Drag {
  readonly key: string;
  readonly taken: Stretch;
  readonly pointer: number;
  readonly rows: readonly Measured[];
  readonly keys: readonly string[];
  readonly places: readonly number[];
  /** Where the pointer began, and where the taken block's top was, from the top of the page. */
  readonly from: number;
  readonly top: number;
  readonly dy: number;
  readonly moved: boolean;
}

interface Undo {
  readonly before: readonly Leaf[];
  readonly words: string;
}

const inside = (start: number, taken: Stretch): boolean => start >= taken.start && start < taken.end;

/** Where each element with `data-key` under `root` is, from the top of the page. */
function measure(root: Element | null): Map<string, number> {
  const found = new Map<string, number>();
  for (const element of root?.querySelectorAll?.("[data-key]") ?? []) {
    found.set(element.getAttribute("data-key") ?? "", element.getBoundingClientRect().top + window.scrollY);
  }
  return found;
}

/** After a redraw, what was elsewhere slides from there, and what is new fades in: nothing jumps. */
function glide(root: Element | null, before: ReadonlyMap<string, number>): void {
  const level = motionLevel();
  if (level === "off") return;
  for (const element of root?.querySelectorAll?.("[data-key]") ?? []) {
    const was = before.get(element.getAttribute("data-key") ?? "");
    if (was === undefined) {
      (element as HTMLElement).animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: 200 });
      continue;
    }
    const by = was - (element.getBoundingClientRect().top + window.scrollY);
    if (Math.abs(by) < 1) continue;
    (element as HTMLElement).animate?.([{ transform: `translateY(${by}px)` }, { transform: "none" }],
      { duration: level === "vivid" ? 320 : 200, easing: level === "vivid" ? "cubic-bezier(.25,1.3,.5,1)" : "ease" });
  }
}

const count = (n: number, what: string): string => `${n} ${what}${n === 1 ? "" : "s"}`;

/** Closes the explanation that stands open (a hover over the grip), as the Escape key does: it would cover
 * the list being dragged. */
function hush(from: EventTarget | null): void {
  if (typeof KeyboardEvent === "function") {
    from?.dispatchEvent?.(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  }
}

/** A row's name, and the small line with it. */
function words(row: Row, leaves: readonly Leaf[], project: ProjectInfo): { readonly name: string;
  readonly sub: string | null } {
  const leaf = leaves[row.start]!;
  if (row.kind === "task") return { name: leaf.task!, sub: null };
  if (row.kind === "phase") {
    const tasks = leaves.slice(row.start, row.end).filter((item) => item.task !== null).length;
    return { name: leaf.phase?.name ?? project.name, sub: tasks === 0 ? null : count(tasks, "task") };
  }
  const own = runsOf(leaves).filter((run) => run.project === row.project);
  const part = own.findIndex((run) => run.start === row.start);
  const run = takenFrom(leaves, row.start);
  return { name: project.name,
    sub: `${own.length > 1 ? `Part ${part + 1} of ${own.length} · ` : ""}${partWords(leaves, run)}` };
}

function MarkButton(props: { readonly project: ProjectInfo; readonly on: boolean;
  readonly onPress: (event: Event) => void }) {
  const { project, on } = props;
  return h(Tooltip, {
    text: on ? say`Ends the ${kw("highlight", "highlight")} of ${project.name}. It goes back to exactly its place in the list.`
      : say`${kw("highlight", "Highlights")} ${project.name}, so you get it first. Its place in your list stays.`,
    control: true,
    className: "pr-mark-wrap",
    children: h("button", {
      type: "button",
      className: "pr-icon pr-mark flow",
      "aria-pressed": on ? "true" : "false",
      "aria-label": `Highlight ${project.name}`,
      onClick: props.onPress,
    }, h(Icon, { name: "drop" })),
  });
}

/** The marked, on top: the repeating ones together, then the others in the list's order. */
function Now(props: { readonly data: PriorityData; readonly may: boolean; readonly fresh: string | null;
  readonly of: (id: string) => ProjectInfo; readonly onMark: (id: string, on: boolean, event: Event) => void }) {
  const { data, of } = props;
  const first = runsFirst(data.order, data.projects.filter((project) => project.background !== null)
    .map((project) => project.id), data.marked);
  if (first.together.length === 0 && first.leaves.length === 0) return null;
  const card = (project: ProjectInfo, key: string, part: number, sub: string | null) => h("li", { key,
    "data-key": `now:${key}`, "data-part": "", ...themed(`pr-card ${MARKED_HOST}`, project) }, [
    h(Splatter, { on: true, seed: `${project.name} ${part}`, fresh: props.fresh === project.id }),
    note("span", say`${project.name} is ${kw("highlight", "highlighted")}, so you get it first.`, { className: "pr-words" },
      [h("span", { className: "pr-name" }, project.name),
        sub === null ? null : h("span", { className: "pr-sub" }, sub)]),
    props.may ? h(MarkButton, { project, on: true, onPress: (event) => props.onMark(project.id, false, event) })
      : null,
  ]);
  return h("section", { className: "pr-now" }, [
    h("h2", null, h(Tooltip, {
      text: say`What you ${kw("highlight", "highlighted")}, so you get it first. Only for now: end the highlights and the list is as before.`,
      children: "First, for now",
    })),
    first.together.length === 0 ? null : h("ul", { className: "pr-together", "data-many": String(first.together.length) },
      first.together.map((id) => card(of(id), id, 0, first.together.length > 1 ? "At the same time" : "Repeating"))),
    h("ol", { className: "pr-next" }, runsOf(first.leaves).map((run, index, all) => card(of(run.project),
      first.leaves[run.start]!.id, all.slice(0, index).filter((other) => other.project === run.project).length,
      partWords(first.leaves, run)))),
  ]);
}

/** On top: whose own order was changed, one area each in its colour (D-535). It stays in sight while the list
 * scrolls under it. */
function Waiting(props: { readonly projects: readonly ProjectInfo[]; readonly marked: ReadonlySet<string> }) {
  return h("div", { className: "pr-wait", role: "status" }, props.projects.map((project) => h("div",
    { key: project.id, "data-wait": project.id,
      ...themed(`pr-wait-one${props.marked.has(project.id) ? ` ${MARKED_HOST}` : ""}`, project) }, [
    props.marked.has(project.id) ? h(Splatter, { key: "mark", on: true, seed: project.name }) : null,
    note("p",
      say`A ${kw("taskManager", "task-manager")} looks after the plan of one project. It is told at its next start.`,
      {}, [h("strong", null, `${project.name}: order changed`),
        h("span", null, "Its task-manager rearranges the plan at its next window.")])])));
}

export function PriorityPage(props: PriorityProps) {
  const { data, actions } = props;
  const may = data.role === "owner" || data.role === "manager";
  const byId = new Map(data.projects.map((project) => [project.id, project]));
  const of = (id: string): ProjectInfo => byId.get(id)!;
  const repeating = data.projects.filter((project) => project.background !== null);
  const [opened, setOpened] = useState<Opened>(props.opened ?? NOTHING_OPEN);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [undo, setUndo] = useState<Undo | null>(null);
  const [said, setSaid] = useState("");
  /** The one marked last: only its paint grows in, what was marked before just stands there. */
  const [fresh, setFresh] = useState<string | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  const before = useRef<ReadonlyMap<string, number> | null>(null);
  const focus = useRef<string | null>(null);
  const live = useRef<{ drag: Drag | null; y: number; frame: number }>({ drag: null, y: 0, frame: 0 });
  const leaves = data.order;
  const rows = rowsOf(leaves, opened);
  const waiting = reorderedInside(data.confirmed, leaves);
  /** How high the area on top was before this draw: the list is scrolled by what it grew, so that what was
   * just dropped stays where the finger left it. */
  const top = useRef<number | null>(null);

  const keep = (): void => {
    before.current = measure(root.current);
  };
  useLayoutEffect(() => {
    const area = root.current?.querySelector?.<HTMLElement>(".pr-wait") ?? null;
    // with the space the column leaves under it
    const height = area === null ? 0 : area.offsetHeight + (parseFloat(getComputedStyle(root.current!).rowGap) || 0);
    const grown = top.current === null ? 0 : height - top.current;
    top.current = height;
    if (before.current !== null) {
      if (grown !== 0 && typeof window !== "undefined") {
        const was = window.scrollY;
        window.scrollBy(0, grown);
        const by = window.scrollY - was;
        before.current = new Map([...before.current].map(([key, at]) => [key, at + by]));
      }
      glide(root.current, before.current);
      before.current = null;
    }
    if (focus.current !== null) {
      root.current?.querySelector<HTMLElement>(`[data-key="${focus.current}"] .pr-grip`)?.focus();
      focus.current = null;
    }
  });
  useEffect(() => () => cancelAnimationFrame(live.current.frame), []);

  /** Where the row with the first piece of what was moved is now, for the words and the focus. */
  const reorder = (row: Row, taken: Stretch, to: number): void => {
    const next = moved(leaves, taken, to);
    if (next === leaves || actions.reorder(next) === false) return;
    const first = leaves[taken.start]!;
    const at = next.indexOf(first);
    const after = rowsOf(next, opened);
    const around = after.filter((item) => item.start <= at && at < item.end);
    const found = around.filter((item) => item.kind === row.kind).at(-1) ?? around.at(-1)!;
    const runs = runsOf(next);
    const run = runs.findIndex((item) => item.start <= at && at < item.end);
    const name = words(row, leaves, of(row.project)).name;
    const whose = row.kind === "run" ? name : `${name} of ${of(row.project).name}`;
    const glued = runs.length < runsOf(leaves).length;
    const where = run === 0 ? "to the top" : `below ${of(runs[run - 1]!.project).name}`;
    const told = at > 0 && next[at - 1]!.project === row.project ? `${whose} moved up within ${of(row.project).name}`
      : `${whose} moved ${where}${glued ? ", parts joined" : ""}`;
    setSaid(`${told}. Place ${run + 1} of ${runs.length}.`);
    setUndo({ before: leaves, words: `${whose} moved` });
    focus.current = found.key;
    settle(next);
  };

  /** The areas on top that `next` takes away flow out where they stand. */
  const settle = (next: readonly Leaf[]): void => {
    const still = new Set(reorderedInside(data.confirmed, next));
    for (const id of waiting.filter((project) => !still.has(project))) {
      leaving(root.current?.querySelector?.(`[data-wait="${id}"]`) ?? null);
    }
  };

  const stop = (): void => {
    cancelAnimationFrame(live.current.frame);
    live.current.drag = null;
    setDrag(null);
  };
  const follow = (): void => {
    const now = live.current.drag;
    if (now === null) return;
    const dy = live.current.y + window.scrollY - now.from;
    const next = { ...now, dy, moved: now.moved || Math.abs(dy) >= DRAG_PX };
    live.current.drag = next;
    setDrag(next);
  };
  /** Near the window's edges the page goes along, faster the nearer. */
  const scroll = (): void => {
    const now = live.current.drag;
    if (now === null) return;
    const { y } = live.current;
    const speed = y < EDGE ? -SPEED * (EDGE - y) / EDGE
      : y > window.innerHeight - EDGE ? SPEED * (y - window.innerHeight + EDGE) / EDGE : 0;
    if (now.moved && speed !== 0) {
      const at = window.scrollY;
      window.scrollBy(0, speed);
      if (window.scrollY !== at) follow();
    }
    live.current.frame = requestAnimationFrame(scroll);
  };
  const grab = (row: Row) => (event: PointerEvent): void => {
    if (event.button > 0 || live.current.drag !== null) return;
    const items = [...root.current?.querySelectorAll<HTMLElement>(".pr-list > [data-key]") ?? []];
    if (items.length !== rows.length) return;
    event.preventDefault();
    hush(event.currentTarget);
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    (event.currentTarget as HTMLElement).focus?.({ preventScroll: true });
    const measured = items.map((item, index): Measured => {
      const rect = item.getBoundingClientRect();
      return { start: rows[index]!.start, top: rect.top + window.scrollY, height: rect.height };
    });
    const taken = takenFrom(leaves, row.start);
    live.current.y = event.clientY;
    live.current.drag = { key: row.key, taken, pointer: event.pointerId, rows: measured,
      keys: rows.map((item) => item.key), places: places(leaves, rows, taken),
      from: event.clientY + window.scrollY, top: measured.find((item) => inside(item.start, taken))!.top,
      dy: 0, moved: false };
    setDrag(live.current.drag);
    live.current.frame = requestAnimationFrame(scroll);
  };
  const move = (event: PointerEvent): void => {
    if (live.current.drag?.pointer !== event.pointerId) return;
    live.current.y = event.clientY;
    follow();
  };
  const drop = (row: Row) => (event: PointerEvent): void => {
    const now = live.current.drag;
    if (now?.pointer !== event.pointerId) return;
    live.current.y = event.clientY;
    const dy = event.clientY + window.scrollY - now.from;
    const land = landing(now.rows, now.taken, now.places, now.top + dy);
    hush(event.currentTarget);
    // the places on screen now, the finger's offset included: what moves glides on from there
    keep();
    stop();
    if (now.moved || Math.abs(dy) >= DRAG_PX) reorder(row, now.taken, land.to);
  };
  const key = (row: Row) => (event: KeyboardEvent): void => {
    if (event.key === "Escape") {
      stop();
      return;
    }
    const way = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : event.key === "Home" ? "top"
      : event.key === "End" ? "bottom" : null;
    if (way === null) return;
    event.preventDefault();
    const taken = takenFrom(leaves, row.start);
    const to = stepped(places(leaves, rows, taken), taken, way);
    if (to === null) {
      setSaid(way === -1 || way === "top" ? "Already as high as it goes." : "Already as low as it goes.");
      return;
    }
    keep();
    reorder(row, taken, to);
  };

  const mark = (id: string, on: boolean, event: Event): void => {
    keep();
    // the section on top comes and goes: the pressed thing stays under the finger once the page is scrolled
    const pressed = event.currentTarget as HTMLElement | null;
    const at = pressed?.getBoundingClientRect?.().top;
    if (actions.mark(id, on) === false) return;
    setFresh(on ? id : null);
    setSaid(on ? `${of(id).name} is highlighted and runs first.` : `${of(id).name} is no longer highlighted.`);
    if (pressed !== null && at !== undefined && window.scrollY > 80) {
      requestAnimationFrame(() => {
        if (pressed.isConnected) window.scrollBy(0, pressed.getBoundingClientRect().top - at);
      });
    }
  };

  // while dragging: where the gap opens, and how the rows will lie against each other after the drop
  const land = drag === null || !drag.moved ? null
    : landing(drag.rows, drag.taken, drag.places, drag.top + drag.dy);
  const order = rows.map((_, index) => index);
  if (land !== null && drag !== null) {
    const rest = order.filter((index) => !inside(rows[index]!.start, drag.taken));
    const block = order.filter((index) => inside(rows[index]!.start, drag.taken));
    const at = rest.findIndex((index) => rows[index]!.start >= land.to);
    rest.splice(at < 0 ? rest.length : at, 0, ...block);
    order.splice(0, order.length, ...rest);
  }
  const shown = new Map(order.map((index, at) => [index, {
    first: at === 0 || rows[order[at - 1]!]!.project !== rows[index]!.project,
    last: at === order.length - 1 || rows[order[at + 1]!]!.project !== rows[index]!.project,
  }]));
  const dragged = drag === null ? null : of(leaves[drag.taken.start]!.project);
  // the gap joins the project's own pieces above or below
  const glue = land !== null && drag !== null && dragged !== null && order.some((index, at) =>
    !inside(rows[index]!.start, drag.taken) && rows[index]!.project === dragged.id
    && [order[at - 1], order[at + 1]].some((next) => next !== undefined && inside(rows[next]!.start, drag.taken))
    && land.to !== drag.taken.start);

  const rowView = (row: Row, index: number) => {
    const project = of(row.project);
    const marked = data.marked.has(row.project);
    const { first, last } = shown.get(index)!;
    const { name, sub } = words(row, leaves, project);
    const taken = drag !== null && inside(row.start, drag.taken);
    const by = drag === null || !drag.moved ? 0 : taken ? drag.dy : land!.shifts[index]!;
    const item = themed(`pr-row pr-row--${row.kind}${taken ? " pr-row--taken" : ""}`, project);
    return h("li", {
      key: row.key,
      "data-key": row.key,
      "data-first": first ? "true" : "false",
      "data-last": last ? "true" : "false",
      "data-marked": marked ? "true" : "false",
      ...item,
      style: { ...item.style, ...(by === 0 ? {} : { transform: `translateY(${by}px)` }) },
    }, [
      may ? h(Tooltip, {
        text: `Drag to move ${name}. What of ${project.name} lies directly below it goes along. With the keyboard: up and down, Home and End.`,
        control: true,
        className: "pr-grip-wrap",
        children: h("button", {
          type: "button",
          className: "pr-icon pr-grip",
          "aria-label": `Move ${row.kind === "run" ? name : `${name} of ${project.name}`}`,
          "aria-roledescription": "Draggable",
          onPointerDown: grab(row),
          onPointerMove: move,
          onPointerUp: drop(row),
          onPointerCancel: stop,
          onKeyDown: key(row),
        }, h(Icon, { name: "grip" })),
      }) : null,
      row.expandable ? h(Tooltip, {
        text: row.kind === "run" ? say`Shows or hides the ${kw("phase", "phases")} in this part of ${project.name}.`
          : `Shows or hides the tasks of ${name}.`,
        control: true,
        className: "pr-open-wrap",
        children: h("button", {
          type: "button",
          className: "pr-icon pr-open",
          "aria-expanded": row.open ? "true" : "false",
          "aria-label": `${row.kind === "run" ? "Phases" : "Tasks"} of ${name}`,
          onClick: () => {
            keep();
            setOpened(toggle(leaves, opened, row));
          },
        }, h(Icon, { name: "chevron" })),
      }) : h("span", { className: "pr-icon pr-none", "aria-hidden": "true" }),
      note("span", row.kind === "run" ? `${project.name}: ${sub}. What is higher in the list is worked on first.`
        : row.kind === "phase" ? say`A ${kw("phase", "phase")} of ${project.name}. It is worked on in the place it has here.`
          : `A task of ${project.name}. It is worked on in the place it has here.`, { className: "pr-words" }, [
        h("span", { className: "pr-name" }, name),
        sub === null ? null : h("span", { className: "pr-sub" }, sub),
      ]),
      may && row.kind === "run" ? h(MarkButton, { project, on: marked,
        onPress: (event) => mark(project.id, !marked, event) }) : null,
    ]);
  };

  return h("div", { ref: root, className: `pr${drag !== null && drag.moved ? " pr--dragging" : ""}` }, [
    h("div", { className: "pr-head" }, [
      note("h1", "So the right thing comes first: AFClaude works from the top down.", {}, "Priority"),
      h(Tooltip, { text: "Back to the Projects page.", control: true,
        children: h("a", { className: "button button--quiet", ...props.link(null) }, "Projects") }),
      data.canCreate ?? may ? h(Tooltip, { text: "Gives AFClaude something new to work on. It starts at the bottom of the list.",
        control: true, children: h("a", { className: "button button--quiet", ...props.link(NEW_PATH) },
          "New project") }) : null,
    ]),
    may ? null : note("p", say`Only owners and managers change the order or ${kw("highlight", "highlight")} a project.`, { className: "pr-note" },
      "You can look, not change."),
    waiting.length === 0 ? null : h(Waiting, { key: "wait", projects: waiting.map(of), marked: data.marked }),
    h(Now, { data, may, fresh, of, onMark: mark }),
    repeating.length === 0 ? null : h("section", { className: "pr-repeating", "data-key": "repeating" }, [
      note("p", say`Repeating projects have their own times, so they are not in the list. A due one goes before the list, but after ${kw("highlight", "highlighted")} projects.`,
        { className: "pr-note" }, "Repeating ones run before the list whenever they are due."),
      h("ul", { className: "pr-chips" }, repeating.map((project) => {
        const on = data.marked.has(project.id);
        const inner = [h("span", null, project.name), may ? h(Icon, { name: "drop" }) : null];
        return h("li", { key: project.id }, h(Tooltip, {
          text: !may ? (on ? say`${project.name} repeats and is ${kw("highlight", "highlighted")}, so you get it first.` : `${project.name} repeats.`)
            : on ? say`Ends the ${kw("highlight", "highlight")} of ${project.name}: it runs at its own times again.`
              : say`${kw("highlight", "Highlights")} it, so you get it first: together with the other highlighted repeating ones.`,
          control: may,
          children: may ? h("button", { type: "button", ...themed("pr-chip", project),
            "aria-pressed": on ? "true" : "false", "aria-label": `Highlight ${project.name}`,
            onClick: (event: Event) => mark(project.id, !on, event) }, inner)
            : h("span", { ...themed("pr-chip", project), "data-marked": on ? "true" : "false" }, inner),
        }));
      })),
    ]),
    leaves.length === 0 ? h("div", { className: "pr-empty", "data-key": "empty" }, note("p",
      "A project that is new starts at the bottom of this list.", {}, "Nothing in the list yet."))
      : h("div", { className: "pr-list-wrap" }, [
        h("ol", { className: "pr-list", "aria-label": "Priority, first at the top" }, rows.map(rowView)),
        land === null ? null : h("div", { className: `pr-gap themed${glue ? " pr-gap--glue" : ""}`,
          "aria-hidden": "true", style: { ...themed("", dragged!).style,
            top: `${land.top - drag!.rows[0]!.top}px`, height: `${land.height}px` } }),
      ]),
    undo === null || drag !== null ? null : h("div", { className: "pr-undo" }, [
      note("span", "The list is changed. Undo puts it back as it was before this move.", {}, undo.words),
      h(Tooltip, { text: "Puts the list back as it was before the last move.", control: true,
        children: h("button", { type: "button", className: "button button--quiet", onClick: () => {
          keep();
          settle(undo.before);
          actions.reorder(undo.before);
          setUndo(null);
          setSaid("Undone.");
        } }, "Undo") }),
    ]),
    h("p", { className: "unseen", role: "status", "aria-live": "polite" }, said),
  ]);
}
