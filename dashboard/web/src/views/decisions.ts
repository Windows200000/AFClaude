// The Decisions page (16_pages.md "Decisions", D-508, D-509, D-545, D-569): the projects as blocks, one opens
// into the titles of its decisions, and one of those into everything it carries (decisionEntry.ts). A typo run
// puts the correction above the wrong word. The search shows where it hit, under each project.
// Only a screenful or two of entries is drawn, so 500 of them cost no more than 30.
import { h, type ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { Button, Entry, projectOf, Undone, type Listing } from "./decisionEntry.ts";
import { Categories, GlobalCard } from "./globalDecisions.ts";
import { TidyPanel } from "./tidy.ts";
import { NO_TIDY, openOnes, suggestions } from "./tidyModel.ts";
import {
  FOR_ALL, inScope, keyOf, listOf, mayAdd, progressOf, replacedOnes, running, search, typedWords,
  waitingGlobal, waitingIds,
  type Decision, type DecisionId, type DecisionsActions, type DecisionsData,
} from "./decisionModel.ts";
import { Field, themed } from "./parts.ts";
import { Block, BlockButton, Blocks, Chip, PageHead } from "./shapes.ts";
import type { Project } from "./types.ts";

/** Drawn at first, and added each time the reader reaches the end. */
export const PAGE = 30;

const projectName = (project: Project | null): string => project === null ? "For all projects" : project.name;

/** A list of entries that draws more as the reader reaches its end. */
function Entries(props: Listing & { readonly decisions: readonly Decision[] }) {
  const [shown, setShown] = useState(PAGE);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const more = props.decisions.length > shown;
  useEffect(() => {
    if (!more || typeof IntersectionObserver === "undefined" || sentinel.current === null) return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setShown((count) => count + PAGE);
    }, { rootMargin: "600px" });
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [more, shown]);
  // one that is opened from a link may stand further down than is drawn
  const at = props.decisions.findIndex((decision) => decision.id === props.sought);
  const count = Math.max(shown, at + 1);
  return h("div", null, [
    h("ul", { className: "dec-list" }, props.decisions.slice(0, count).map((decision) =>
      h(Entry, { ...props, key: decision.id, decision }))),
    !more ? null : h("div", { className: "dec-next", ref: sentinel }, h(Button, { label: "Show more", quiet: true,
      tip: "Draws the next ones. They also come by themselves when you scroll down.",
      onClick: () => setShown((value) => value + PAGE) })),
  ]);
}

export function Decisions(props: { readonly data: DecisionsData; readonly actions: DecisionsActions;
  /** Open at the start where the address does not say (tests). */
  readonly start?: string;
  /** The decision open at the start (tests). */
  readonly startAt?: DecisionId;
  /** The open project's key (`FOR_ALL` for the common ones) where the address holds it, and how to open
   * another (D-555). Without them the page holds it itself. */
  readonly open?: string | null;
  readonly onShow?: (key: string | null) => void;
  /** Ids of the highlighted projects (D-503). */
  readonly marked?: ReadonlySet<string> }) {
  const { data, actions } = props;
  const [text, setText] = useState("");
  const [held, setProject] = useState<string | null>(props.start ?? null);
  const project = props.onShow === undefined ? held : props.open ?? null;
  const [current, setOpened] = useState<DecisionId | null>(props.startAt ?? null);
  const [trail, setTrail] = useState<readonly DecisionId[]>([]);
  /** The box for a new decision is open. */
  const [adding, setAdding] = useState(false);
  const [sought, setSought] = useState<DecisionId | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  // one opened by the address (a link, Back, a reload) may stand below the fold: it is brought up
  const pressed = useRef<string | null>(null);
  const opened = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (project === null || pressed.current === project) return undefined;
    // after the paint the press on the way here has set going
    const timer = setTimeout(() => opened.current?.previousElementSibling?.scrollIntoView?.({ block: "start" }), 0);
    return () => clearTimeout(timer);
  }, [project]);
  // the entry that is open, read where the page only has its title
  useEffect(() => {
    if (current !== null) actions.open?.(current);
  }, [current]);
  /** Opens one decision, or none; what was written under the one closed is put away. */
  const put = (id: DecisionId | null): void => {
    if (current !== null && current !== id) actions.close(current);
    setOpened(id);
  };
  const show = (key: string | null): void => {
    put(null);
    setTrail([]);
    setAdding(false);
    pressed.current = key;
    setProject(key);
    props.onShow?.(key);
  };
  const type = (next: string): void => {
    setText(next);
    actions.search?.(next);
  };
  const reach = (id: DecisionId): boolean => {
    const found = data.decisions.find((decision) => decision.id === id);
    if (found === undefined) return false;
    if (keyOf(found.project) !== project || text !== "") {
      pressed.current = keyOf(found.project);
      setProject(keyOf(found.project));
      props.onShow?.(keyOf(found.project));
    }
    type("");
    setAdding(false);
    setSought(id);
    put(id);
    return true;
  };
  const go = (id: DecisionId): void => {
    const from = current;
    if (reach(id) && from !== null) setTrail([...trail, from]);
  };
  const back = (): void => {
    const to = trail.at(-1);
    if (to !== undefined && reach(to)) setTrail(trail.slice(0, -1));
  };
  const toggle = (id: DecisionId): void => {
    setTrail([]);
    put(current === id ? null : id);
  };
  const listing: Listing = { data, actions, opened: current, sought, trail, typed: typedWords(text),
    replaced: replacedOnes(data.decisions), onToggle: toggle, onGo: go, onBack: back };
  const busy = running(data.run);
  const fixIds = Object.keys(data.fixes);
  const pending = fixIds.filter((id) => typeof data.fixes[id]?.words === "string");
  const failed = fixIds.length - pending.length;
  const canAdd = data.load === undefined
    && (data.role === "owner" || data.projects.some((item) => mayAdd(data, item.id)));
  /** Where "New" puts its box: the open project, else the first the reader may add to. */
  const addKey = project !== null && mayAdd(data, project === FOR_ALL ? null : project) ? project
    : data.role === "owner" ? FOR_ALL : data.projects.find((item) => mayAdd(data, item.id))?.id;
  const openNew = (): void => {
    const open = adding && project === addKey;
    show(addKey ?? null);
    type("");
    setAdding(!open);
  };
  const blocks: readonly { readonly key: string; readonly item: Project | null }[] = [
    ...(data.role === "owner" || data.decisions.some((decision) => decision.project === null
      || decision.global === "waits")
      ? [{ key: FOR_ALL, item: null }] : []),
    ...data.projects.map((item) => ({ key: item.id, item })),
  ];
  const waitingIn = new Map<string, number>();
  for (const id of waitingIds(data)) {
    const key = keyOf(data.decisions.find((decision) => decision.id === id)?.project ?? null);
    waitingIn.set(key, (waitingIn.get(key) ?? 0) + 1);
  }
  const counts = new Map<string, number>();
  for (const decision of data.decisions) {
    counts.set(keyOf(decision.project), (counts.get(keyOf(decision.project)) ?? 0) + 1);
  }
  const block = (key: string, item: Project | null, more: {
    readonly look?: "unchosen"; readonly open?: boolean; readonly onOpen: () => void;
    readonly beside?: ComponentChildren; readonly num: ComponentChildren; }) => {
    const name = projectName(item);
    const waiting = waitingIn.get(key) ?? 0;
    const global = key === FOR_ALL ? waitingGlobal(data).length : 0;
    const tidy = openOnes(data.tidy?.[key] ?? NO_TIDY).length;
    // one state at most: what needs an answer first
    const status = waiting > 0 ? h(Chip, { tone: "wait", children: `${waiting} to confirm` })
      : global > 0 && more.open !== true ? h(Chip, { tone: "wait", children: `${global} to approve` })
      : tidy > 0 && more.open !== true ? h(Chip, { tone: "plain", children: suggestions(tidy) }) : null;
    return h(Block, { key, project: item, name, bare: true, ...more,
      // the common ones are no project, so they are never highlighted
      ...(item === null ? {} : { marked: props.marked?.has(item.id) === true }),
      tip: more.open === true ? `${name}: its decisions are shown. Press to close them.`
        : `${name}: press for what was decided.`,
      ...(status === null ? {} : { status }) });
  };
  /** Where a new decision is said. */
  const box = (item: Project | null) => h(Field, { key: "box", placeholder: "What should hold now?",
    label: `A new decision, ${projectName(item).toLowerCase()}`, button: "Send",
    tip: "Kept word for word as a decision, and followed from now on.",
    onSend: (words: string) => {
      setAdding(false);
      actions.add(item === null ? null : item.id, words);
    } });
  /** The list under an open block. */
  const panel = (key: string, item: Project | null) => {
    const all = listOf(data, key, data.decisions);
    // with corrections to take, the others step aside
    const what = data.done?.what;
    const taken = what === "taken" || what === "written" || what === "dismissed" ? data.done?.decision?.id : undefined;
    const withFix = busy ? [] : all.filter((decision) => data.fixes[decision.id] !== undefined || decision.id === taken);
    const may = mayAdd(data, item === null ? null : item.id);
    const global = item === null ? waitingGlobal(data) : [];
    return h("div", { key: "panel", ref: found === null ? opened : undefined, ...themed("dec-panel", item) }, [
      adding && may ? box(item) : null,
      ...global.map((decision) => h(GlobalCard, { key: `global ${decision.id}`, decision,
        from: projectName(projectOf(data, decision.project)), owner: data.role === "owner",
        onSettle: (accept: boolean) => actions.global(decision.id, accept) })),
      h(TidyPanel, { key: `tidy ${key}`, data, actions, project: key, may }),
      all.length === 0 && global.length === 0
        ? h("p", { key: "empty", className: "empty" }, "Nothing decided yet.") : null,
      item === null && withFix.length === 0
        ? h(Categories, { ...listing, key: "cats", decisions: all })
        : h(Entries, { ...listing, key: `list ${key}`, decisions: withFix.length > 0 ? withFix : all }),
    ]);
  };
  /** The server's answer to what stands in the box; undefined: none yet. */
  const answer = data.found?.text === text ? data.found : undefined;
  const byId = new Map(data.decisions.map((decision) => [decision.id, decision]));
  const found = text.trim() === "" ? null : actions.search === undefined ? search(data, text)
    : (answer?.ids ?? []).flatMap((id) => byId.get(id) ?? []);
  const asked = actions.search === undefined ? null : answer === undefined || answer.state === "loading"
    ? "Searching." : answer.state === "failed" ? "The search could not be run. Type again to retry." : null;
  const list = found !== null ? h("div", { className: "dec-hits" }, asked !== null
    ? h("p", { className: "empty", role: "status" }, asked) : found.length === 0
    ? h("p", { className: "empty" }, "Nothing found.")
    : blocks.filter(({ key }) => found.some((decision) => keyOf(decision.project) === key)).map(({ key, item }) =>
      h("section", { key, ...themed("dec-hit", item) }, [
        block(key, item, { num: found.filter((decision) => keyOf(decision.project) === key).length,
          onOpen: () => {
            type("");
            show(key);
          } }),
        h(Entries, { ...listing, decisions: listOf(data, key, found) }),
      ])).concat(answer !== undefined && answer.total > found.length ? [h("p", { key: "more", className: "empty" },
      `The newest ${found.length} of ${answer.total} are shown. Type more to narrow them.`)] : []))
    : h(Blocks, { kind: "column", choice: true, className: project === null ? "dec-projects" : "dec-projects dec-projects--open" }, blocks.flatMap(({ key, item }) => {
      const isOpen = project === key;
      const progress = progressOf(data, key);
      return [block(key, item, {
        num: busy && progress !== null ? `${progress.done}/${progress.of}` : counts.get(key) ?? 0,
        open: isOpen,
        onOpen: () => show(project === key ? null : key),
        ...(project !== null && !isOpen ? { look: "unchosen" as const } : {}),
        ...(isOpen && mayAdd(data, item === null ? null : item.id) && inScope(data, item === null ? null : item.id).length > 0
          ? { beside: h(BlockButton, { label: "Fix typos", disabled: busy,
            tip: "Looks for mistyped words in these decisions. Nothing changes until you take a correction.",
            onPress: () => actions.fix(item === null ? null : item.id) }) } : {}),
      }), isOpen ? panel(key, item) : null];
    }));
  // W7: one sentence that says where a run stands
  const said = data.run === null ? null : busy ? `Checking: ${data.run.at} of ${data.run.ids.length}`
    : pending.length > 0 ? `${pending.length} to look at.`
    : failed > 0 ? `${failed} could not be checked.` : "No typos left.";
  return h("div", { className: "decisions", ref: root }, [
    h(PageHead, { title: "Decisions" }, !canAdd ? null : [
      h(Button, { key: "new", label: "New", head: true, expanded: adding,
        tip: "Opens a box for a new decision, for the project that is open.", onClick: openNew }),
      data.decisions.length === 0 ? null : h(Button, { key: "fix", label: "Fix typos", head: true,
        tip: "Looks for mistyped words in all decisions. Nothing changes until you take a correction.",
        onClick: () => {
          if (!busy) actions.fix();
        } }),
    ]),
    data.decisions.length === 0 ? null : h("search", { className: "finder" }, h(Tooltip, {
      text: "Finds a decision as you type: in everything a decision holds, and shows where.",
      control: true,
      className: "finder-box",
      children: h("input", { type: "search", value: text, placeholder: "Search all decisions",
        "aria-label": "Search all decisions",
        onInput: (event: Event) => type((event.target as HTMLInputElement).value) }),
    })),
    data.notice?.id !== null ? null : h("p", { className: "unbuilt", role: "status" }, data.notice.words),
    said === null ? null : h("div", { className: "dec-run", role: "status" }, [
      h("span", null, said),
      busy || pending.length === 0 ? null : h(Button, { label: "Take all that are left",
        tip: "Takes every correction still open. It can be undone.", onClick: actions.takeAll }),
    ]),
    data.done !== null && data.done.decision === null ? h(Undone, {
      words: data.done.what === "kept" ? "Not taken on." : "All taken.", onUndo: actions.undo }) : null,
    data.load !== undefined ? h("div", { className: "dec-panel" }, data.load === "loading"
      ? h("p", { className: "empty", role: "status" }, "Loading.")
      : [h("p", { key: "failed", className: "empty", role: "alert" }, "The decisions could not be loaded."),
        h(Button, { key: "again", label: "Try again", tip: "Reads them once more.",
          onClick: () => actions.reload?.() })])
    : data.decisions.length > 0 ? list : h("div", { className: "dec-panel" }, [
      h("p", { className: "empty" }, "Nothing decided yet."),
      adding ? box(null) : null,
    ]),
  ]);
}
