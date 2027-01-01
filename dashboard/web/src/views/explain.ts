// What the things on the page are and how they work, in the state they are in (D-458, D-249, D-263): the
// texts of the explanations, and `note` for something that is only read.
import { h, type ComponentChildren } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say, type Text } from "../glossary.ts";
import { formatWhen } from "../format.ts";
import type { Message, Thread } from "./types.ts";

interface Clock {
  readonly now: string;
  readonly timeZone: string;
}

/** An element that is read, with its explanation. */
export function note(as: string, text: Text, attrs: Readonly<Record<string, unknown>>,
  children: ComponentChildren, focusable = false) {
  const { className, key, ...rest } = attrs;
  // nothing to say: the element alone
  if (text === "") return h(as, attrs, children);
  return h(Tooltip, { ...(key === undefined ? {} : { key: key as string }), text, as, content: true, focusable,
    attrs: rest, ...(typeof className === "string" ? { className } : {}), children });
}

/** The same around an element that is announced by itself (a status, an alert): the explanation stays out of
 * what is announced. */
export const around = (text: Text, element: ComponentChildren, key?: number) =>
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
export function messageTip(messages: readonly Message[], index: number, clock: Clock, canWrite: boolean): Text {
  const message = messages[index];
  if (message === undefined) return "A message.";
  if (message.from === "assistant") {
    const said = `AFClaude's reply, ${ago(message.at, clock.now)}.`;
    return canWrite ? `${said} Write below to go on with this topic; something new belongs in the project's own box.`
      : `${said} Writing here is for those who run the project.`;
  }
  if (message.from === "other") {
    return `${message.by}'s reply, ${ago(message.at, clock.now)}. Everybody who may see this reads it too.`;
  }
  const mine = `Your message, sent ${ago(message.at, clock.now)}.`;
  const reply = messages.slice(index + 1).find((other) => other.from === "assistant");
  if (reply !== undefined) {
    const said = `${mine} AFClaude answered it ${ago(reply.at, clock.now)}`;
    return canWrite ? `${said}; write below to go on with it.` : `${said}.`;
  }
  if (message.failed === true) return `${mine} It did not arrive and is still here: press Try again.`;
  if (message.sorting === true) {
    return say`Your message, on its way. AFClaude decides: answered now, or read with the ${kw("run", "next run")}.`;
  }
  if (message.heldUntil !== undefined) {
    return `${mine} Claude can't take it yet, so it is handed over ${at(message.heldUntil, clock)}.`;
  }
  if (message.noted === true) {
    return say`${mine} It is read with the ${kw("run", "next run")} on this project; until then you can add to it.`;
  }
  return `${mine} It stays marked until AFClaude has answered.`;
}

export function threadTip(thread: Thread, clock: Clock, canWrite = true): Text {
  const last = thread.messages[thread.messages.length - 1];
  const count = thread.messages.length;
  let state = "Answered.";
  if (thread.needsYou) state = "AFClaude asked you something back.";
  else if (last?.failed === true) state = "The last message did not arrive.";
  else if (last?.from === "you") state = "Waiting for AFClaude.";
  // the button is only there once there is a reply
  const answered = thread.messages.some((message) => message.from === "assistant");
  return `One topic, kept together: ${count} message${count === 1 ? "" : "s"}, the last ${
    last === undefined ? "just now" : ago(last.at, clock.now)}. ${state}${
    answered && canWrite ? " Dismiss moves it to Past." : ""}`;
}
