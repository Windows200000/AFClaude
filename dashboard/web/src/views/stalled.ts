// The Stopped page (design F2): the owner's other chats that hit a limit, newest first, each to continue at
// the limit's reset or to leave (D-040, D-041, D-206). Outside projects, so no project colour (D-299).
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatWhen } from "../format.ts";
import { kw, say, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { effective, sorted, type Effective, type Rule, type Stopped, type Verdict } from "./stalledModel.ts";

export interface StalledData {
  readonly now: string;
  readonly timeZone: string;
  readonly chats: readonly Stopped[];
  readonly rules: readonly Rule[];
  readonly paused: boolean;
  /** A change that could not be saved, in plain words with a next step; it stays until dismissed. */
  readonly problem: string | null;
  /** A rule just removed, which can be put back. */
  readonly removed: Rule | null;
}

export interface StalledActions {
  /** null: no answer of its own any more. */
  decide(id: string, verdict: Verdict | null): void;
  addRule(folder: string, verdict: Verdict): void;
  removeRule(id: number): void;
  restoreRule(): void;
  dismiss(): void;
}

/** Drawn at first, and added on asking. */
export const PAGE = 20;

function when(at: string, data: StalledData): string {
  const { day, hour, minutes } = formatWhen(at, data.now, data.timeZone);
  return `${day} ${hour}:${minutes ?? "00"}`;
}

function Press(props: { readonly label: string; readonly tip: Text; readonly on?: boolean; readonly name?: string;
  readonly className?: string; readonly onClick: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: props.className ?? "chip flow",
      ...(props.on === undefined ? {} : { "aria-pressed": props.on ? "true" : "false" }),
      ...(props.name === undefined ? {} : { "aria-label": props.name }),
      onClick: props.onClick,
    }, props.label),
  });
}

/** What will happen to a chat, in the line under its name: the state is never only a colour. Unanswered,
 * it says when the limit starts again. */
export function fate(chat: Stopped, held: Effective, data: StalledData): string {
  const past = Date.parse(chat.resetAt) <= Date.parse(data.now);
  if (chat.own) return "AFClaude continues it by itself";
  if (chat.remote) return `reset ${when(chat.resetAt, data)}`;
  if (held.verdict === "ignore") return "left as it is";
  if (held.verdict === "continue") {
    if (data.paused) return "continues once AFClaude is on";
    return past ? "continues in a few minutes" : `continues ${when(chat.resetAt, data)}`;
  }
  return `reset ${when(chat.resetAt, data)}`;
}

/** What the heading and the line above don't say: why there is nothing to press, or which rule answered. */
export function reason(chat: Stopped, held: Effective): string | null {
  if (chat.remote && !chat.own) return "Open in Remote Control: continue it from the Claude app.";
  if (chat.own || held.rule === null) return null;
  return held.rule.scope === "project" ? `Your rule for ${held.rule.match}.` : "Your rule for this chat.";
}

/** "Always in this folder": first which answer, then it holds for this and every later stop there. */
function Always(props: { readonly folder: string; readonly actions: StalledActions }) {
  const [asked, setAsked] = useState(false);
  if (!asked) {
    return h(Press, { label: "Always…", className: "link-button", name: `A rule for ${props.folder}`,
      tip: `So you aren't asked again: one answer for every chat that stops in ${props.folder}.`,
      onClick: () => setAsked(true) });
  }
  const rule = (verdict: Verdict): void => {
    setAsked(false);
    props.actions.addRule(props.folder, verdict);
  };
  return h("div", { className: "st-always", role: "group", "aria-label": "Rule for this folder" }, [
    note("span", "A rule answers for you, now and at every later stop in this folder, until you remove it.", {},
      `Every chat in ${props.folder}:`),
    h(Press, { label: "Always continue", tip: "They continue at their reset without asking, at any time of day.",
      onClick: () => rule("continue") }),
    h(Press, { label: "Always leave", tip: "They stay stopped, without asking.", onClick: () => rule("ignore") }),
    h(Press, { label: "Cancel", className: "link-button", tip: "Makes no rule.", onClick: () => setAsked(false) }),
  ]);
}

function Chat(props: { readonly chat: Stopped; readonly data: StalledData; readonly actions: StalledActions }) {
  const { chat, data, actions } = props;
  const held = effective(chat, data.rules);
  const why = reason(chat, held);
  const state = chat.own || chat.remote ? "own" : held.verdict ?? "open";
  const answer = (verdict: Verdict): void =>
    actions.decide(chat.id, chat.decision === verdict ? null : verdict);
  return h("li", { className: `st-chat st-chat--${state}`, "data-chat": chat.id }, [
    note("h3", "The chat's title, or the first thing you asked in it.", { className: "st-name" }, chat.title),
    note("p", say`Where it ran, how long ago it stopped, and what happens. It is continued right at the ${kw("reset", "reset")}, also outside your hours.`,
      { className: "st-meta" }, `${chat.folder} · stopped ${formatAge(chat.stoppedAt, data.now)} ago · ${
        fate(chat, held, data)}`),
    why === null ? null : note("p", "Why it needs nothing from you.", { className: "st-fate" }, why),
    chat.own || chat.remote ? null : h("div", { className: "st-answer" }, [
      h(Press, { label: "Continue", className: "chip flow st-go", on: held.verdict === "continue",
        name: `Continue: ${chat.title}`,
        tip: say`Continues this ${kw("stalled", "stalled chat")} where it stopped. Press again to take it back.`,
        onClick: () => answer("continue") }),
      h(Press, { label: "Leave", className: "chip flow st-leave", on: held.verdict === "ignore",
        name: `Leave: ${chat.title}`, tip: "Leaves it stopped. Press again to take it back.",
        onClick: () => answer("ignore") }),
      h(Always, { folder: chat.folder, actions }),
    ]),
  ]);
}

function Chats(props: { readonly chats: readonly Stopped[]; readonly data: StalledData;
  readonly actions: StalledActions; readonly label: string }) {
  const [shown, setShown] = useState(PAGE);
  return h("div", null, [
    h("ul", { className: "st-list", "aria-label": props.label }, props.chats.slice(0, shown).map((chat) =>
      h(Chat, { key: chat.id, chat, data: props.data, actions: props.actions }))),
    props.chats.length > shown ? h(Press, { label: `Show more (${props.chats.length - shown})`,
      className: "button button--quiet", tip: "Draws the next ones.", onClick: () => setShown(shown + PAGE) }) : null,
  ]);
}

export function StalledPage(props: { readonly data: StalledData; readonly actions: StalledActions }) {
  const { data, actions } = props;
  const [withOwn, setWithOwn] = useState(false);
  // where a chat stands is kept from the first look: an answered one stays where it was pressed
  const [first] = useState(() => new Set(sorted(data.chats, data.rules, true).open.map((chat) => chat.id)));
  const all = sorted(data.chats, data.rules, withOwn);
  const listed = [...all.open, ...all.settled].sort((a, b) => Date.parse(b.stoppedAt) - Date.parse(a.stoppedAt));
  const open = listed.filter((chat) => first.has(chat.id));
  const settled = listed.filter((chat) => !first.has(chat.id));
  const hasOwn = data.chats.some((chat) => chat.own);
  return h("div", { className: "stalled" }, [
    note("p", say`So your own chats don't sit idle: each ${kw("stalled", "stalled chat")} is continued only if you say so.`,
      { className: "st-lead" }, "Chats of yours that hit a limit. Continued ones start at the reset, at any time of day."),
    data.paused ? note("p", "While AFClaude is paused it continues nothing. Your answers are kept.",
      { className: "st-warn", role: "status" }, "Paused: nothing is continued for now.") : null,
    data.problem === null ? null : h("div", { className: "st-warn", role: "alert" }, [
      note("span", "Why your answer is not in force, and what to do.", {}, data.problem),
      h(Press, { label: "Dismiss", className: "link-button", tip: "Puts this notice away.", onClick: actions.dismiss }),
    ]),
    listed.length === 0 ? note("p", "A chat shows up here when it stops because a limit was reached.",
      { className: "empty" }, "Nothing has stopped at a limit.") : null,
    open.length === 0 ? null : h("section", null, [
      h("h2", null, note("span", "Newest first. They wait here until you answer; they never expire.", {},
        "For you to answer")),
      h(Chats, { chats: open, data, actions, label: "Stopped chats to answer" }),
    ]),
    settled.length === 0 ? null : h("details", { className: "st-settled", open: open.length === 0 }, [
      h("summary", null, h(Tooltip, { text: "Those already answered, by you or by a rule. Press to open.",
        children: `Answered (${settled.length})` })),
      h(Chats, { chats: settled, data, actions, label: "Answered chats" }),
    ]),
    !hasOwn ? null : h(Press, { label: "AFClaude's own chats too", on: withOwn,
      tip: "Also lists the chats AFClaude started. It continues those itself.", onClick: () => setWithOwn(!withOwn) }),
    data.rules.length === 0 && data.removed === null ? null : h("section", { className: "st-rules" }, [
      h("h2", null, note("span", "Answers that hold for every later stop, without asking you.", {},
        "Standing rules")),
      h("ul", { className: "st-list" }, data.rules.map((rule) => h("li", { key: rule.id, className: "st-rule" }, [
        note("span", "What the rule answers, and for which chats.", {},
          `${rule.decision === "continue" ? "Always continue" : "Always leave"} ${
            rule.scope === "project" ? `in ${rule.match}` : "one chat"}`),
        h(Press, { label: "Remove", className: "link-button", name: `Remove the rule for ${rule.match}`,
          tip: "From now on you are asked again.", onClick: () => actions.removeRule(rule.id) }),
      ]))),
      data.removed === null ? null : h("div", { className: "st-rule", role: "status" }, [
        note("span", "What you just removed.", {}, `Removed the rule for ${data.removed.match}.`),
        h(Press, { label: "Undo", className: "link-button", tip: "Puts the rule back.", onClick: actions.restoreRule }),
      ]),
    ]),
  ]);
}
