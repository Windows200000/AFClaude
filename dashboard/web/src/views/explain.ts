// What the things on the page are and how they work, in the state they are in (D-458, D-249, D-263): the
// texts of the explanations, and `note` for something that is only read.
import { h, type ComponentChildren } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { formatWhen } from "../format.ts";
import type { Message, Thread } from "./types.ts";

export interface Tip {
  readonly short: string;
  readonly verbose: string;
}

interface Clock {
  readonly now: string;
  readonly timeZone: string;
}

/** The short text, and what the "?" switch adds to it. */
export const tip = (short: string, more: string): Tip => ({ short, verbose: `${short} ${more}` });

/** An element that is read, with its explanation. */
export function note(as: string, text: Tip, attrs: Readonly<Record<string, unknown>>,
  children: ComponentChildren, focusable = false) {
  const { className, key, ...rest } = attrs;
  return h(Tooltip, { ...(key === undefined ? {} : { key: key as string }), ...text, as, content: true, focusable,
    attrs: rest, ...(typeof className === "string" ? { className } : {}), children });
}

/** The same around an element that is announced by itself (a status, an alert): the explanation stays out of
 * what is announced. */
export const around = (text: Tip, element: ComponentChildren, key?: number) =>
  note("div", text, { ...(key === undefined ? {} : { key }), className: "explained" }, element);

/** "just now", "5 minutes ago", "2 days ago". */
export function ago(at: string, now: string): string {
  const minutes = Math.floor((Date.parse(now) - Date.parse(at)) / 60_000);
  if (minutes < 1) return "just now";
  const [count, unit] = minutes < 60 ? [minutes, "minute"] : minutes < 1440 ? [Math.floor(minutes / 60), "hour"]
    : [Math.floor(minutes / 1440), "day"];
  return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
}

function at(instant: string, clock: Clock): string {
  const when = formatWhen(instant, clock.now, clock.timeZone);
  return `${when.day} at ${when.hour}:${when.minutes ?? "00"}`;
}

/** One message of a conversation. `canWrite`: the reader may go on with it. */
export function messageTip(messages: readonly Message[], index: number, clock: Clock, canWrite: boolean): Tip {
  const message = messages[index];
  if (message === undefined) return tip("A message.", "");
  if (message.from === "assistant") {
    const short = `AFClaude's reply, ${ago(message.at, clock.now)}.`;
    return canWrite ? tip(`${short} Write below to go on with this topic.`, "Something new goes into the project's own box.")
      : tip(short, "You can read it; writing here is for those who run the project.");
  }
  const mine = `Your message, sent ${ago(message.at, clock.now)}.`;
  const reply = messages.slice(index + 1).find((other) => other.from === "assistant");
  if (reply !== undefined) {
    const short = `Your message. AFClaude answered it ${ago(reply.at, clock.now)}`;
    return tip(canWrite ? `${short}; write below to go on with this topic.` : `${short}.`,
      `You sent it ${ago(message.at, clock.now)}. Something new goes into the project's own box.`);
  }
  if (message.failed === true) {
    return tip("Your message. It did not arrive.", "It is still here: press Try again to send it once more.");
  }
  if (message.sorting === true) {
    return tip("Your message, on its way.", "AFClaude is deciding whether to answer now or keep it for the next run.");
  }
  if (message.heldUntil !== undefined) {
    return tip(`Your message, held until ${at(message.heldUntil, clock)}.`,
      "Claude can't take it sooner, so it is handed over then.");
  }
  if (message.noted === true) {
    return tip("Your message, kept for the next run. It is handed over when work on this project next starts.",
      `Sent ${ago(message.at, clock.now)}. Until then you can add to it.`);
  }
  return tip(`${mine} No reply yet.`, "It turns from yellow to plain once AFClaude has answered.");
}

export function threadTip(thread: Thread, clock: Clock): Tip {
  const last = thread.messages[thread.messages.length - 1];
  const count = thread.messages.length;
  let state = "Answered.";
  if (thread.needsYou) state = "AFClaude asked you something back.";
  else if (last?.failed === true) state = "The last message did not arrive.";
  else if (last?.from === "you") state = "Waiting for AFClaude.";
  // the button is only there once there is a reply
  const answered = thread.messages.some((message) => message.from === "assistant");
  return tip(`One conversation: ${count} message${count === 1 ? "" : "s"}, the last ${
    last === undefined ? "just now" : ago(last.at, clock.now)}. ${state}`,
    `It stays on one topic. Something new goes into the project's own box${
      answered ? "; Dismiss moves this to Past" : ""}.`);
}
