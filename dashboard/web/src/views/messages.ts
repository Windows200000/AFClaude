// Messages to a project's task-manager (design F14, D-178, D-324): bubbles, one per message
// (D-387), and the thread card with its reply field. A message still waiting shows yellow (D-378).
import { h } from "preact";
import { useState } from "preact/hooks";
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
