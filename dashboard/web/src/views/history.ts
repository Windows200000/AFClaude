// The History page (under Settings, F12; 16_pages.md "History"): a search, then the days. A change is a square
// in its project's colour with who made it, one sentence, the old value drained and the new one filled, and Undo
// (D-075). Several changes by one person or chat within an hour are one row. What can be undone, and what that
// does, is the server's answer for each record.
import { h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { AppIcon } from "../components/appIcon.ts";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark } from "../components/marked.ts";
import { formatAge, formatFull } from "../format.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { ProjectTag, themed, type Clock } from "./parts.ts";
import { Chip, PageHead } from "./shapes.ts";
import { actorsOf, bursts, byDay, KIND_WORDS, matching, projectsOf, type ActorKind, type Change,
  type Undoing } from "./historyModel.ts";

export type HistoryData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | { readonly load: "ok"; readonly changes: readonly Change[];
    /** There are older ones to ask for, and whether they are on their way. */
    readonly older: boolean; readonly fetching: boolean;
    /** The words the server was searched for, and whether it stopped before the oldest changes. */
    readonly query?: string; readonly stopped?: boolean;
    readonly undoing: Readonly<Record<string, Undoing>> };

export interface HistoryActions {
  reload(): void;
  older(): void;
  /** Has the server search all changes; left out, only those here are narrowed down. */
  search?(text: string): void;
  /** `overwrite`: the reader was told of a later change and takes it back all the same. */
  undo(id: string, overwrite: boolean): void;
}

const KIND_TIPS: Readonly<Record<ActorKind, string>> = {
  person: "Someone signed in made it.",
  chat: "A Claude chat made it while it worked.",
  app: "AFClaude made it by itself, with no one asking.",
};

/** Who made it, on the project's colour: an initial, a speech bubble for a Claude chat, AFClaude's mark. */
function Square(props: { readonly change: Change; readonly clock: Clock; readonly project: Change["project"] }) {
  const { change, clock, project } = props;
  const { actor } = change;
  const who = actor.kind === "chat" ? `${KIND_WORDS.chat}: ${actor.name}` : actor.name;
  // a chat's name holds words with explanations of their own: it is said in the opened change
  const named = actor.kind === "person" ? `${actor.name}. ` : "";
  return note("span", `${named}${KIND_TIPS[actor.kind]} ${formatFull(change.at, clock.timeZone)}, your time.`,
    { ...themed(`hi-square hi-square--${actor.kind}${litClass(project)}`, project), role: "img", "aria-label": who }, [
      h("span", { className: `hi-mark hi-mark--${actor.kind}`, "aria-hidden": "true" },
        actor.kind === "app" ? h(AppIcon, null) : actor.kind === "person" ? actor.name.slice(0, 1) : ""),
      litMark(project),
    ]);
}

/** "10m ago", and "just now" under a minute. */
function agoWords(at: string, now: string): string {
  const age = formatAge(at, now);
  return age === "now" ? "just now" : `${age} ago`;
}

const sinceWords = (since: NonNullable<Change["since"]>, clock: Clock): string =>
  `Changed again since: now ${since.value}, by ${since.by}, ${agoWords(since.at, clock.now)}.`;

/** The old value drained, the new one filled; taking it back runs the paint from the new into the old. */
function Values(props: { readonly change: Change; readonly back: boolean }) {
  const { detail, project } = props.change;
  if (detail.kind !== "values") return null;
  return h("span", { ...themed("hi-values", project), "data-one": true },
    ([["Before", detail.before, props.back], ["After", detail.after, !props.back]] as const).map(([word, value, on]) =>
      note("span", word === "Before" ? "How it was before, to compare." : "How it is since the change.", { key: word, className: "hi-value flow", "data-on": on ? "true" : "false" },
        [h("span", { className: "unseen" }, `${word}: `), value])));
}

function Press(props: { readonly tip: Text; readonly label: string; readonly quiet?: boolean;
  readonly onPress: () => void; readonly open?: boolean; readonly name?: string; readonly spot?: string }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button",
    className: props.quiet === true ? "button button--quiet" : "button",
    ...(props.name === undefined ? {} : { "aria-label": props.name }),
    "data-spot": props.spot,
    ...(props.open === undefined ? {} : { "aria-expanded": props.open ? "true" : "false" }), onClick: props.onPress },
  props.label) });
}

/** What undoing would do, and what it would lose, before anything is done. */
function Ask(props: { readonly change: Change; readonly clock: Clock; readonly undoes: string;
  readonly actions: HistoryActions; readonly close: () => void }) {
  const { change, clock, close } = props;
  const { since } = change;
  const overwrite = since !== null;
  return h("div", { className: "hi-ask", "data-part": "" }, [
    since === null ? null : note("p", "Undoing this would also throw away that later change.", { className: "hi-warn" },
      sinceWords(since, clock)),
    h("p", { className: "hi-does" }, overwrite ? `${props.undoes} The later change is lost.` : props.undoes),
    h("div", { className: "hi-buttons" }, [
      h(Press, { label: overwrite ? "Overwrite it" : "Take it back",
        tip: overwrite ? "Puts the old value back over the later one. This is noted here as a new change."
          : "Puts it back. This is noted here as a new change.",
        onPress: () => { close(); props.actions.undo(change.id, overwrite); } }),
      h(Press, { label: "Keep it", quiet: true, tip: "Closes this and leaves everything as it is now.",
        onPress: close }),
    ]),
  ]);
}

/** Time, who, project, and why there is nothing to take back. */
function Details(props: { readonly change: Change; readonly clock: Clock }) {
  const { change, clock } = props;
  const { actor, project, undo, undone } = change;
  return h("div", { className: "hi-body" }, [
    h("p", { className: "hi-facts" }, [
      h("span", null, formatFull(change.at, clock.timeZone)),
      h("span", null, actor.kind === "chat" ? `${KIND_WORDS.chat}: ${actor.name}` : actor.name),
      project === null ? h("span", null, "No project") : h(ProjectTag, { project }),
    ]),
    change.detail.kind !== "secret" ? null : note("p",
      "Passwords, tokens and keys are never kept here, so only the fact of the change shows.", {},
      "It changed. The value is never shown."),
    undone === null ? null : note("p", `It was taken back on ${formatFull(undone.at, clock.timeZone)}. That is a change of its own.`,
      {}, `Undone by ${undone.by} ${agoWords(undone.at, clock.now)}`),
    undone !== null || change.since === null ? null : note("p", "The same thing was changed again after this.",
      {}, sinceWords(change.since, clock)),
    undone !== null || undo.can ? null : note("p", "So there is no button to take it back here.", {}, undo.why),
  ]);
}

function Item(props: { readonly change: Change; readonly clock: Clock; readonly undoing: Undoing | undefined;
  readonly actions: HistoryActions }) {
  const { change, clock, undoing } = props;
  const { project, undo, undone, since } = change;
  const [asking, setAsking] = useState(false);
  const running = undoing?.state === "running";
  const failed = undoing?.state === "failed" ? undoing : null;
  const can = undone === null && !running && undo.can;
  return h("li", { className: "hi-item", "data-change": change.id }, [
    h(Square, { change, clock, project }),
    h("div", { className: "hi-main" }, [
      h("details", null, [
        h("summary", null, note("span", `${formatFull(change.at, clock.timeZone)}, your time. Press for the details.`,
          { className: undone === null ? "hi-say" : "hi-say hi-say--undone" }, change.say)),
        h(Details, { change, clock }),
      ]),
      h(Values, { change, back: undone !== null || running }),
    ]),
    h("span", { className: "hi-side" }, [
      running ? h(Chip, { tone: "plain", children: "Undoing…" })
        : undone !== null ? h(Chip, { tone: "plain", children: "Undone" })
          : since !== null ? h(Chip, { tone: "warn", tip: "The same thing was changed again after this.", children: "Changed again" })
            : null,
      !can ? null : h(Press, { label: failed === null ? "Undo" : "Try again", quiet: true, open: asking,
        spot: `undo ${change.id}`,
        name: `${failed === null ? "Undo" : "Try undo again"}: ${change.say}`,
        tip: "Shows first what taking it back would do. Nothing changes yet.", onPress: () => setAsking(!asking) }),
    ]),
    failed === null || running ? null : h("div", { className: "hi-wide", role: "alert" }, note("p",
      "Nothing was changed by the try: it is still as this change left it.", { className: "hi-bad" },
      `Undo failed. ${failed.why}`)),
    !asking || !can || !undo.can ? null : h("div", { className: "hi-wide" },
      h(Ask, { change, clock, undoes: undo.does, actions: props.actions, close: () => setAsking(false) })),
  ]);
}

/** Several changes by one person or chat within an hour: one row with their number, each inside it. */
function Burst(props: { readonly changes: readonly Change[]; readonly clock: Clock;
  readonly undoing: Readonly<Record<string, Undoing>>; readonly actions: HistoryActions }) {
  const { changes, clock } = props;
  const first = changes[0]!;
  const project = changes.every((change) => change.project?.id === first.project?.id) ? first.project : null;
  // something under way or gone wrong is never folded away
  const busy = changes.some((change) => props.undoing[change.id] !== undefined);
  return h("li", { className: "hi-item hi-burst" }, [
    h(Square, { change: first, clock, project }),
    h("details", { className: "hi-main", ...(busy ? { open: true } : {}) }, [
      h("summary", null, note("span", "Made within an hour. Press to see each.", { className: "hi-say" },
        `${changes.length} changes by ${first.actor.name}`)),
      h("ul", { className: "hi-list" }, changes.map((change) => h(Item, { key: change.id, change, clock,
        undoing: props.undoing[change.id], actions: props.actions }))),
    ]),
  ]);
}

export function HistoryPage(props: { readonly data: HistoryData; readonly actions: HistoryActions;
  readonly clock: Clock; readonly search?: string }) {
  const { data, clock, actions } = props;
  const [text, setText] = useState(props.search ?? "");
  const page = (...children: ComponentChildren[]) => h("div", { className: "history" },
    [h(PageHead, { title: "History" }), ...children]);
  if (data.load === "loading") return page(h("p", { className: "hi-muted", role: "status" }, "Loading…"));
  if (data.load === "failed") {
    return page(h("div", { className: "hi-failed", role: "alert" }, [
      note("p", "So that no old list passes for the whole story, nothing is shown.", {},
        "The history could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", quiet: true, tip: "Asks the server once more.", onPress: actions.reload }),
    ]));
  }
  const { changes } = data;
  if (changes.length === 0 && !data.older && (data.query ?? "") === "") {
    return page(note("p", "Every change made here shows up in this list, with who made it and when.",
      { className: "hi-muted" }, "Nothing changed yet."));
  }
  const found = matching(changes, { text, actor: null, project: null });
  return page(
    h(Tooltip, { control: true, text: "Narrows the list to changes with these words in them: what, a value, a name or a project.",
      children: h("input", { type: "search", className: "hi-search", "aria-label": "Search the history",
        placeholder: "Search, a name or a project", list: "hi-offers", autocomplete: "off", value: text,
        onInput: (event: Event) => {
          const value = (event.target as HTMLInputElement).value;
          setText(value);
          actions.search?.(value);
        } }) }),
    h("datalist", { id: "hi-offers" }, [...actorsOf(changes), ...projectsOf(changes).map((item) => item.name)]
      .map((name) => h("option", { key: name, value: name }))),
    found.length > 0 ? null : note("p", data.older
      ? "Only the changes loaded so far were searched. Older ones can be asked for below."
      : "Try fewer words.", { className: "hi-muted", role: "status" }, "Nothing found"),
    data.stopped !== true || (data.query ?? "") === "" || found.length === 0 ? null
      : h("p", { className: "hi-muted", role: "status" }, "Older changes have not been searched yet."),
    ...byDay(found, clock.now, clock.timeZone).map((group) => h("section", { key: group.day }, [
      h("h2", null, note("span", "The changes of this day, the latest first.", {}, group.day)),
      h("ul", { className: "hi-list" }, bursts(group.changes).map((run) => run.length === 1
        ? h(Item, { key: run[0]!.id, change: run[0]!, clock, undoing: data.undoing[run[0]!.id], actions })
        : h(Burst, { key: `burst ${run.at(-1)!.id}`, changes: run, clock, undoing: data.undoing, actions }))),
    ])),
    !data.older ? null : data.fetching
      ? h("p", { className: "hi-muted", role: "status" }, "Loading older changes…")
      : h(Press, { label: "Show older", quiet: true, tip: "Asks for the changes before the last one here.",
        onPress: actions.older }),
  );
}
