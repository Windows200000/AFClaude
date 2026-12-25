// The Decisions page (16_pages.md "Decisions", D-508, D-509, D-545): the projects as blocks, one opens into
// its decisions, each set out in full. A chat opens under one only to change it (D-513). A typo run puts the
// correction above the wrong word. The search shows the same entries under their projects.
// Only a screenful or two of entries is drawn, so 500 of them cost no more than 30.
import { h, type ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull } from "../format.ts";
import {
  FOR_ALL, inScope, keyOf, listOf, mayAdd, mayEdit, progressOf, running, search, type Change, type Decision,
  type DecisionsActions, type DecisionsData,
} from "./decisionModel.ts";
import { note } from "./explain.ts";
import { Bubbles } from "./messages.ts";
import { Field, themed } from "./parts.ts";
import { Block, BlockButton, Blocks, Chip, PageHead } from "./shapes.ts";
import { diffWords } from "./typoModel.ts";
import { mayConfirm, projectOf as findProject, type HomeData, type Project } from "./types.ts";

/** Drawn at first, and added each time the reader reaches the end. */
export const PAGE = 30;

const projectOf = (data: DecisionsData, id: string | null): Project | null =>
  findProject(data as unknown as HomeData, id);
const projectName = (project: Project | null): string => project === null ? "For all projects" : project.name;

const ago = (at: string, now: string): string => {
  const age = formatAge(at, now);
  return age === "now" ? "just now" : `${age} ago`;
};

/** One wording against another. "change": what goes is crossed out, the new filled beside it; "typo": the
 * new word stands above the wrong one; "marked": only the new wording, its changed pieces filled. */
function Words(props: { readonly text: string; readonly next?: string;
  readonly look?: "typo" | "change" | "marked" }) {
  if (props.next === undefined) return h("p", { className: "dec-words" }, props.text);
  const look = props.look ?? "change";
  return h("p", { className: `dec-words dec-words--${look}` },
    diffWords(props.text, props.next).map((part, at) => {
      if (part.to === undefined) return part.space + part.from;
      const gone = part.from === "" || look === "marked" ? null : h("del", { key: "del" }, part.from);
      return [part.space, look === "typo"
        ? h("ruby", { key: at }, [gone ?? h("span", { className: "dec-gap" }, "‸"), h("rt", null, part.to)])
        : [gone, gone === null || part.to === "" ? null : " ",
          part.to === "" ? null : h("ins", { key: "ins" }, part.to)]];
    }));
}

function Button(props: { readonly label: string; readonly tip: string; readonly quiet?: boolean;
  /** Given: it opens something below, and says whether that is open. */
  readonly expanded?: boolean; readonly head?: boolean; readonly onClick: () => void }) {
  return h(Tooltip, { text: props.tip, control: true,
    children: h("button", { type: "button",
      className: props.head === true ? "head-button" : props.quiet === true ? "button button--keep" : "button",
      ...(props.expanded === undefined ? {} : { "aria-expanded": props.expanded ? "true" : "false" }),
      onClick: props.onClick }, props.label) });
}

/** What was just done, where it was done, with its way back. */
function Undone(props: { readonly words: string; readonly onUndo: () => void }) {
  return h("div", { className: "dec-done", role: "status", "data-part": "" }, [
    h("span", null, props.words),
    h(Button, { label: "Undo", quiet: true, tip: "Takes it back: it is again as it was before.",
      onClick: props.onUndo }),
  ]);
}

interface Listing {
  readonly data: DecisionsData;
  readonly actions: DecisionsActions;
  /** The one whose chat is open. */
  readonly changing: number | null;
  /** One that was gone to from a link: it is drawn however far down it stands. */
  readonly sought: number | null;
  readonly onChange: (id: number) => void;
  readonly onGo: (id: number) => void;
}

function Entry(props: Listing & { readonly decision: Decision }) {
  const { data, actions, decision } = props;
  const [earlier, setEarlier] = useState(false);
  const chatting = props.changing === decision.id;
  const project = projectOf(data, decision.project);
  const talk = data.talks[decision.id];
  const fix = data.fixes[decision.id];
  const change: Change | undefined = data.changes.find((item) => item.decision === decision.id);
  const edits = mayEdit(data, decision);
  const done = data.done !== null && data.done.decision?.id === decision.id ? data.done : null;
  // what stands against the words in force: a change to confirm, the change just made, or a correction
  const before = talk?.before ?? null;
  const words = change !== undefined ? h(Words, { text: decision.words, next: change.words })
    : before !== null ? h(Words, { text: before, next: decision.words, look: "marked" })
    : typeof fix?.words === "string" ? h(Words, { text: decision.words, next: fix.words, look: "typo" })
    : h(Words, { text: decision.words });
  const links = decision.links.flatMap((id) => data.decisions.filter((item) => item.id === id));
  return h("li", { "data-decision": decision.id, "data-part": "", ...themed("dec", project) }, [
    h("h2", { className: "dec-title" }, decision.title),
    words,
    decision.reason === null ? null : h("p", { className: "dec-reason" }, `Why: ${decision.reason}`),
    h("p", { className: "dec-meta" }, [
      h("span", null, decision.by.you ? "You" : decision.by.name),
      h("span", null, ago(decision.at, data.now)),
      note("span", `Recorded ${formatFull(decision.at, data.timeZone)}. The search finds it by this number.`, {},
        `D-${decision.id}`),
      decision.changed === null ? null : decision.replaces === null
        ? h("span", null, `changed ${ago(decision.changed.at, data.now)}`)
        : h(Tooltip, { text: `Changed by ${decision.changed.by}. Press for how it read before.`, control: true,
          children: h("button", { type: "button", className: "dec-link", "aria-expanded": earlier ? "true" : "false",
            onClick: () => setEarlier(!earlier) }, `changed ${ago(decision.changed.at, data.now)}`) }),
      links.length === 0 ? null : h("span", { className: "dec-links" }, ["see ", links.map((other) =>
        h(Tooltip, { key: other.id, text: other.words, control: true,
          children: h("button", { type: "button", ...themed("dec-link", projectOf(data, other.project)),
            onClick: () => props.onGo(other.id) }, other.title) }))]),
    ]),
    !earlier || decision.replaces === null ? null : h("p", { className: "dec-before" },
      `Before: ${decision.replaces}`),
    change === undefined ? null : h("div", { className: "dec-ask", "data-part": "" }, [
      h("p", { className: "dec-why" }, change.why),
      mayConfirm(data) ? h("div", { className: "dec-buttons" }, [
        h(Button, { label: "Confirm", tip: "The new words replace the old and count from now on.",
          onClick: () => actions.settle(change.id, true) }),
        h(Button, { label: "Keep as it is", quiet: true, tip: "Says no. What was decided stays as it is.",
          onClick: () => actions.settle(change.id, false) }),
      ]) : h("p", { className: "dec-why" }, "Waiting for the owner."),
    ]),
    typeof fix?.words !== "string" ? null : h("div", { key: "fix", className: "dec-buttons", "data-part": "" }, [
      h(Button, { label: "Take it", tip: "Takes the corrected words. It can be undone.",
        onClick: () => actions.take(decision.id) }),
      h(Button, { label: "Keep mine", quiet: true, tip: "Leaves your words as they are.",
        onClick: () => actions.keep(decision.id) }),
    ]),
    fix?.words !== null ? null : h("div", { key: "unchecked", className: "dec-buttons", "data-part": "" }, [
      h(Chip, { tone: "error", children: "Not checked" }),
      h(Button, { label: "Try again", tip: "The check failed and your words are unchanged. This runs it once more.",
        onClick: () => actions.retry(decision.id) }),
    ]),
    done === null ? null : h(Undone, { words: done.what === "added" ? "Added." : done.what === "kept"
      ? "Kept as it was." : done.what === "taken" ? "Corrected." : "Changed.", onUndo: actions.undo }),
    // a change that waits for a yes, or a correction that waits to be taken, is answered first
    !edits || change !== undefined || fix !== undefined ? null : h("div", { className: "dec-buttons" }, [
      h(Button, { label: "Change", quiet: true, expanded: chatting,
        tip: "Write what should be different. It is changed at once and can be undone.",
        onClick: () => props.onChange(decision.id) }),
      before === null ? null : h(Button, { label: "Undo", quiet: true,
        tip: "Takes the change back: it reads as before.", onClick: () => actions.revert(decision.id) }),
    ]),
    !chatting ? null : h("div", { className: "dec-talk" }, [
      talk === undefined ? null : h(Bubbles, { messages: talk.messages, clock: data, canWrite: edits }),
      h(Field, { placeholder: "What should be different?", label: `Change: ${decision.title}`, button: "Send",
        tip: "Say what should be different. It is changed at once and can be undone.",
        onSend: (text: string) => actions.talk(decision.id, text) }),
    ]),
  ]);
}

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
  const [changing, setChanging] = useState<number | null>(null);
  /** The box for a new decision is open. */
  const [adding, setAdding] = useState(false);
  const [sought, setSought] = useState<number | null>(null);
  /** A decision to bring into view once it is drawn. */
  const going = useRef<number | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (going.current === null) return;
    const entry = root.current?.querySelector?.(`[data-decision="${going.current}"]`);
    going.current = null;
    entry?.scrollIntoView?.({ block: "center" });
  });
  // one opened by the address (a link, Back, a reload) may stand below the fold: it is brought up
  const pressed = useRef<string | null>(null);
  const opened = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (project === null || pressed.current === project) return undefined;
    // after the paint the press on the way here has set going
    const timer = setTimeout(() => opened.current?.previousElementSibling?.scrollIntoView?.({ block: "start" }), 0);
    return () => clearTimeout(timer);
  }, [project]);
  const closeChat = (): void => {
    if (changing !== null) actions.close(changing);
    setChanging(null);
  };
  const change = (id: number): void => {
    const next = changing === id ? null : id;
    closeChat();
    setChanging(next);
  };
  const show = (key: string | null): void => {
    closeChat();
    setAdding(false);
    pressed.current = key;
    setProject(key);
    props.onShow?.(key);
  };
  const go = (id: number): void => {
    const found = data.decisions.find((decision) => decision.id === id);
    if (found === undefined) return;
    show(keyOf(found.project));
    setText("");
    setSought(id);
    going.current = id;
  };
  const listing: Listing = { data, actions, changing, sought, onChange: change, onGo: go };
  const busy = running(data.run);
  const fixIds = Object.keys(data.fixes).map(Number);
  const pending = fixIds.filter((id) => typeof data.fixes[id]?.words === "string");
  const failed = fixIds.length - pending.length;
  const canAdd = data.role === "owner" || data.projects.some((item) => mayAdd(data, item.id));
  /** Where "New" puts its box: the open project, else the first the reader may add to. */
  const addKey = project !== null && mayAdd(data, project === FOR_ALL ? null : project) ? project
    : data.role === "owner" ? FOR_ALL : data.projects.find((item) => mayAdd(data, item.id))?.id;
  const openNew = (): void => {
    const open = adding && project === addKey;
    show(addKey ?? null);
    setText("");
    setAdding(!open);
  };
  const blocks: readonly { readonly key: string; readonly item: Project | null }[] = [
    ...(data.role === "owner" || data.decisions.some((decision) => decision.project === null)
      ? [{ key: FOR_ALL, item: null }] : []),
    ...data.projects.map((item) => ({ key: item.id, item })),
  ];
  const waitingIn = new Map<string, number>();
  for (const change of data.changes) {
    const key = keyOf(data.decisions.find((decision) => decision.id === change.decision)?.project ?? null);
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
    return h(Block, { key, project: item, name, ...more,
      // the common ones are no project, so they are never highlighted
      ...(item === null ? {} : { marked: props.marked?.has(item.id) === true }),
      tip: more.open === true ? `${name}: its decisions are shown. Press to close them.`
        : `${name}: press for what was decided.`,
      ...(waiting === 0 ? {} : { status: h(Chip, { tone: "wait", children: `${waiting} to confirm` }) }) });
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
    const taken = data.done?.what === "taken" ? data.done.decision?.id : undefined;
    const withFix = busy ? [] : all.filter((decision) => data.fixes[decision.id] !== undefined || decision.id === taken);
    return h("div", { key: "panel", ref: found === null ? opened : undefined, ...themed("dec-panel", item) }, [
      adding && mayAdd(data, item === null ? null : item.id) ? box(item) : null,
      all.length === 0 ? h("p", { key: "empty", className: "empty" }, "Nothing decided yet.") : null,
      h(Entries, { ...listing, key: `list ${key}`, decisions: withFix.length > 0 ? withFix : all }),
    ]);
  };
  const found = text.trim() === "" ? null : search(data, text);
  const list = found !== null ? h("div", { className: "dec-hits" }, found.length === 0
    ? h("p", { className: "empty" }, "Nothing found.")
    : blocks.filter(({ key }) => found.some((decision) => keyOf(decision.project) === key)).map(({ key, item }) =>
      h("section", { key, ...themed("dec-hit", item) }, [
        block(key, item, { num: found.filter((decision) => keyOf(decision.project) === key).length,
          onOpen: () => {
            setText("");
            show(key);
          } }),
        h(Entries, { ...listing, decisions: listOf(data, key, found) }),
      ])))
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
      text: "Finds a decision as you type: in the themes, the words, the reasons and project names.",
      control: true,
      className: "finder-box",
      children: h("input", { type: "search", value: text, placeholder: "Search all decisions",
        "aria-label": "Search all decisions",
        onInput: (event: Event) => setText((event.target as HTMLInputElement).value) }),
    })),
    said === null ? null : h("div", { className: "dec-run", role: "status" }, [
      h("span", null, said),
      busy || pending.length === 0 ? null : h(Button, { label: "Take all that are left",
        tip: "Takes every correction still open. It can be undone.", onClick: actions.takeAll }),
    ]),
    data.done !== null && data.done.decision === null ? h(Undone, { words: "All taken.", onUndo: actions.undo }) : null,
    data.decisions.length > 0 ? list : h("div", { className: "dec-panel" }, [
      h("p", { className: "empty" }, "Nothing decided yet."),
      adding ? box(null) : null,
    ]),
  ]);
}
