// The Decisions page (design F7): what was decided, by whom and for which project, in the author's own words.
// What waits for a confirmation stands on top; one search field filters while typing; an entry opens in place.
// Only a screenful or two of entries is drawn, so 500 of them cost no more than 30.
import { h, type ComponentChildren } from "preact";
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say, type Text } from "../glossary.ts";
import { formatAge, formatFull } from "../format.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { note } from "./explain.ts";
import { themed, type Clock } from "./parts.ts";
import {
  byNewest, EVERYTHING, FOR_ALL, headline, mayAdd, mayEdit, period, search, topicsOf, type Change, type Decision,
  type DecisionsActions, type DecisionsData, type Draft, type Query,
} from "./decisionModel.ts";
import { mayConfirm, projectOf as findProject, type HomeData, type Project } from "./types.ts";

/** Drawn at first, and added each time the reader reaches the end. */
export const PAGE = 30;

const projectOf = (data: DecisionsData, id: string | null): Project | null =>
  findProject(data as unknown as HomeData, id);
const projectName = (project: Project | null): string => project === null ? "All projects" : project.name;
const authorName = (decision: Decision): string => decision.by.you ? "You" : decision.by.name;
const toggled = (list: readonly string[], item: string): readonly string[] =>
  list.includes(item) ? list.filter((other) => other !== item) : [...list, item];

/** A button that is filled while it is chosen, in the colour of what it stands for. */
function Choice(props: { readonly on: boolean; readonly label: string; readonly tip: Text; readonly color?: string;
  readonly className?: string; readonly onToggle: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: `chip flow ${props.color === undefined ? "" : "themed"} ${props.className ?? ""}`.trim(),
      ...(props.color === undefined ? {} : { style: projectVars(props.color) }),
      "aria-pressed": props.on ? "true" : "false",
      onClick: props.onToggle,
    }, props.label),
  });
}

function Action(props: { readonly label: string; readonly tip: Text; readonly quiet?: boolean;
  readonly link?: boolean; readonly disabled?: boolean; readonly onClick: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", { type: "button", disabled: props.disabled === true,
      className: props.link === true ? "link-button" : props.quiet === true ? "button button--quiet" : "button",
      onClick: props.onClick }, props.label),
  });
}

/** Writing a new decision or changing one of one's own. */
function Editor(props: { readonly data: DecisionsData; readonly start: Draft; readonly topics: readonly string[];
  readonly save: string; readonly onSave: (draft: Draft) => void; readonly onCancel: () => void;
  /** The words are the owner's or confirmed: they stay as they are. */
  readonly fixed?: boolean }) {
  const { data } = props;
  const [draft, setDraft] = useState(props.start);
  const set = (more: Partial<Draft>): void => setDraft((current) => ({ ...current, ...more }));
  const projects = data.projects.filter((project) => mayAdd(data, project.id));
  const chosen = projectOf(data, draft.project);
  const typed = (key: "title" | "words" | "reason") => (event: Event): void => {
    const target = event.target as HTMLInputElement | HTMLTextAreaElement;
    set({ [key]: target.value });
  };
  const ready = draft.words.trim() !== "" && mayAdd(data, draft.project);
  return h("form", { ...themed("dec-form", chosen), onSubmit: (event: Event) => {
    event.preventDefault();
    if (ready) props.onSave(draft);
  } }, [
    props.fixed === true ? note("p",
      "These words were given or confirmed by the owner, so nobody rewrites them. To reword, delete the entry and add it again.",
      { className: "dec-fixed" }, [h("span", null, draft.words), h("small", null, "The words stay. To reword, delete and add again.")])
    : h(Tooltip, { text: "The rule itself, in your own words. It is kept word for word and followed as written.",
      control: true, className: "dec-input", children: h("textarea", { rows: 3, value: draft.words,
        placeholder: "What you decided, in your words", "aria-label": "Your words", onInput: typed("words") }) }),
    h(Tooltip, { text: "A short headline to find it by. Left empty, the first sentence is used.", control: true,
      className: "dec-input", children: h("input", { type: "text", value: draft.title,
        placeholder: "Headline (optional)", "aria-label": "Headline", onInput: typed("title") }) }),
    h(Tooltip, { text: "Why, so that it can be judged later when things have changed.", control: true,
      className: "dec-input", children: h("input", { type: "text", value: draft.reason,
        placeholder: "Why (optional)", "aria-label": "Reason", onInput: typed("reason") }) }),
    h("div", { className: "chips", role: "group", "data-one": true, "aria-label": "For which project" }, [
      data.role === "owner" ? h(Choice, { key: "all", label: "All projects", on: draft.project === null,
        tip: "It holds everywhere, for every project.", onToggle: () => set({ project: null }) }) : null,
      ...projects.map((project) => h(Choice, { key: project.id, label: project.name, color: project.color,
        on: draft.project === project.id, tip: `It holds for ${project.name} only.`,
        onToggle: () => set({ project: project.id }) })),
    ]),
    h("div", { className: "chips", role: "group", "aria-label": "Topics" }, props.topics.map((topic) => h(Choice, {
      key: topic, label: topic, className: "chip--topic", on: draft.topics.includes(topic),
      tip: `Files it under "${topic}", to be found with that topic.`,
      onToggle: () => set({ topics: toggled(draft.topics, topic) }),
    }))),
    h("div", { className: "actions" }, [
      h(Tooltip, { text: "Keeps it. It counts from now on, and can be taken back with Undo.", control: true,
        children: h("button", { type: "submit", className: "button", disabled: !ready }, props.save) }),
      h(Action, { label: "Cancel", quiet: true, tip: "Closes this without keeping anything.", onClick: props.onCancel }),
    ]),
  ]);
}

/** What was just done, where it was done, with its way back. */
function Undone(props: { readonly words: string; readonly project: Project | null; readonly onUndo: () => void }) {
  return h("div", { ...themed("dec-done", props.project), role: "status" }, [
    note("span", "What you just did here. It is in the change log under Settings too.", {}, props.words),
    h(Action, { label: "Undo", link: true, tip: "Takes it back: it is again as it was before.",
      onClick: props.onUndo }),
  ]);
}

function Waiting(props: { readonly change: Change; readonly data: DecisionsData; readonly actions: DecisionsActions;
  readonly onGo: (id: number) => void }) {
  const { change, data, actions } = props;
  const decision = data.decisions.find((item) => item.id === change.decision);
  if (decision === undefined) return null;
  const project = projectOf(data, decision.project);
  const may = mayConfirm(data);
  const whose = decision.by.you ? "your words" : `${decision.by.name}'s words`;
  return h("article", themed("waiting", project), [
    note("header", say`AFClaude would change a ${kw("decision", "decision")}. Until the owner confirms it, the old one stays in force.`,
      { className: "waiting-head" }, [
        h("strong", null, decision.title),
        h("span", { className: "dec-meta" }, `${projectName(project)} · asked ${formatAge(change.at, data.now)} ago`),
      ]),
    h("div", { className: "versus" }, [
      note("div", "What holds today, word for word.", { className: "versus-side versus-old" }, [
        h("h3", null, `Now, ${whose}`),
        h("p", null, decision.words),
      ]),
      note("div", "What AFClaude suggests instead. These are not yet anyone's words.",
        { className: "versus-side versus-new" }, [
          h("h3", null, "AFClaude suggests"),
          h("p", null, change.words),
        ]),
    ]),
    note("p", "Why AFClaude asks.", { className: "waiting-why" }, change.why),
    h("div", { className: "actions" }, [
      may ? h(Action, { label: "Confirm", tip: "The suggestion replaces the old words and counts from now on.",
        onClick: () => actions.settle(change.id, true) }) : null,
      may ? h(Tooltip, { text: "Says no. What was decided stays as it is.", control: true,
        children: h("button", { type: "button", className: "button button--keep",
          onClick: () => actions.settle(change.id, false) }, "Keep as it is") }) : null,
      h(Action, { label: "Show the whole entry", link: true, tip: "Opens this decision in the list, with its reason.",
        onClick: () => props.onGo(decision.id) }),
    ]),
  ]);
}

function Body(props: { readonly decision: Decision; readonly data: DecisionsData; readonly clock: Clock;
  readonly actions: DecisionsActions; readonly topics: readonly string[]; readonly onGo: (id: number) => void;
  readonly onTopic: (topic: string) => void }) {
  const { decision, data, actions } = props;
  const [editing, setEditing] = useState(false);
  const full = (at: string): string => formatFull(at, data.timeZone);
  const fact = (name: string, tip: Text, value: ComponentChildren) =>
    h("div", { className: "dec-fact" }, [note("dt", tip, {}, name), h("dd", null, value)]);
  const links = decision.links.flatMap((id) => data.decisions.filter((item) => item.id === id));
  if (editing) {
    return h(Editor, { data, topics: props.topics, save: "Save", fixed: decision.fixed,
      start: { title: decision.title, words: decision.words, reason: decision.reason ?? "",
        project: decision.project, topics: decision.topics },
      onSave: (draft) => {
        setEditing(false);
        actions.change(decision.id, draft);
      },
      onCancel: () => setEditing(false) });
  }
  return h("div", { className: "dec-more" }, [
    h("dl", null, [
      decision.reason === null ? null : fact("Why", "The reason it was decided.",
        note("span", "The reason, as recorded with it.", {}, decision.reason)),
      decision.replaces === null ? null : fact("Before", "What held before this one replaced it.",
        note("span", "The earlier wording. It no longer counts.", { className: "dec-before" }, decision.replaces)),
      links.length === 0 ? null : fact("Linked", "Other decisions that belong to this one.",
        h("span", { className: "dec-links" }, links.map((other) => h(Tooltip, {
          key: other.id,
          text: `Goes to this decision: ${other.title}.`,
          control: true,
          children: h("button", { type: "button",
            ...themed("dec-link", projectOf(data, other.project)), onClick: () => props.onGo(other.id) }, other.title),
        })))),
      fact("Recorded", "When it was decided, and its number.",
        note("span", `Its number is D-${decision.id}; search for it to find this entry again.`, {},
          `${full(decision.at)} · D-${decision.id}${decision.changed === null ? ""
            : ` · changed ${formatAge(decision.changed.at, data.now)} ago by ${decision.changed.by}`}`)),
    ]),
    h("div", { className: "chips" }, decision.topics.map((topic) => h(Tooltip, {
      key: topic, text: `Shows every decision filed under "${topic}".`, control: true,
      children: h("button", { type: "button", className: "chip chip--topic flow",
        onClick: () => props.onTopic(topic) }, topic),
    }))),
    mayEdit(data, decision) ? h("div", { className: "actions" }, [
      h(Action, { label: "Change", quiet: true, tip: decision.fixed ? "Change its headline, reason, project or topics. The words stay as they are."
        : "Rewrite the words, headline, project or topics.",
        onClick: () => setEditing(true) }),
      h(Action, { label: "Delete", quiet: true,
        tip: "It stops counting and leaves the list. Undo brings it back.",
        onClick: () => actions.remove(decision.id) }),
    ]) : null,
  ]);
}

function Entry(props: { readonly decision: Decision; readonly data: DecisionsData; readonly clock: Clock;
  readonly actions: DecisionsActions; readonly topics: readonly string[]; readonly open: boolean;
  readonly onToggle: () => void; readonly onGo: (id: number) => void; readonly onTopic: (topic: string) => void }) {
  const { decision, data, open } = props;
  const project = projectOf(data, decision.project);
  const done = data.done !== null && data.done.decision.id === decision.id ? data.done : null;
  if (done?.what === "deleted") {
    return h("li", { "data-decision": decision.id }, h(Undone, { words: `Deleted: ${decision.title}`, project,
      onUndo: props.actions.undo }));
  }
  const who = `${authorName(decision)} · ${formatAge(decision.at, data.now)}`;
  return h("li", { "data-decision": decision.id, ...themed(open ? "dec dec--open" : "dec", project) }, [
    h(Tooltip, {
      text: `Decided by ${decision.by.you ? "you" : decision.by.name}, ${formatAge(decision.at, data.now)} ago, for ${
        project === null ? "all projects" : `${project.name} (${colorName(project.color)})`}. ${
        open ? "Press to close it." : "Press to read it whole, with its reason and what it is linked to."}`,
      control: true,
      className: "dec-wrap",
      children: h("button", { type: "button", className: "dec-head", "aria-expanded": open ? "true" : "false",
        onClick: props.onToggle }, [
        h("span", { className: "dec-top" }, [
          h("span", { className: "dec-title" }, decision.title),
          h("span", { className: "dec-meta" }, [h("b", null, projectName(project)), ` · ${who}`]),
        ]),
        h("span", { className: "dec-words" }, decision.words),
      ]),
    }),
    done !== null && done.what !== "confirmed" && done.what !== "kept"
      ? h(Undone, { words: done.what === "added" ? "Added." : "Saved.", project, onUndo: props.actions.undo })
      : null,
    open ? h(Body, props) : null,
  ]);
}

export function Decisions(props: { readonly data: DecisionsData; readonly actions: DecisionsActions }) {
  const { data, actions } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  const [query, setQuery] = useState<Query>(EVERYTHING);
  const [open, setOpen] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [topicsAsked, setTopicsAsked] = useState(false);
  const [shown, setShown] = useState(PAGE);
  /** A decision to bring into view once it is drawn. */
  const going = useRef<number | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const sorted = useMemo(() => byNewest(data.decisions), [data.decisions]);
  const topics = useMemo(() => topicsOf(data.decisions), [data.decisions]);
  const found = useMemo(() => {
    const all = search({ ...data, decisions: sorted }, query);
    // what was just deleted keeps its place, so that it can be taken back where it was
    return data.done?.what === "deleted" ? byNewest([...all, data.done.decision]) : all;
  }, [data, sorted, query]);
  const filtered = query.text !== "" || query.projects.length > 0 || query.topics.length > 0;
  const ask = (next: Query): void => {
    setQuery(next);
    setShown(PAGE);
  };
  const go = (id: number): void => {
    const at = sorted.findIndex((item) => item.id === id);
    if (at < 0) return;
    setQuery(EVERYTHING);
    setShown(Math.max(PAGE, at + PAGE / 2));
    setOpen(id);
    going.current = id;
  };
  useEffect(() => {
    if (going.current === null) return;
    const entry = root.current?.querySelector?.(`[data-decision="${going.current}"]`);
    going.current = null;
    entry?.scrollIntoView({ block: "start" });
    (entry?.querySelector("button") as HTMLElement | null | undefined)?.focus({ preventScroll: true });
  });
  const more = found.length > shown;
  useEffect(() => {
    if (!more || typeof IntersectionObserver === "undefined" || sentinel.current === null) return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setShown((count) => count + PAGE);
    }, { rootMargin: "600px" });
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [more, shown]);
  // the filters stay few until asked for; a topic that narrows the list is always to be seen
  const topicsShown = topicsAsked || query.topics.length > 0;
  const canAdd = data.role === "owner" || data.projects.some((project) => mayAdd(data, project.id));
  const done = data.done !== null && (data.done.what === "confirmed" || data.done.what === "kept") ? data.done : null;
  const used = new Set(data.decisions.map((decision) => decision.project ?? FOR_ALL));
  const groups: { readonly name: string; readonly items: Decision[] }[] = [];
  for (const decision of found.slice(0, shown)) {
    const name = period(decision.at, data.now, data.timeZone);
    if (groups.at(-1)?.name !== name) groups.push({ name, items: [] });
    groups.at(-1)!.items.push(decision);
  }
  const first = data.projects.find((project) => mayAdd(data, project.id));
  return h("div", { className: "decisions", ref: root }, [
    data.changes.length === 0 && done === null ? null : h("section", { className: "waiting-list" }, [
      data.changes.length === 0 ? null : h("h2", null, note("span",
        "Changes AFClaude suggests to what a person decided. Nothing changes before a yes.", {}, [
          mayConfirm(data) ? "Waiting for your yes" : "Waiting for the owner",
          h("span", { className: "count" }, String(data.changes.length)),
        ])),
      ...data.changes.map((change) => h(Waiting, { key: change.id, change, data, actions, onGo: go })),
      done === null ? null : h(Undone, {
        words: done.what === "confirmed" ? `Changed: ${done.decision.title}` : `Kept as it was: ${done.decision.title}`,
        project: projectOf(data, done.decision.project), onUndo: actions.undo }),
    ]),
    data.decisions.length === 0 && data.done === null ? null : h("search", { className: "finder" }, [
      h(Tooltip, {
        text: "Finds a decision as you type: in the headlines, the words, the reasons, the topics and project names.",
        control: true,
        className: "finder-box",
        children: h("input", { type: "search", value: query.text, placeholder: "Search the decisions",
          "aria-label": "Search the decisions", onInput: (event: Event) =>
            ask({ ...query, text: (event.target as HTMLInputElement).value }) }),
      }),
      h("div", { className: "chips", role: "group", "aria-label": "Projects" }, [
        used.has(FOR_ALL) ? h(Choice, { key: "all", label: "For all", on: query.projects.includes(FOR_ALL),
          tip: "Shows the decisions that hold for every project.",
          onToggle: () => ask({ ...query, projects: toggled(query.projects, FOR_ALL) }) }) : null,
        ...data.projects.filter((project) => used.has(project.id)).map((project) => h(Choice, {
          key: project.id, label: project.name, color: project.color, on: query.projects.includes(project.id),
          tip: `Shows the decisions for ${project.name}. Press more than one to see them together.`,
          onToggle: () => ask({ ...query, projects: toggled(query.projects, project.id) }),
        })),
        h(Choice, { key: "topics", label: "Topics", className: "chip--topic", on: topicsShown,
          tip: "Shows the topics to narrow by. Pressed again, they close and no longer narrow.",
          onToggle: () => {
            setTopicsAsked(!topicsShown);
            if (topicsShown && query.topics.length > 0) ask({ ...query, topics: [] });
          } }),
      ]),
      !topicsShown ? null : h("div", { className: "chips", role: "group", "aria-label": "Topics" }, topics.map((topic) => h(Choice, {
        key: topic, label: topic, className: "chip--topic", on: query.topics.includes(topic),
        tip: `Shows the decisions filed under "${topic}".`,
        onToggle: () => ask({ ...query, topics: toggled(query.topics, topic) }),
      }))),
    ]),
    h("div", { className: "dec-bar" }, [
      data.decisions.length === 0 ? null : note("span", "How many entries the search and the filters leave.",
        { className: "dec-count" }, filtered ? `${found.length} of ${data.decisions.length}`
          : `${data.decisions.length} decisions`),
      filtered ? h(Action, { label: "Show everything", link: true, tip: "Empties the search and the filters.",
        onClick: () => ask(EVERYTHING) }) : null,
      h("span", { className: "spacer" }),
      canAdd && !adding ? h(Action, { label: "Add a decision",
        tip: "Write down something you decided, so it is followed from now on.", onClick: () => setAdding(true) })
        : null,
    ]),
    canAdd && adding ? h(Editor, { data, topics, save: "Add",
      start: { title: "", words: "", reason: "", topics: [],
        project: data.role === "owner" ? null : first?.id ?? null },
      onSave: (draft) => {
        setAdding(false);
        ask(EVERYTHING);
        actions.add({ ...draft, title: draft.title.trim() === "" ? headline(draft.words) : draft.title.trim() });
      },
      onCancel: () => setAdding(false) }) : null,
    data.decisions.length === 0 && data.done === null
      ? note("p", "Decisions stated in a chat are recorded here by themselves, and they can be added by hand.",
        { className: "empty" }, "Nothing decided yet.")
      : found.length === 0 ? note("p", "No entry has all of these words in the chosen projects and topics.",
        { className: "empty" }, "Nothing found.") : null,
    ...groups.map((group) => h("section", { key: group.name, className: "dec-group" }, [
      h("h2", { className: "quiet-head" }, note("span", "Newest first.", {}, group.name)),
      h("ul", { className: "dec-list" }, group.items.map((decision) => h(Entry, {
        key: decision.id, decision, data, clock, actions, topics, open: open === decision.id,
        onToggle: () => setOpen((current) => current === decision.id ? null : decision.id),
        onGo: go,
        onTopic: (topic) => ask({ ...EVERYTHING, topics: [topic] }),
      }))),
    ])),
    more ? h("div", { className: "dec-next", ref: sentinel }, h(Action, { label: "Show more", quiet: true,
      tip: "Draws the next ones. They also come by themselves when you scroll down.",
      onClick: () => setShown((count) => count + PAGE) })) : null,
  ]);
}
