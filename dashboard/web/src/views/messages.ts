// Messages to a project's task-manager (design F14, D-178, D-324): bubbles, one per message
// (D-387), the thread card with its reply field, and the list and the send state at the message box. A
// message still waiting shows yellow, also one kept for the next run (D-378).
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { messageTip, note, threadTip, tip } from "./explain.ts";
import { formatAge } from "../format.ts";
import { Age, Field, themed, ProjectTag, WhenText, type Clock } from "./parts.ts";
import { saying, type Message, type Project, type Thread } from "./types.ts";

/** The index of the first message with no reply after it (= length when the last is a reply). */
export function firstUnanswered(messages: readonly Message[]): number {
  let index = messages.length;
  while (index > 0 && messages[index - 1]?.from === "you") index -= 1;
  return index;
}

function MessageState(props: { readonly message: Message; readonly clock: Clock }) {
  const { message, clock } = props;
  if (message.failed === true) {
    return h(Tooltip, {
      short: "It did not arrive.",
      verbose: "The message is still here. Press Try again to send it once more.",
      children: h("span", null, "Not sent"),
    });
  }
  if (message.sorting === true) {
    return h(Tooltip, {
      short: "On its way.",
      verbose: "It is being looked at: answered right away, or kept for the next run.",
      children: h("span", null, [h(Spinner, null), "Sending…"]),
    });
  }
  if (message.heldUntil !== undefined) {
    return h(Tooltip, {
      short: "It goes out then.",
      verbose: "Claude can't take it right now, so it is kept and handed over at that time.",
      children: h("span", null, ["Held until ", h(WhenText, { at: message.heldUntil, clock })]),
    });
  }
  if (message.noted === true) {
    return h(Tooltip, {
      short: "Kept for later; no reply yet.",
      verbose: "No quick reply needed: it is picked up with the next piece of work. Yellow until the reply is here.",
      children: "✓ Noted",
    });
  }
  return h(Tooltip, {
    short: "No reply yet.",
    verbose: "Yellow means your message is on its way or being worked on. It turns plain when the reply is here.",
    children: "Waiting for a reply",
  });
}

export function Bubbles(props: { readonly messages: readonly Message[]; readonly clock: Clock;
  readonly onRetry?: () => void; readonly canWrite?: boolean }) {
  const unanswered = firstUnanswered(props.messages);
  return h("div", { className: "bubbles" }, props.messages.map((message, index) => {
    const open = message.from === "you" && index >= unanswered;
    // one kept for the next run still waits for the task-manager, so it is yellow like the others (D-378)
    let className = `bubble bubble--${message.from}`;
    if (open) className += message.failed === true ? " bubble--failed" : " bubble--waiting";
    return note("div", messageTip(props.messages, index, props.clock, props.canWrite !== false),
    { key: index, className }, [
      message.text === "" ? null : h("p", null, message.text),
      message.files === undefined ? null
        : h("ul", { className: "bubble-files", "aria-label": "Files" },
          message.files.map((name, at) => h("li", { key: at }, name))),
      h("span", { className: "bubble-meta" }, [
        open ? h(MessageState, { message, clock: props.clock }) : null,
        open && message.failed === true && props.onRetry !== undefined
          ? h(Tooltip, {
            short: "Send it again.",
            verbose: "Sends the same message once more.",
            control: true,
            children: h("button", { type: "button", className: "link-button", onClick: props.onRetry }, "Try again"),
          })
          : null,
        h(Age, { at: message.at, clock: props.clock }),
      ]),
    ]);
  }));
}

/** Its messages whose fate is known: not one that is still being sorted. */
export function settled(thread: Thread): readonly Message[] {
  return thread.messages.filter((message) => message.sorting !== true);
}

/** Nothing in it was answered or is on its way: every message is kept for the next run (D-250). One still
 * being sorted does not move it yet. */
export function isQueued(thread: Thread): boolean {
  const known = settled(thread);
  return known.length > 0 && known.every((message) => message.from === "you" && message.noted === true
    && message.failed !== true && message.heldUntil === undefined);
}

interface Draft {
  readonly open: boolean;
  readonly text: string;
  readonly files: readonly File[];
}

const NO_DRAFT: Draft = { open: false, text: "", files: [] };

/** A field whose text and files are the caller's draft. It reports them one after the other, so each names
 * only what changed: the other one may already be newer than what was last drawn. */
const drafted = (draft: Draft, onChange: (change: Partial<Draft>) => void) => ({
  value: draft.text,
  onValue: (text: string) => onChange({ text }),
  files: draft.files,
  onFiles: (files: readonly File[]) => onChange({ files }),
});

/** "Follow up" under a message that waits for its reply (D-377), as on today's page: a press opens its
 * field. What was typed is the caller's, so that closing a list loses nothing. */
function FollowUp(props: { readonly about: string; readonly draft: Draft;
  readonly onChange: (change: Partial<Draft>) => void;
  readonly onSend: (text: string, files: readonly File[]) => void }) {
  const root = useRef<HTMLDivElement | null>(null);
  const pressed = useRef(false);
  useLayoutEffect(() => {
    if (props.draft.open && pressed.current) root.current?.querySelector("textarea")?.focus();
    pressed.current = false;
  }, [props.draft.open]);
  const button = h("button", {
    type: "button",
    className: "link-button",
    "aria-expanded": props.draft.open ? "true" : "false",
    onClick: () => {
      pressed.current = true;
      props.onChange({ open: !props.draft.open });
    },
  }, "Follow up");
  return h("div", { ref: root, className: "follow-up" }, [
    h(Tooltip, {
      short: "Add to this message.",
      verbose: "Opens a box to add something before the reply is here.",
      control: true,
      children: button,
    }),
    props.draft.open
      ? h(Field, {
        placeholder: "Follow up",
        label: `Follow up on: ${props.about}`,
        tip: tip("Something to add to this message.", "It goes along with it to AFClaude."),
        button: "Send",
        ...drafted(props.draft, props.onChange),
        onSend: props.onSend,
      })
      : null,
  ]);
}

/** The messages kept for the next run, at the message box: one line that says how many, and on a press
 * a list that opens upwards over the page, like a drop-down (D-250). Each can be followed up there (D-377).
 * Escape, a press outside or the focus moving away closes it. */
export function Queued(props: { readonly threads: readonly Thread[]; readonly clock: Clock;
  readonly onFollowUp: (threadId: string, text: string, files: readonly File[]) => void }) {
  const [open, setOpen] = useState(false);
  const [drafts, setDrafts] = useState<Readonly<Record<string, Draft>>>({});
  const root = useRef<HTMLDivElement | null>(null);
  const id = useId();
  const count = props.threads.reduce((sum, thread) => sum + settled(thread).length, 0);

  useLayoutEffect(() => {
    const box = root.current;
    const list = box?.querySelector("ul");
    if (!open || !box || !list) return;
    // no taller than the room below the top bar, so its first lines are never behind it; with the line
    // itself just under the bar, the page moves down first
    const bar = document.querySelector(".topbar");
    let room = box.getBoundingClientRect().top - (bar === null ? 0 : bar.getBoundingClientRect().bottom) - 8;
    if (room < 220) {
      window.scrollBy(0, room - 220);
      room = Math.max(96, box.getBoundingClientRect().top - (bar === null ? 0 : bar.getBoundingClientRect().bottom) - 8);
    }
    list.style.setProperty("--queued-room", `${Math.floor(room)}px`);
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      if (root.current?.contains(document.activeElement)) root.current.querySelector("button")?.focus();
      setOpen(false);
    };
    const onOutside = (event: Event): void => {
      if (root.current?.contains(event.target as Node) === false) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onOutside);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onOutside);
    };
  }, [open]);

  if (count === 0) return null;
  return h("div", {
    ref: root,
    className: "queued",
    onFocusOut: (event: FocusEvent) => {
      const next = event.relatedTarget as Node | null;
      if (next !== null && root.current?.contains(next) === false) setOpen(false);
    },
  }, [
    h(Tooltip, {
      short: "Kept for later; no reply yet.",
      verbose: "They are picked up with the next piece of work on this project.",
      control: true,
      children: h("button", {
        type: "button",
        className: "link-button",
        "aria-expanded": open ? "true" : "false",
        "aria-controls": open ? id : undefined,
        onClick: () => setOpen((value) => !value),
      }, [`${count} waiting for the next run `, h("span", { "aria-hidden": "true" }, open ? "▾" : "▴")]),
    }),
    // after the button in the page, so Tab goes into the list; it is drawn above (styles.css)
    open
      ? h("ul", { id, className: "queued-list", tabIndex: 0, "aria-label": "Waiting for the next run" },
        props.threads.map((thread) => {
          const draft = drafts[thread.id] ?? NO_DRAFT;
          return note("li", tip("A conversation that waits for the next run.",
            "It is picked up when work on this project next starts. You can still add to it."), { key: thread.id }, [
            ...thread.messages.map((message, index) => note("div", messageTip(thread.messages, index, props.clock, true),
              { key: index, className: "queued-line" }, [
              h("span", { className: "queued-text" }, saying(message)),
              h("span", { className: "age" }, message.sorting === true ? "Sending…"
                : formatAge(message.at, props.clock.now)),
            ])),
            h(FollowUp, {
              about: saying(thread.messages[0]),
              draft,
              onChange: (change) => setDrafts((all) =>
                ({ ...all, [thread.id]: { ...(all[thread.id] ?? NO_DRAFT), ...change } })),
              onSend: (text, files) => props.onFollowUp(thread.id, text, files),
            }),
          ]);
        }))
      : null,
  ]);
}

function Spinner() {
  return h("span", { className: "spin", "aria-hidden": "true" });
}

/** How long the check mark stays at the box. */
export const NOTED_MS = 4000;

/** At the message box (D-246): a loading mark while a message is sorted, then "Noted" for a moment when it
 * is kept for later. One that is answered now shows up as a conversation instead. The line is always there,
 * so a screen reader hears it change. */
export function SendState(props: { readonly threads: readonly Thread[] }) {
  const sorting = props.threads.flatMap((thread) => thread.messages.flatMap((message, index) =>
    message.sorting === true ? [`${thread.id} ${index}`] : []));
  const [noted, setNoted] = useState(0);
  const before = useRef<readonly string[]>([]);

  useLayoutEffect(() => {
    const kept = props.threads.some((thread) => thread.messages.some((message, index) =>
      message.sorting !== true && message.noted === true && before.current.includes(`${thread.id} ${index}`)));
    before.current = sorting;
    if (kept) setNoted((times) => times + 1);
  }, [props.threads]);

  useEffect(() => {
    if (noted === 0) return undefined;
    const timer = setTimeout(() => setNoted(0), NOTED_MS);
    return () => clearTimeout(timer);
  }, [noted]);

  let shown = null;
  if (sorting.length > 0) shown = [h(Spinner, null), "Sending…"];
  else if (noted > 0) shown = [h("span", { "aria-hidden": "true" }, "✓ "), "Noted"];
  return h("p", { className: "send-state", role: "status" }, shown === null ? null : h(Tooltip, {
    short: sorting.length > 0 ? "On its way." : "Kept for the next run.",
    verbose: sorting.length > 0 ? "Your message is being looked at: answered now or kept for later."
      : "No quick reply needed: it is picked up with the next piece of work on this project.",
    children: shown,
  }));
}

export interface ThreadActions {
  followUp(projectId: string, threadId: string, text: string, files?: readonly File[]): void;
  dismissThread(projectId: string, threadId: string): void;
  retry(projectId: string, threadId: string): void;
}

export function ThreadCard(props: { readonly project: Project; readonly thread: Thread; readonly clock: Clock;
  readonly actions: ThreadActions; readonly showProject?: boolean }) {
  const { project, thread, clock, actions } = props;
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Draft>(NO_DRAFT);
  const redraft = (change: Partial<Draft>): void => setDraft((now) => ({ ...now, ...change }));
  const answered = thread.messages.some((message) => message.from === "assistant");
  const waiting = firstUnanswered(thread.messages) < thread.messages.length;
  // one that is only on its way or kept: a message that failed has "Try again" instead
  const pending = waiting && thread.messages.some((message) => message.from === "you" && message.failed !== true);
  const last = thread.messages[thread.messages.length - 1];
  let className = "item thread";

  // a thread nobody wrote in for a while folds to one line; one still waiting never does (D-324), nor one
  // that something is being written in
  if (thread.quiet && !waiting && !open && draft.text === "" && draft.files.length === 0) {
    return h(Tooltip, {
      short: "An older conversation. Press to open it.",
      verbose: "Folded because nobody wrote in it for a while. Nothing in it is waiting.",
      control: true,
      className: "block",
      children: h("button", { type: "button", className: "item thread thread--folded", onClick: () => setOpen(true) }, [
        h("span", { className: "folded-text" }, saying(thread.messages[0])),
        h("span", { className: "folded-meta" }, last === undefined ? "" : `replied ${formatShort(last.at, clock)}`),
      ]),
    });
  }
  // in the inbox it stands on its own, so it carries its project's colour and line itself
  return note("article", threadTip(thread, clock), props.showProject === true ? themed(className, project)
    : { className }, [
    props.showProject === true || answered
      ? h("header", { className: "item-head" }, [
        props.showProject === true ? h(ProjectTag, { project }) : null,
        h("span", { className: "spacer" }),
        answered
          ? h(Tooltip, {
            short: "Put this conversation away.",
            verbose: "It moves to Past, at the bottom of the page. Nothing is deleted.",
            control: true,
            children: h("button", {
              type: "button",
              className: "link-button",
              onClick: () => actions.dismissThread(project.id, thread.id),
            }, "Dismiss"),
          })
          : null,
      ])
      : null,
    h(Bubbles, { messages: thread.messages, clock, canWrite: project.canWrite,
      onRetry: () => actions.retry(project.id, thread.id) }),
    // an answered message keeps its own reply field (D-324); anything new goes into the project's one box (D-444)
    project.canWrite && answered
      ? h(Field, {
        placeholder: waiting ? "Follow up" : "Reply",
        tip: tip("Write on in this conversation.", "For something new use the project's own box above."),
        button: "Send",
        // the same draft as below: a reply that arrives while a follow-up is typed takes nothing away
        ...drafted(draft, redraft),
        onSend: (text, files) => actions.followUp(project.id, thread.id, text, files),
      })
      : null,
    // a message still waiting can be added to as well (D-377)
    project.canWrite && !answered && pending
      ? h(FollowUp, {
        about: saying(thread.messages[0]),
        draft,
        onChange: redraft,
        onSend: (text, files) => actions.followUp(project.id, thread.id, text, files),
      })
      : null,
  ], true);
}

function formatShort(at: string, clock: Clock): string {
  const days = Math.floor((new Date(clock.now).getTime() - new Date(at).getTime()) / 86_400_000);
  if (days >= 1) return `${days}d ago`;
  const hours = Math.floor((new Date(clock.now).getTime() - new Date(at).getTime()) / 3_600_000);
  return `${hours}h ago`;
}
