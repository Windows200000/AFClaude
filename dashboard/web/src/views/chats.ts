// The Chats page (16_pages.md "Chats", D-519): the chats that stopped at a limit, each to continue or to leave
// (owners only: they belong to no project, D-041, D-206, D-299), and the chats AFClaude is in, each with the
// way into it (D-042). A block is filled in its project's colour, calmer than on Projects (AFClaude's own without
// one); its state is its outline and a word, and a change of state pours that colour through it once (D-547).
// The rest is behind a press. Nothing sinks or moves while a finger is on the page. Styles: styles.css, "chats".
import { rich } from "../richText.ts";
import { h, type ComponentChildren } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { pourOut } from "../flow.ts";
import { formatAge, formatFull, formatWhen } from "../format.ts";
import { join, kw, say, type Text } from "../glossary.ts";
import { motionLevel, MS } from "../motion.ts";
import { effective, ordered, split, visible, waits, type Handoff, type Rule, type Session, type SessionKind,
  type SessionState, type Stopped, type Verdict } from "./chatsModel.ts";
import type { Clock } from "./parts.ts";
import { Block, BlockButton, Blocks, PageHead, type Look } from "./shapes.ts";
import type { Role } from "./types.ts";

export type ChatsData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | {
    readonly load: "ok";
    readonly stopped: readonly Stopped[];
    readonly rules: readonly Rule[];
    readonly sessions: readonly Session[];
    readonly paused: boolean;
    /** A change that could not be saved, in plain words with a next step; it stays until dismissed. */
    readonly problem: string | null;
    /** A rule just removed, which can be put back. */
    readonly removed: Rule | null;
  };

export interface ChatsActions {
  /** null: no answer of its own any more. */
  decide(ids: readonly string[], verdict: Verdict | null): void;
  runNow(id: string): void;
  addRule(scope: Rule["scope"], match: string, verdict: Verdict): void;
  removeRule(id: number): void;
  restoreRule(): void;
  dismiss(): void;
  reload(): void;
}

/** So long without a finger or pointer on the page, then the answered stops sink. */
export const SETTLE_MS = 3000;

const STATE_TIPS: Readonly<Record<SessionState, string>> = {
  working: "It is busy right now.",
  saving: "It is writing down where it is, so that a fresh chat can go on.",
  waiting: "It waits: for an answer, for usage or for its next turn.",
  done: "Its work is over.",
  unknown: "Whether it is busy could not be read.",
};

const KIND_TIPS: Readonly<Record<SessionKind, Text>> = {
  manager: say`It is this project's ${kw("taskManager", "task-manager")}.`,
  stall: "A chat of yours stopped at a limit, which AFClaude continued.",
  review: say`A ${kw("review", "usage review")}: how your usage went.`,
};

/** A chat's state as its outline shows it (styles.css gives each its colour). */
export type Status = "wait" | "go" | "left" | "away" | SessionState;

const STATE_WORDS: Readonly<Record<SessionState, string>> = {
  working: "working",
  saving: "saving notes",
  waiting: "waiting",
  done: "finished",
  unknown: "state unknown",
};

export const stopStatus = (chat: Stopped, verdict: Verdict | null): Status => chat.remote ? "away"
  : verdict === "continue" ? "go" : verdict === "ignore" ? "left" : "wait";

/** The layer that carries the paint of a change: when `status` becomes another one, its colour pours over the
 * block and runs out into the outline (flow.ts' pourOut: by the motion setting). Nothing on the first draw. */
function Tint(props: { readonly status: Status; readonly spot: string }) {
  const layer = useRef<HTMLSpanElement | null>(null);
  const seen = useRef(props.status);
  useLayoutEffect(() => {
    if (seen.current === props.status) return;
    seen.current = props.status;
    const host = layer.current;
    // the colour as it is now: a later change must not repaint paint already on its way
    if (host !== null && typeof getComputedStyle === "function") {
      pourOut(host, getComputedStyle(host).getPropertyValue("--st").trim());
    }
  }, [props.status]);
  return h("span", { ref: layer, className: "ch-tint", "data-spot": props.spot, "aria-hidden": "true" });
}

/** "17¹⁵", "tomorrow 04": the day only when it is not today. */
function Hour(props: { readonly at: string; readonly clock: Clock }) {
  const when = formatWhen(props.at, props.clock.now, props.clock.timeZone);
  return h("span", { className: "when" }, [
    `${when.day === "today" ? "" : `${when.day} `}${when.hour}`,
    when.minutes === null ? null : h("sup", null, when.minutes),
  ]);
}

/** What an answered (or unanswerable) stop says on its right. */
export function fate(chat: Stopped, verdict: Verdict | null, paused: boolean, clock: Clock): ComponentChildren {
  if (chat.remote) return "in the Claude app";
  if (verdict === "ignore") return "left";
  if (verdict === null) return null;
  if (paused) return "continues once On";
  if (chat.now === true || Date.parse(chat.resetAt) <= Date.parse(clock.now)) return "continues now";
  return h("span", null, ["continues ", h(Hour, { at: chat.resetAt, clock })]);
}

interface StopProps {
  readonly chat: Stopped;
  /** Still in the upper group: large, with its buttons. */
  readonly upper: boolean;
  readonly open: boolean;
  readonly other: boolean;
  readonly rules: readonly Rule[];
  readonly paused: boolean;
  readonly clock: Clock;
  readonly actions: ChatsActions;
  readonly onToggle: () => void;
}

/** "Always": for this chat or its whole folder, then which answer. */
function Always(props: { readonly chat: Stopped; readonly actions: ChatsActions }) {
  const { chat, actions } = props;
  const [scope, setScope] = useState<Rule["scope"]>("session");
  const match = scope === "session" ? chat.id : chat.folder;
  const where = scope === "session" ? "this chat" : `every chat in ${chat.folder}`;
  return h("div", { className: "ch-always", role: "group", "aria-label": "A standing answer" }, [
    h("div", { className: "ch-row", role: "group", "data-one": "true", "aria-label": "For which chats" }, [
      h(BlockButton, { label: "This chat", on: scope === "session", tip: "A rule for this chat alone.",
        onPress: () => setScope("session") }),
      h(BlockButton, { label: "This folder", on: scope === "project",
        tip: `A rule for every chat in ${chat.folder} and below it.`, onPress: () => setScope("project") }),
    ]),
    h("div", { className: "ch-row" }, [
      h(BlockButton, { label: "Always continue",
        tip: say`From now on ${where} continues at its ${kw("session", "session")} end reset without asking.`,
        onPress: () => actions.addRule(scope, match, "continue") }),
      h(BlockButton, { label: "Always leave", tip: `From now on ${where} stays stopped, without asking.`,
        onPress: () => actions.addRule(scope, match, "ignore") }),
    ]),
  ]);
}

function Stop(props: StopProps) {
  const { chat, upper, open, clock, actions } = props;
  const { verdict, rule } = effective(chat, props.rules);
  const status = stopStatus(chat, verdict);
  const look: Look = props.other ? "unchosen" : "full";
  const press = (answer: Verdict): void => actions.decide([chat.id], chat.decision === answer ? null : answer);
  const answers = chat.remote ? null : [
    h(BlockButton, { key: "go", label: "Continue", on: verdict === "continue", onPress: () => press("continue"),
      tip: say`So it goes on by itself: AFClaude continues it at the ${kw("session", "session")} end reset, at any hour. Press again to take it back.` }),
    h(BlockButton, { key: "leave", label: "Leave", on: verdict === "ignore", onPress: () => press("ignore"),
      tip: "Leaves it stopped. Press again to take it back." }),
  ];
  const state = chat.remote ? "It is open in Remote Control, so AFClaude never takes it over: go on in the Claude app."
    : verdict === "continue" ? "It will be continued." : verdict === "ignore" ? "It stays stopped."
      : "It hit a limit and waits for your answer.";
  return h("div", { className: "ch-stop", "data-part": "", "data-chat": chat.id, "data-status": status }, h(Block, {
    project: null,
    bare: true,
    name: chat.title,
    tip: `${state} Press for more.`,
    onOpen: props.onToggle,
    open,
    look,
    num: upper && verdict === null && !chat.remote ? h(Hour, { at: chat.resetAt, clock }) : undefined,
    status: fate(chat, verdict, props.paused, clock) ?? "waits for you",
    buttons: upper ? answers : undefined,
    children: [
      h(Tint, { key: "tint", status, spot: chat.id }),
      !open ? null : h("div", { key: "more", className: "ch-more" }, [
        h("p", { className: "ch-folder" }, chat.folder),
        h("p", null, `Stopped ${formatAge(chat.stoppedAt, clock.now)} ago${
          rule === null ? "" : rule.scope === "project" ? `, your rule for ${rule.match}` : ", your rule for this chat"}`),
        chat.remote ? h("p", null, "Open in Remote Control: continue it in the Claude app.") : null,
        chat.remote ? null : h("div", { className: "ch-row" }, [
          upper ? null : answers,
          verdict === "ignore" || props.paused ? null : h(BlockButton, { label: "Run now",
            tip: say`Continues it at once, without waiting for the ${kw("session", "session")} end reset.`, onPress: () => actions.runNow(chat.id) }),
        ]),
        chat.remote ? null : h(Always, { chat, actions }),
      ]),
    ],
  }));
}

function Notes(props: { readonly handoff: Handoff | null }) {
  const { handoff } = props;
  if (handoff === null) return h("p", null, "It has saved no notes yet.");
  const parts = ([["Done", handoff.done], ["In the middle of", handoff.doing], ["Next", handoff.next]] as const)
    .filter(([, lines]) => lines.length > 0);
  return h("div", { className: "ch-notes" }, [
    h("p", { className: "ch-said" }, rich(handoff.summary)),
    parts.map(([name, lines]) => h("section", { key: name }, [
      h("h3", null, name),
      h("ul", null, lines.map((line) => h("li", { key: line }, rich(line)))),
    ])),
  ]);
}

function Chat(props: { readonly session: Session; readonly open: boolean; readonly other: boolean;
  readonly clock: Clock; readonly onToggle: () => void }) {
  const { session, open, clock } = props;
  const { project, url } = session;
  const name = session.kind === "manager" && project !== null && session.state !== "done" ? project.name
    : session.name;
  const done = session.state === "done";
  // a finished one is history: pressing it shows what it left; the way in is inside
  const direct = url !== null && !done;
  const external = url === null ? undefined : h(Tooltip, { control: true,
    text: "Opens this chat in Claude, in a new tab.",
    children: h("a", { className: "block-button ch-open-link", href: url, target: "_blank",
      rel: "noopener noreferrer" }, "Open in Claude ↗") });
  return h("div", { className: "ch-chat", "data-session": session.id, "data-status": session.state }, h(Block, {
    project,
    bare: true,
    ...(project === null ? {} : { marked: project.highlighted === true }),
    name,
    tip: join([KIND_TIPS[session.kind], STATE_TIPS[session.state],
      direct ? "Press to open it in Claude, in a new tab." : "Press to see what it noted."]),
    ...(direct ? { link: { href: url, external: true, onClick: () => {} } } : { onOpen: props.onToggle, open }),
    look: props.other ? "unchosen" : "full",
    line: STATE_WORDS[session.state],
    status: direct ? "Open ↗" : url === null ? "No link" : undefined,
    ...(direct ? { beside: h(BlockButton, { label: open ? "Less" : "More", open, spot: "more",
      tip: "So you can follow up: what it noted last, when it began and its name in Claude.", onPress: props.onToggle }) } : {}),
    children: [
      h(Tint, { key: "tint", status: session.state, spot: session.id }),
      !open ? null : h("div", { key: "more", className: "ch-more" }, [
        h(Notes, { handoff: session.handoff }),
        h("p", null, `Began ${formatAge(session.startedAt, clock.now)} ago (${
          formatFull(session.startedAt, clock.timeZone)}), last active ${formatAge(session.lastAt, clock.now)} ago.`),
        h("p", { className: "ch-folder" }, url === null ? `Find it in Claude by this name: ${session.claudeName}`
          : session.claudeName),
        done ? external : null,
      ]),
    ],
  }));
}

function Fold(props: { readonly title: string; readonly count: number; readonly tip: string;
  readonly children: ComponentChildren }) {
  return h("details", { className: "ch-fold" }, [
    h("summary", null, h(Tooltip, { text: props.tip, children: h("span", null, `${props.title} ${props.count}`) })),
    props.children,
  ]);
}

/** Keeps the stops where they are while the page is being used; after `SETTLE_MS` of quiet the answered ones
 * sink below the open ones, sliding. Returns the ids of the upper group. */
function useSinking(stopped: readonly Stopped[], rules: readonly Rule[]):
  { readonly upper: ReadonlySet<string>; readonly root: { current: HTMLDivElement | null } } {
  const open = (): Set<string> => new Set(stopped.filter((chat) => waits(chat, rules)).map((chat) => chat.id));
  const [upper, setUpper] = useState<ReadonlySet<string>>(open);
  const root = useRef<HTMLDivElement | null>(null);
  const from = useRef(new Map<string, number>());
  const spots = (): Map<string, number> => new Map([...root.current?.querySelectorAll<HTMLElement>("[data-chat]") ?? []]
    .map((element) => [element.dataset["chat"]!, element.getBoundingClientRect().top]));
  const wanted = open();
  const same = wanted.size === upper.size && [...wanted].every((id) => upper.has(id));
  useEffect(() => {
    if (same || typeof window === "undefined") return;
    let held = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const sink = (): void => {
      from.current = spots();
      setUpper(wanted);
    };
    const wait = (event?: Event): void => {
      if (event?.type === "pointerdown") held = true;
      if (event?.type === "pointerup" || event?.type === "pointercancel") held = false;
      clearTimeout(timer);
      if (!held) timer = setTimeout(sink, SETTLE_MS);
    };
    const events = ["pointerdown", "pointerup", "pointercancel", "pointermove", "keydown", "scroll"];
    for (const name of events) window.addEventListener(name, wait, { capture: true, passive: true });
    wait();
    return () => {
      clearTimeout(timer);
      for (const name of events) window.removeEventListener(name, wait, { capture: true });
    };
  });
  useLayoutEffect(() => {
    const before = from.current;
    from.current = new Map();
    if (before.size === 0 || motionLevel() === "off" || motionLevel() === "minimal") return;
    for (const [id, top] of spots()) {
      const moved = (before.get(id) ?? top) - top;
      const element = root.current?.querySelector<HTMLElement>(`[data-chat="${id}"]`);
      if (moved !== 0 && typeof element?.animate === "function") {
        element.animate([{ transform: `translateY(${moved}px)` }, { transform: "none" }],
          { duration: MS.pop, easing: "cubic-bezier(0.2, 0.8, 0.25, 1)" });
      }
    }
  }, [upper]);
  return { upper, root };
}

type Loaded = Extract<ChatsData, { load: "ok" }>;

function Page(props: { readonly data: Loaded; readonly actions: ChatsActions; readonly clock: Clock;
  readonly role: Role; readonly projects: readonly string[] }) {
  const { data, actions, clock } = props;
  const owner = props.role === "owner";
  const stopped = owner ? data.stopped : [];
  const [opened, setOpened] = useState<string | null>(null);
  const toggle = (id: string): void => setOpened((now) => now === id ? null : id);
  const { upper, root } = useSinking(stopped, data.rules);
  const listed = ordered(stopped, upper);
  const waiting = stopped.filter((chat) => waits(chat, data.rules)).map((chat) => chat.id);
  const { open, done } = split(visible(data.sessions, props.role, props.projects));
  const rules = owner ? data.rules : [];
  const among = (ids: readonly string[], id: string): boolean => opened !== null && opened !== id
    && ids.includes(opened);
  const chats = (list: readonly Session[]): ComponentChildren => h(Blocks, { kind: "column", choice: true },
    list.map((session) => h(Chat, { key: session.id, session, clock, open: opened === session.id,
      other: among(list.map((item) => item.id), session.id), onToggle: () => toggle(session.id) })));
  return h("div", { className: "chats", ref: root }, [
    h(PageHead, {
      title: "Chats",
      ...(owner ? { tip: "Your chats stopped at a limit to decide on, and the chats AFClaude is in." } : {}),
      ...(waiting.length > 1 ? { action: { label: "Continue all",
        tip: "Continues every chat that waits for your answer.",
        onPress: () => actions.decide(waiting, "continue") } } : {}),
    }),
    data.problem === null || !owner ? null : h("div", { className: "ch-problem", role: "alert", "data-part": "" }, [
      h("span", null, data.problem),
      h(Tooltip, { control: true, text: "Puts this notice away.",
        children: h("button", { type: "button", className: "button button--quiet", onClick: actions.dismiss },
          "Dismiss") }),
    ]),
    listed.length === 0 && open.length === 0
      ? h("p", { className: "ch-empty" }, "Nothing stopped, nothing running.") : null,
    listed.length === 0 ? null : h(Blocks, { kind: "column", choice: true, className: "ch-stops" },
      listed.map((chat) => h(Stop, { key: chat.id, chat, upper: upper.has(chat.id), open: opened === chat.id,
        other: among(listed.map((item) => item.id), chat.id), rules: data.rules, paused: data.paused, clock, actions,
        onToggle: () => toggle(chat.id) }))),
    open.length === 0 ? null : h("section", null, [
      h("h2", { className: "ch-h" }, "Running"),
      chats(open),
    ]),
    done.length === 0 ? null : h(Fold, { title: "Finished", count: done.length,
      tip: "To look back: chats whose work is over, the latest first.", children: chats(done) }),
    rules.length === 0 && (!owner || data.removed === null) ? null : h(Fold, { title: "Standing answers", count: rules.length,
      tip: "Your standing answers: they hold for every later stop, without asking.",
      children: h(Blocks, { kind: "column" }, [
        ...rules.map((rule) => {
          const goes = rule.decision === "continue";
          const match = rule.scope === "project" ? rule.match
            : data.stopped.find((chat) => chat.id === rule.match)?.title ?? "one chat";
          return h("div", { key: rule.id, className: "ch-rule", "data-part": "", "data-status": goes ? "go" : "left" }, h(Block, {
            project: null, name: match,
            tip: `${goes ? "Always continued" : "Always left stopped"}: ${
              rule.scope === "project" ? "every chat in this folder" : "this chat"}.`,
            line: goes ? "Always continue" : "Always leave",
            beside: h(BlockButton, { label: "Remove", tip: "From now on you are asked again.",
              onPress: () => actions.removeRule(rule.id) }) }));
        }),
        data.removed === null ? null : h("div", { key: "undo", className: "ch-undo", role: "status", "data-part": "" }, [
          h("span", null, "Answer removed."),
          h(Tooltip, { control: true, text: "Brings your standing answer back.", children: h("button", { type: "button",
            className: "button button--quiet", onClick: actions.restoreRule }, "Undo") }),
        ]),
      ]) }),
  ]);
}

export function ChatsPage(props: { readonly data: ChatsData; readonly actions: ChatsActions; readonly clock: Clock;
  readonly role: Role;
  /** The projects of someone who is not an owner. */
  readonly projects: readonly string[] }) {
  const { data } = props;
  if (data.load === "ok") return h(Page, { ...props, data });
  return h("div", { className: "chats" }, [
    h(PageHead, { title: "Chats" }),
    data.load === "loading" ? h("p", { className: "ch-empty", role: "status" }, "Loading…")
      : h("div", { className: "ch-problem", role: "alert", "data-part": "" }, [
        h("span", null, "The chats could not be loaded. Is the server up?"),
        h(Tooltip, { control: true, text: "Asks the server once more.",
          children: h("button", { type: "button", className: "button button--quiet", onClick: props.actions.reload },
            "Try again") }),
      ]),
  ]);
}
