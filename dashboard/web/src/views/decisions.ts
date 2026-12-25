// The Decisions page (16_pages.md "Decisions", D-508, D-509, D-513): the projects as blocks, one opens into
// its decisions as bubbles. Pressing a decision lets one write about it; the change shows in place. A typo run
// puts the correction above the wrong word. The search shows the same bubbles under their projects.
// Only a screenful or two of bubbles is drawn, so 500 of them cost no more than 30.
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

/** One wording against another: what goes is crossed out; the new word stands above it ("typo") or beside it,
 * filled ("change"). */
function Words(props: { readonly text: string; readonly next?: string; readonly look?: "typo" | "change" }) {
  if (props.next === undefined) return h("span", { className: "dec-words" }, props.text);
  return h("span", { className: `dec-words dec-words--${props.look ?? "change"}` },
    diffWords(props.text, props.next).map((part, at) => {
      if (part.to === undefined) return part.space + part.from;
      const gone = part.from === "" ? null : h("del", { key: "del" }, part.from);
      return [part.space, props.look === "typo"
        ? h("ruby", { key: at }, [gone ?? h("span", { className: "dec-gap" }, "‸"), h("rt", null, part.to)])
        : [gone, gone === null || part.to === "" ? null : " ",
          part.to === "" ? null : h("ins", { key: "ins" }, part.to)]];
    }));
}

function Button(props: { readonly label: string; readonly tip: string; readonly quiet?: boolean;
  readonly onClick: () => void }) {
  return h(Tooltip, { text: props.tip, control: true,
    children: h("button", { type: "button", className: props.quiet === true ? "button button--keep" : "button",
      onClick: props.onClick }, props.label) });
}

/** What was just done, where it was done, with its way back. */
function Undone(props: { readonly words: string; readonly onUndo: () => void }) {
  return h("div", { className: "dec-done", role: "status" }, [
    h("span", null, props.words),
    h(Button, { label: "Undo", quiet: true, tip: "Takes it back: it is again as it was before.",
      onClick: props.onUndo }),
  ]);
}

interface Entry {
  readonly data: DecisionsData;
  readonly actions: DecisionsActions;
  readonly open: number | null;
  readonly onPress: (id: number) => void;
  readonly onGo: (id: number) => void;
}

function Bubble(props: Entry & { readonly decision: Decision }) {
  const { data, actions, decision } = props;
  const open = props.open === decision.id;
  const project = projectOf(data, decision.project);
  const talk = data.talks[decision.id];
  const fix = data.fixes[decision.id];
  const change: Change | undefined = data.changes.find((item) => item.decision === decision.id);
  const edits = mayEdit(data, decision);
  const done = data.done !== null && data.done.decision?.id === decision.id ? data.done : null;
  const own = decision.by.you;
  const age = formatAge(decision.at, data.now);
  const meta = own ? age : `${decision.by.name}, ${age}`;
  // what stands against the words in force: a change to confirm, the change just made, or a correction
  const before = talk?.before ?? null;
  const words = change !== undefined ? h(Words, { text: decision.words, next: change.words })
    : before !== null ? h(Words, { text: before, next: decision.words })
    : typeof fix?.words === "string" ? h(Words, { text: decision.words, next: fix.words, look: "typo" })
    : h(Words, { text: decision.words });
  const links = decision.links.flatMap((id) => data.decisions.filter((item) => item.id === id));
  const bubble = h("div", { className: `bubble dec-bubble ${own ? "bubble--you" : "bubble--assistant"}${
    open ? " dec-bubble--open" : ""}` }, [
    h(Tooltip, {
      text: `${own ? "You" : decision.by.name} decided this ${ago(decision.at, data.now)}. ${
        open ? "Press to close it." : edits ? "Press to write about it, or to read why." : "Press to read why."}`,
      control: true,
      className: "dec-wrap",
      children: h("button", { type: "button", className: "dec-say", "aria-expanded": open ? "true" : "false",
        onClick: () => props.onPress(decision.id) }, [
        h("span", { className: "dec-theme" }, decision.title),
        words,
        h("span", { className: "bubble-meta" }, meta),
      ]),
    }),
    change === undefined ? null : h("div", { className: "dec-ask" }, [
      h("p", { className: "dec-why" }, change.why),
      mayConfirm(data) ? h("div", { className: "dec-buttons" }, [
        h(Button, { label: "Keep as it is", quiet: true, tip: "Says no. What was decided stays as it is.",
          onClick: () => actions.settle(change.id, false) }),
        h(Button, { label: "Confirm", tip: "The new words replace the old and count from now on.",
          onClick: () => actions.settle(change.id, true) }),
      ]) : h("p", { className: "dec-why" }, "Waiting for the owner."),
    ]),
    typeof fix?.words !== "string" ? null : h("div", { className: "dec-buttons" }, [
      h(Button, { label: "Keep mine", quiet: true, tip: "Leaves your words as they are.",
        onClick: () => actions.keep(decision.id) }),
      h(Button, { label: "Take it", tip: "Takes the corrected words. It can be undone.",
        onClick: () => actions.take(decision.id) }),
    ]),
    fix?.words !== null ? null : h("div", { className: "dec-buttons" }, [
      h(Chip, { tone: "error", children: "Not checked" }),
      h(Button, { label: "Try again", tip: "The check failed and your words are unchanged. This runs it once more.",
        onClick: () => actions.retry(decision.id) }),
    ]),
    !open ? null : h("dl", { className: "dec-facts" }, [
      decision.reason === null ? null : h("div", null, [h("dt", null, "Why"), h("dd", null, decision.reason)]),
      decision.changed === null ? null : h("div", null, [h("dt", null, "Changed"), h("dd", null,
        `${ago(decision.changed.at, data.now)} by ${decision.changed.by}`)]),
      decision.replaces === null ? null : h("div", null, [h("dt", null, "Before"),
        h("dd", { className: "dec-before" }, decision.replaces)]),
      links.length === 0 ? null : h("div", null, [h("dt", null, "Linked"), h("dd", { className: "dec-links" },
        links.map((other) => h(Tooltip, { key: other.id, text: other.words, control: true,
          children: h("button", { type: "button", ...themed("dec-link", projectOf(data, other.project)),
            onClick: () => props.onGo(other.id) }, other.title) })))]),
      h("div", null, [h("dt", null, "Number"), h("dd", null,
        note("span", `Recorded ${formatFull(decision.at, data.timeZone)}. The search finds it by this number.`, {},
          `D-${decision.id}`))]),
    ]),
  ]);
  return h("li", { "data-decision": decision.id, ...themed("dec", project) }, [
    bubble,
    done === null ? null : h(Undone, { words: done.what === "added" ? "Added." : done.what === "kept"
      ? "Kept as it was." : done.what === "taken" ? "Corrected." : "Changed.", onUndo: actions.undo }),
    !open ? null : h("div", { className: "dec-talk" }, [
      talk === undefined ? null : h(Bubbles, { messages: talk.messages, clock: data, canWrite: edits }),
      before === null ? null : h("div", { className: "dec-done" },
        h(Button, { label: "Undo", quiet: true, tip: "Takes the change back: it reads as before.",
          onClick: () => actions.revert(decision.id) })),
      !edits ? null : h(Field, { placeholder: "Reply", label: `Write about: ${decision.title}`, button: "Send",
        tip: "Say what should be different. It is changed at once and can be undone.",
        onSend: (text: string) => actions.talk(decision.id, text) }),
    ]),
  ]);
}

/** A list of bubbles that draws more as the reader reaches its end. */
function Entries(props: Entry & { readonly decisions: readonly Decision[] }) {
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
  const at = props.decisions.findIndex((decision) => decision.id === props.open);
  const count = Math.max(shown, at + 1);
  return h("div", null, [
    h("ul", { className: "dec-list" }, props.decisions.slice(0, count).map((decision) =>
      h(Bubble, { ...props, key: decision.id, decision }))),
    !more ? null : h("div", { className: "dec-next", ref: sentinel }, h(Button, { label: "Show more", quiet: true,
      tip: "Draws the next ones. They also come by themselves when you scroll down.",
      onClick: () => setShown((value) => value + PAGE) })),
  ]);
}

export function Decisions(props: { readonly data: DecisionsData; readonly actions: DecisionsActions;
  /** Open at the start (tests, the preview): a project's key, `FOR_ALL` for the common ones. */
  readonly start?: string;
  /** Ids of the highlighted projects (D-503). */
  readonly marked?: ReadonlySet<string> }) {
  const { data, actions } = props;
  const [text, setText] = useState("");
  const [project, setProject] = useState<string | null>(props.start ?? null);
  const [open, setOpen] = useState<number | null>(null);
  /** A decision to bring into view once it is drawn. */
  const going = useRef<number | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (going.current === null) return;
    const entry = root.current?.querySelector?.(`[data-decision="${going.current}"]`);
    going.current = null;
    entry?.scrollIntoView?.({ block: "center" });
  });
  const closeOpen = (): void => {
    if (open !== null) actions.close(open);
    setOpen(null);
  };
  const press = (id: number): void => {
    const next = open === id ? null : id;
    closeOpen();
    setOpen(next);
  };
  const go = (id: number): void => {
    const found = data.decisions.find((decision) => decision.id === id);
    if (found === undefined) return;
    closeOpen();
    setText("");
    setProject(keyOf(found.project));
    setOpen(id);
    going.current = id;
  };
  const entry: Entry = { data, actions, open, onPress: press, onGo: go };
  const busy = running(data.run);
  const fixIds = Object.keys(data.fixes).map(Number);
  const pending = fixIds.filter((id) => typeof data.fixes[id]?.words === "string");
  const failed = fixIds.length - pending.length;
  const canAdd = data.role === "owner" || data.projects.some((item) => mayAdd(data, item.id));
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
    onSend: (words: string) => actions.add(item === null ? null : item.id, words) });
  /** The list under an open block: its box and its bubbles. */
  const panel = (key: string, item: Project | null) => {
    const all = listOf(data, key, data.decisions);
    // with corrections to take, the others step aside
    const taken = data.done?.what === "taken" ? data.done.decision?.id : undefined;
    const withFix = busy ? [] : all.filter((decision) => data.fixes[decision.id] !== undefined || decision.id === taken);
    return h("div", { key: "panel", ...themed("dec-panel", item) }, [
      mayAdd(data, item === null ? null : item.id) ? box(item) : null,
      all.length === 0 ? h("p", { key: "empty", className: "empty" }, "Nothing decided yet.") : null,
      h(Entries, { ...entry, key: `list ${key}`, decisions: withFix.length > 0 ? withFix : all }),
    ]);
  };
  const closeProject = (key: string): void => {
    closeOpen();
    setProject(project === key ? null : key);
  };
  const found = text.trim() === "" ? null : search(data, text);
  const list = found !== null ? h("div", { className: "dec-hits" }, found.length === 0
    ? h("p", { className: "empty" }, "Nothing found.")
    : blocks.filter(({ key }) => found.some((decision) => keyOf(decision.project) === key)).map(({ key, item }) =>
      h("section", { key, ...themed("dec-hit", item) }, [
        block(key, item, { num: found.filter((decision) => keyOf(decision.project) === key).length,
          onOpen: () => {
            setText("");
            closeOpen();
            setProject(key);
          } }),
        h(Entries, { ...entry, decisions: listOf(data, key, found) }),
      ])))
    : h(Blocks, { kind: "column", choice: true, className: project === null ? "dec-projects" : "dec-projects dec-projects--open" }, blocks.flatMap(({ key, item }) => {
      const isOpen = project === key;
      const progress = progressOf(data, key);
      return [block(key, item, {
        num: busy && progress !== null ? `${progress.done}/${progress.of}` : counts.get(key) ?? 0,
        open: isOpen,
        onOpen: () => closeProject(key),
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
    h(PageHead, { title: "Decisions",
      ...(canAdd && data.decisions.length > 0 ? { action: { label: "Fix typos",
        tip: "Looks for mistyped words in all decisions. Nothing changes until you take a correction.",
        onPress: () => {
          if (!busy) actions.fix();
        } } } : {}) }),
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
      data.role === "owner" ? box(null) : null,
    ]),
  ]);
}
