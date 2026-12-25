// The History page (under Settings, F12): who changed what and when, newest first, and the way to take a change
// back where it can be (D-075). What can be undone, and what that does, is the server's answer for each record.
import { h } from "preact";
import { useState } from "preact/hooks";
import { AppIcon } from "../components/appIcon.ts";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark, paintedClass, paintedLine } from "../components/marked.ts";
import { formatAge, formatFull } from "../format.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { themed, type Clock } from "./parts.ts";
import { actorsOf, byDay, KIND_WORDS, matching, projectsOf, visible, type ActorKind, type Change,
  type Undoing,
  type HistoryProject } from "./historyModel.ts";
import type { Role } from "./types.ts";

export type HistoryData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | { readonly load: "ok"; readonly changes: readonly Change[];
    /** There are older ones to ask for, and whether they are on their way. */
    readonly older: boolean; readonly fetching: boolean;
    readonly undoing: Readonly<Record<string, Undoing>> };

export interface HistoryActions {
  reload(): void;
  older(): void;
  /** `overwrite`: the reader was told of a later change and takes it back all the same. */
  undo(id: string, overwrite: boolean): void;
}

const KIND_TIPS: Readonly<Record<ActorKind, string>> = {
  person: "Someone signed in made it.",
  chat: "A Claude chat made it while it worked.",
  app: "AFClaude made it by itself, with no one asking.",
};

/** Told apart by shape as well as colour (C5): a round letter, a speech bubble, AFClaude's own mark. */
function Mark(props: { readonly kind: ActorKind; readonly name: string }) {
  return h("span", { className: `hi-mark hi-mark--${props.kind}`, "aria-hidden": "true" },
    props.kind === "app" ? h(AppIcon, null) : props.kind === "person" ? props.name.slice(0, 1) : "");
}

function timeOf(at: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit" }).format(new Date(at));
}

/** "10m ago", and "just now" under a minute. */
function agoWords(at: string, now: string): string {
  const age = formatAge(at, now);
  return age === "now" ? "just now" : `${age} ago`;
}

function Values(props: { readonly change: Change }) {
  const { detail } = props.change;
  if (detail.kind === "secret") {
    return note("p", "Passwords, tokens and keys are never kept here, so only the fact of the change shows.",
      { className: "hi-muted" }, "It changed. The value is never shown.");
  }
  return h("dl", { className: "hi-values" }, ([["Before", detail.before], ["After", detail.after]] as const).map(([word, value]) =>
    h("div", { key: word }, [h("dt", null, word), h("dd", null, value)])));
}

function Press(props: { readonly tip: Text; readonly label: string; readonly quiet?: boolean;
  readonly onPress: () => void; readonly open?: boolean }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button",
    className: props.quiet === true ? "button button--quiet" : "button",
    ...(props.open === undefined ? {} : { "aria-expanded": props.open ? "true" : "false" }), onClick: props.onPress },
  props.label) });
}

function TakeBack(props: { readonly change: Change; readonly clock: Clock; readonly undoing: Undoing | undefined;
  readonly actions: HistoryActions }) {
  const { change, clock, undoing, actions } = props;
  const [asking, setAsking] = useState(false);
  const { undo, undone, since } = change;
  if (undone !== null) {
    return note("p", `It was taken back on ${formatFull(undone.at, clock.timeZone)}. That is a change of its own.`,
      { className: "hi-done", role: "status" }, `Undone by ${undone.by} ${agoWords(undone.at, clock.now)}`);
  }
  if (!undo.can) return note("p", "So there is no button to take it back here.", { className: "hi-muted" }, undo.why);
  if (undoing?.state === "running") {
    return note("p", "The server is putting it back. You can go on reading.", { className: "hi-muted",
      role: "status" }, "Undoing…");
  }
  const overwrite = since !== null;
  const later = since === null ? null
    : `Changed again since: now ${since.value}, by ${since.by}, ${agoWords(since.at, clock.now)}.`;
  return h("div", { className: "hi-undo" }, [
    undoing === undefined ? null : h("div", { role: "alert" }, note("p",
      "Nothing was changed by the try: it is still as this change left it.", { className: "hi-bad" },
      `Undo failed. ${undoing.why}`)),
    later === null ? null : note("p", "Undoing this would also throw away that later change.",
      { className: "hi-warn" }, later),
    h(Press, { label: undoing === undefined ? "Undo…" : "Try undo again…", quiet: true, open: asking,
      tip: "Shows first what taking it back would do. Nothing changes yet.", onPress: () => setAsking(!asking) }),
    !asking ? null : h("div", { className: "hi-ask" }, [
        h("p", { className: "hi-does" },
          overwrite ? `${undo.does} The later change is lost.` : undo.does),
        h("div", { className: "hi-buttons" }, [
          h(Press, { label: overwrite ? "Overwrite it" : "Take it back",
            tip: overwrite ? "Puts the old value back over the later one. This is noted here as a new change."
              : "Puts it back. This is noted here as a new change.",
            onPress: () => { setAsking(false); actions.undo(change.id, overwrite); } }),
          h(Press, { label: "Keep it", quiet: true, tip: "Closes this and leaves everything as it is now.",
            onPress: () => setAsking(false) }),
        ]),
      ]),
  ]);
}

function Item(props: { readonly change: Change; readonly clock: Clock; readonly undoing: Undoing | undefined;
  readonly actions: HistoryActions }) {
  const { change, clock } = props;
  const { actor, project } = change;
  const tip = `${KIND_TIPS[actor.kind]} ${formatFull(change.at, clock.timeZone)}, your time. `
    + "Press for before, after and undo.";
  const state = change.undone !== null ? "Undone" : props.undoing?.state === "running" ? "Undoing…"
    : props.undoing?.state === "failed" ? "Undo failed" : change.since !== null ? "Changed again since" : null;
  return h("li", { ...themed(`hi-item${paintedClass(project)}`, project), "data-change": change.id }, [paintedLine(project), h("details", null, [
    h("summary", null, note("span", tip, { className: "hi-row" }, [
      h(Mark, { kind: actor.kind, name: actor.name }),
      h("span", { className: "hi-main" }, [
        h("span", { className: change.undone === null ? "hi-say" : "hi-say hi-say--undone" }, change.say),
        h("span", { className: "hi-facts" }, [
          h("span", { className: "hi-who" }, actor.kind === "chat" ? `${KIND_WORDS.chat}: ${actor.name}` : actor.name),
          h("span", null, timeOf(change.at, clock.timeZone)),
          project === null ? h("span", null, "No project") : h("span", { className: "tag tag--project" }, project.name),
          state === null ? null : h("strong", { className: "hi-state" }, state),
        ]),
      ]),
    ])),
    h("div", { className: "hi-body" }, [
      h(Values, { change }),
      h(TakeBack, { change, clock, undoing: props.undoing, actions: props.actions }),
    ]),
  ])]);
}

interface Chip {
  readonly id: string;
  readonly name: string;
  readonly project: HistoryProject | null;
}

function Chips(props: { readonly label: string; readonly items: readonly Chip[]; readonly on: string | null;
  readonly all: string; readonly tip: (name: string) => string; readonly choose: (id: string | null) => void }) {
  if (props.items.length < 2) return null;
  return h("div", { className: "chips", role: "group", "data-one": true, "aria-label": props.label },
    [null, ...props.items].map((item) => h(Tooltip, { key: item?.id ?? "", control: true,
      text: item === null ? props.all : props.tip(item.name),
      children: h("button", { type: "button", "aria-pressed": (item?.id ?? null) === props.on,
        ...themed(`chip flow${litClass(item?.project ?? null)}`, item?.project ?? null),
        onClick: () => props.choose(item?.id ?? null) },
        [item?.name ?? (props.label === "Who" ? "Everyone" : "All projects"), litMark(item?.project ?? null)]) })));
}

export function HistoryPage(props: { readonly data: HistoryData; readonly actions: HistoryActions;
  readonly clock: Clock; readonly role: Role;
  /** The projects of someone who is not an owner. */
  readonly projects: readonly string[];
  readonly search?: string }) {
  const { data, clock, actions } = props;
  const [text, setText] = useState(props.search ?? "");
  const [actor, setActor] = useState<string | null>(null);
  const [project, setProject] = useState<string | null>(null);
  if (data.load === "loading") {
    return h("div", { className: "history" },
      h("p", { className: "hi-muted", role: "status" }, "Loading…"));
  }
  if (data.load === "failed") {
    return h("div", { className: "history" }, h("div", { className: "hi-failed", role: "alert" }, [
      note("p", "So that no old list passes for the whole story, nothing is shown.", {},
        "The history could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", quiet: true, tip: "Asks the server once more.", onPress: actions.reload }),
    ]));
  }
  const changes = visible(data.changes, props.role, props.projects);
  if (changes.length === 0 && !data.older) {
    return h("div", { className: "history" }, note("p",
      "Every change made here shows up in this list, with who made it and when.", { className: "hi-muted" },
      "Nothing has been changed yet"));
  }
  const actors = actorsOf(changes);
  const projects = projectsOf(changes);
  const query = { text, actor: actor !== null && actors.includes(actor) ? actor : null,
    project: projects.some((item) => item.id === project) ? project : null };
  const found = matching(changes, query);
  return h("div", { className: "history" }, [
    h(Tooltip, { control: true, text: "Narrows the list to changes with these words, names or values in them.",
      children: h("input", { type: "search", className: "hi-search", "aria-label": "Search the history",
        placeholder: "Search", value: text,
        onInput: (event: Event) => setText((event.target as HTMLInputElement).value) }) }),
    h(Chips, { label: "Who", on: query.actor, choose: setActor,
      items: actors.map((name) => ({ id: name, name, project: null })),
      all: "Shows the changes of everyone.", tip: () => "Shows only the changes made by the one named on this button." }),
    h(Chips, { label: "Which project", on: query.project, choose: setProject,
      items: projects.map((item) => ({ id: item.id, name: item.name, project: item })),
      all: "Shows the changes of every project, and those of none.",
      tip: (name) => `Shows only the changes of ${name}.` }),
    found.length > 0 ? null : note("p", data.older
      ? "Only the changes loaded so far were searched. Older ones can be asked for below."
      : "Try fewer words, or choose everyone and all projects.", { className: "hi-muted", role: "status" },
      "Nothing found"),
    ...byDay(found, clock.now, clock.timeZone).map((group) => h("section", { key: group.day }, [
      h("h2", null, note("span", "The changes of this day, the latest first.", {}, group.day)),
      h("ul", { className: "hi-list" }, group.changes.map((change) => h(Item, { key: change.id, change, clock,
        undoing: data.undoing[change.id], actions }))),
    ])),
    !data.older ? null : data.fetching
      ? h("p", { className: "hi-muted", role: "status" }, "Loading older changes…")
      : h(Press, { label: "Show older", quiet: true, tip: "Asks for the changes before the last one here.",
        onPress: actions.older }),
  ]);
}
