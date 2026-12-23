// Messages to a project's task-manager (design F14, D-178, D-324): bubbles, one per message
// (D-387), and the thread card with its reply field. A message still waiting shows yellow (D-378).
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { Age, Field, WhenText, type Clock } from "./parts.ts";
import type { Message, Project, Thread } from "./types.ts";

/** The index of the first message with no reply after it (= length when the last is a reply). */
export function firstUnanswered(messages: readonly Message[]): number {
  let index = messages.length;
  while (index > 0 && messages[index - 1]?.from === "you") index -= 1;
  return index;
}

function MessageState(props: { readonly message: Message; readonly clock: Clock }) {
  const { message, clock } = props;
  if (message.failed === true) return h("span", null, "Not sent");
  if (message.heldUntil !== undefined) {
    return h(Tooltip, {
      short: "It goes out then.",
      verbose: "Claude can't take it right now, so it is kept and handed over at that time.",
      children: h("span", null, ["Held until ", h(WhenText, { at: message.heldUntil, clock })]),
    });
  }
  if (message.noted === true) {
    return h(Tooltip, {
      short: "Read and kept for later.",
      verbose: "No quick reply needed: it is picked up with the next piece of work.",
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
  readonly onRetry?: () => void }) {
  const unanswered = firstUnanswered(props.messages);
  return h("div", { className: "bubbles" }, props.messages.map((message, index) => {
    const open = message.from === "you" && index >= unanswered;
    // a message kept for the next run waits for no reply, so it is not yellow (D-378, D-444)
    const noted = message.noted === true && message.failed !== true && message.heldUntil === undefined;
    let className = `bubble bubble--${message.from}`;
    if (open && !noted) className += message.failed === true ? " bubble--failed" : " bubble--waiting";
    return h("div", { key: index, className }, [
      h("p", null, message.text),
      h("span", { className: "bubble-meta" }, [
        open ? h(MessageState, { message, clock: props.clock }) : null,
        open && message.failed === true && props.onRetry !== undefined
          ? h("button", { type: "button", className: "link-button", onClick: props.onRetry }, "Try again")
          : null,
        h(Age, { at: message.at, clock: props.clock }),
      ]),
    ]);
  }));
}

/** Nothing in it was answered or is on its way: every message is kept for the next run (D-250). */
export function isQueued(thread: Thread): boolean {
  return thread.messages.every((message) => message.from === "you" && message.noted === true
    && message.failed !== true && message.heldUntil === undefined);
}

/** The messages kept for the next run, at the message box: one line that says how many, and on a press
 * a list that opens upwards over the page, like a drop-down (D-250). Escape, a press outside or the
 * focus moving away closes it. */
export function Queued(props: { readonly messages: readonly Message[]; readonly clock: Clock }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  const id = useId();

  useLayoutEffect(() => {
    const box = root.current;
    const list = box?.querySelector("ul");
    if (!open || !box || !list) return;
    // no taller than the room below the top bar, so its first lines are never behind it; with the line
    // itself just under the bar, the page moves down first
    const bar = document.querySelector(".topbar");
    let room = box.getBoundingClientRect().top - (bar === null ? 0 : bar.getBoundingClientRect().bottom) - 8;
    if (room < 96) {
      window.scrollBy(0, room - 96);
      room = 96;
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

  if (props.messages.length === 0) return null;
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
      }, `${props.messages.length} waiting for the next run ${open ? "▾" : "▴"}`),
    }),
    // after the button in the page, so Tab goes into the list; it is drawn above (styles.css)
    open
      ? h("ul", { id, className: "queued-list", tabIndex: 0, "aria-label": "Waiting for the next run" },
        props.messages.map((message, index) => h("li", { key: index }, [
          h("span", null, message.text),
          h(Age, { at: message.at, clock: props.clock }),
        ])))
      : null,
  ]);
}

export interface ThreadActions {
  followUp(projectId: string, threadId: string, text: string): void;
  dismissThread(projectId: string, threadId: string): void;
  retry(projectId: string, threadId: string): void;
}

export function ThreadCard(props: { readonly project: Project; readonly thread: Thread; readonly clock: Clock;
  readonly actions: ThreadActions; readonly showProject?: boolean }) {
  const { project, thread, clock, actions } = props;
  const [open, setOpen] = useState(false);
  const answered = thread.messages.some((message) => message.from === "assistant");
  const waiting = firstUnanswered(thread.messages) < thread.messages.length;
  const last = thread.messages[thread.messages.length - 1];
  let className = "item thread";

  // a thread nobody wrote in for a while folds to one line; one still waiting never does (D-324)
  if (thread.quiet && !waiting && !open) {
    return h("button", { type: "button", className: "item thread thread--folded", onClick: () => setOpen(true) }, [
      h("span", { className: "folded-text" }, thread.messages[0]?.text ?? ""),
      h("span", { className: "folded-meta" }, last === undefined ? "" : `replied ${formatShort(last.at, clock)}`),
    ]);
  }
  return h("article", { className }, [
    props.showProject === true || answered
      ? h("header", { className: "item-head" }, [
        props.showProject === true ? h("span", { className: "tag" }, project.name) : null,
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
    h(Bubbles, { messages: thread.messages, clock, onRetry: () => actions.retry(project.id, thread.id) }),
    // an answered message keeps its own reply field (D-324); anything new goes into the project's one box (D-444)
    project.canWrite && answered
      ? h(Field, {
        placeholder: waiting ? "Follow up" : "Reply",
        button: "Send",
        onSend: (text) => actions.followUp(project.id, thread.id, text),
      })
      : null,
  ]);
}

function formatShort(at: string, clock: Clock): string {
  const days = Math.floor((new Date(clock.now).getTime() - new Date(at).getTime()) / 86_400_000);
  if (days >= 1) return `${days}d ago`;
  const hours = Math.floor((new Date(clock.now).getTime() - new Date(at).getTime()) / 3_600_000);
  return `${hours}h ago`;
}
