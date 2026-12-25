// The Sessions page (under Settings, F6): every Claude chat AFClaude started or continued, the ones still there
// first, with the way into each (D-042) and the notes it saved last (D-328). Nothing is started or stopped here.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull } from "../format.ts";
import { kw, say, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { themed, type Clock } from "./parts.ts";
import { KIND_WORDS, projectsOf, split, STATE_WORDS, visible, type Handoff, type Session, type SessionKind,
  type SessionState } from "./sessionsModel.ts";
import type { Role } from "./types.ts";

export type SessionsData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | { readonly load: "ok"; readonly sessions: readonly Session[] };

export interface SessionsActions {
  reload(): void;
}

const KIND_TIPS: Readonly<Record<SessionKind, Text>> = {
  manager: say`This chat is its project's ${kw("taskManager", "task-manager")}: open it to see what happens there.`,
  stall: say`A ${kw("stalled", "stalled chat")} of yours that AFClaude continued. It belongs to no project, so only owners see it.`,
  review: say`A ${kw("review", "usage review")}: it looks back at how your usage went. It is about no single project.`,
};

const STATE_TIPS: Readonly<Record<SessionState, Text>> = {
  working: "It is busy right now. You can open it and read along.",
  saving: say`It writes down where it is, so that a fresh chat can go on with a small ${kw("context", "context")}.`,
  waiting: "It is still there but does nothing now: it waits for an answer, for usage or for its next turn.",
  done: "Its work is over. It was put into Claude's archive, so that your list there stays short.",
};

/** The state's colour; the word says the same (C5). */
const STATE_LEVELS: Readonly<Record<SessionState, string>> =
  { working: "warn", saving: "info", waiting: "info", done: "ok" };

function When(props: { readonly word: string; readonly tip: string; readonly at: string; readonly clock: Clock }) {
  const { at, clock } = props;
  return note("span", `${props.tip}: ${formatFull(at, clock.timeZone)}, in your time zone.`, {},
    `${props.word} ${formatAge(at, clock.now)} ago`);
}

const PARTS = [
  { id: "done", name: "Done", tip: "What it finished before saving these notes." },
  { id: "doing", name: "In the middle of", tip: "What was begun and not finished, so the next chat picks it up." },
  { id: "next", name: "Next", tip: "What it meant to do after that." },
] as const;

function Notes(props: { readonly handoff: Handoff | null; readonly clock: Clock }) {
  const { handoff, clock } = props;
  if (handoff === null) {
    return note("p", "Without them there is nothing to read here; the chat itself still has everything.",
      { className: "se-muted" }, "It has saved no notes yet");
  }
  const lists = PARTS.filter((part) => handoff[part.id].length > 0);
  return h("div", { className: "se-notes" }, [
    note("p", `The latest notes it saved for the chat that goes on, ${formatFull(handoff.at, clock.timeZone)}.`,
      { className: "se-summary" }, handoff.summary),
    lists.length === 0 ? null : h("details", { className: "se-fold" }, [
      h("summary", null, h(Tooltip, { text: "The full lists: what is done, begun and next. Press to open or close.",
        children: h("span", null, "All its notes") })),
      ...lists.map((part) => h("section", { key: part.id }, [
        h("h4", null, note("span", part.tip, {}, part.name)),
        h("ul", null, handoff[part.id].map((line) => h("li", { key: line },
          note("span", part.tip, {}, line)))),
      ])),
    ]),
  ]);
}

function Open(props: { readonly session: Session }) {
  const { session } = props;
  if (session.url === null) {
    return note("p", "Claude gave no address for it, for instance because remote control is off for this kind of chat. So it can't be opened from here.",
      { className: "se-muted se-nolink" }, "No link to open it");
  }
  return h(Tooltip, { control: true,
    text: "Opens this chat in Claude, in a new tab, where you can read it and write to it.",
    children: h("a", { className: "button button--quiet se-open", href: session.url, target: "_blank",
      rel: "noopener noreferrer" }, "Open in Claude") });
}

function Item(props: { readonly session: Session; readonly clock: Clock }) {
  const { session, clock } = props;
  const { project } = session;
  return h("li", { ...themed("se-item", project), "data-session": session.id }, [
    h("h3", null, note("span", say`One ${kw("session", "session")} of Claude, named by what it is for.`, {},
      session.name)),
    h("p", { className: "se-facts" }, [
      note("span", STATE_TIPS[session.state], { className: `se-state status-${STATE_LEVELS[session.state]}` },
        STATE_WORDS[session.state]),
      note("span", KIND_TIPS[session.kind], {}, KIND_WORDS[session.kind]),
      project === null
        ? note("span", "It is not part of any project, so it wears the app's own colour.", { className: "tag" },
          "No project")
        : note("span", "The project this chat works for, known by its colour.",
          { className: "tag tag--project" }, project.name),
    ]),
    h("p", { className: "se-times" }, [
      h(When, { word: "Started", tip: "When AFClaude started or first continued it", at: session.startedAt, clock }),
      h(When, { word: "Last active", tip: "When it last did something", at: session.lastAt, clock }),
    ]),
    note("p", "How Claude lists it, to find it there yourself.", { className: "se-muted se-claude" },
      session.claudeName),
    h(Notes, { handoff: session.handoff, clock }),
    h(Open, { session }),
  ]);
}

export function SessionsPage(props: { readonly data: SessionsData; readonly actions: SessionsActions;
  readonly clock: Clock; readonly role: Role;
  /** The projects of someone who is not an owner. */
  readonly projects: readonly string[] }) {
  const { data, clock } = props;
  const [chosen, setChosen] = useState<string | null>(null);
  if (data.load === "loading") {
    return h("div", { className: "sessions" },
      note("p", "The list of chats is on its way.", { className: "se-muted", role: "status" }, "Loading…"));
  }
  if (data.load === "failed") {
    return h("div", { className: "sessions" }, h("div", { className: "se-failed", role: "alert" }, [
      note("p", "So that no old list passes for how things are now, nothing is shown.", {},
        "The sessions could not be loaded. Is the server up?"),
      h(Tooltip, { control: true, text: "Asks the server once more.",
        children: h("button", { type: "button", className: "button button--quiet", onClick: props.actions.reload },
          "Try again") }),
    ]));
  }
  const sessions = visible(data.sessions, props.role, props.projects);
  if (sessions.length === 0) {
    return h("div", { className: "sessions" }, note("p",
      say`Each chat AFClaude starts shows here, from its first ${kw("run", "next run")} on.`,
      { className: "se-muted" }, "No sessions yet"));
  }
  const projects = projectsOf(sessions);
  const project = projects.find((item) => item.id === chosen) ?? null;
  const { open, done } = split(sessions, project?.id ?? null);
  return h("div", { className: "sessions" }, [
    projects.length < 2 ? null : h("div", { className: "chips", role: "group", "data-one": true, "aria-label": "Which project" },
      [null, ...projects].map((item) => h(Tooltip, { key: item?.id ?? "", control: true,
        text: item === null ? "Shows the chats of every project, and those of none."
          : `Shows only the chats of ${item.name}.`,
        children: h("button", { type: "button", "aria-pressed": item === project,
          ...themed("chip flow", item), onClick: () => setChosen(item?.id ?? null) }, item?.name ?? "All") }))),
    open.length === 0
      ? note("p", "No chat is working or waiting at the moment. Finished ones are below.",
        { className: "se-muted" }, "Nothing is running")
      : h("ul", { className: "se-list" }, open.map((session) => h(Item, { key: session.id, session, clock }))),
    done.length === 0 ? null : h("details", { className: "se-fold se-done" }, [
      h("summary", null, h(Tooltip, { text: "The chats whose work is over, the latest first. Press to open or close.",
        children: h("span", null, `Finished (${done.length})`) })),
      h("ul", { className: "se-list" }, done.map((session) => h(Item, { key: session.id, session, clock }))),
    ]),
  ]);
}
