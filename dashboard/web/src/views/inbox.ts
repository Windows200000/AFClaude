// What needs the reader (design F1, D-083, D-300): open questions, each with its own answer
// field, decisions to confirm, replies that ask something back (D-324), and the notices.
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { ago, note, tip } from "./explain.ts";
import { Bubbles, ThreadCard } from "./messages.ts";
import { Age, Field, Heading, ProjectTag, themed, type Clock } from "./parts.ts";
import {
  mayAnswer, newestFirst, projectOf, repliesForYou, type HomeActions, type HomeData, type Notice, type Project,
  type Proposal, type Question,
} from "./types.ts";

function QuestionCard(props: { readonly question: Question; readonly project: Project | null; readonly clock: Clock;
  readonly canAnswer: boolean; readonly actions: HomeActions }) {
  const { question, actions } = props;
  const [text, setText] = useState("");
  return note("article", tip(`A question ${props.canAnswer ? "for you" : "to those who run the project"}, asked ${
    ago(question.at, props.clock.now)}.`, question.blocking ? "A task waits for the answer; the rest carries on."
    : "Nothing is stopped while it waits."),
  themed("item question", props.project), [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      question.blocking
        ? h(Tooltip, {
          short: "A task is stopped until this is answered.",
          verbose: "Work that needs this answer waits for it. Everything else in the project carries on.",
          children: h("span", { className: "tag tag--blocked" }, "Blocking"),
        })
        : null,
      h("span", { className: "spacer" }),
      h(Age, { at: question.at, clock: props.clock }),
    ]),
    note("p", tip("What AFClaude wants to know.", props.canAnswer ? "Pick an answer below or write your own."
      : "Those who run the project answer it."), { className: "item-text" }, question.text),
    question.options.length === 0
      ? null
      : h("div", { className: "options" }, question.options.map((option) => {
        const value = `${option.key}) ${option.text}`;
        const label = [h("span", { className: "option-key" }, option.key), h("span", null, option.text)];
        return !props.canAnswer
          ? note("div", tip("One of the possible answers.", "Those who run the project pick one."),
            { key: option.key, className: "option option--static" }, label)
          : h(Tooltip, {
            key: option.key,
            short: "Puts this answer in the box.",
            verbose: "Nothing is sent yet: you can add to it in the box, then press Answer.",
            control: true,
            children: h("button", {
              type: "button",
              className: text === value ? "option option--picked" : "option",
              "aria-pressed": text === value ? "true" : "false",
              onClick: () => setText(value),
            }, label),
          });
      })),
    !props.canAnswer
      ? null
      : h(Field, {
        placeholder: "Your answer",
        tip: tip("Your answer to this question.", "Pick an option above to fill it in, or write your own."),
        button: "Answer",
        buttonTip: { short: "Send your answer.", verbose: "It goes to the project's task-manager, and work that waited "
          + "for it can go on. The question moves to Past." },
        value: text,
        onValue: setText,
        onSend: (answer, files) => actions.answer(question.id, answer, files),
      }),
  ]);
}

function ProposalCard(props: { readonly proposal: Proposal; readonly project: Project | null; readonly clock: Clock;
  readonly canAnswer: boolean; readonly actions: HomeActions }) {
  const { proposal, actions } = props;
  const mine = props.canAnswer;
  return note("article", mine
    ? tip("A change to one of your decisions, waiting for your yes or no.",
      "Until you press one of the two, your decision stays as it is.")
    : tip("A change to a decision, waiting for a yes or no from those who run the project.",
      "Until then the decision stays as it is."), themed("item proposal", props.project), [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      h(Tooltip, {
        short: mine ? "Claude wants to change something you decided."
          : "Claude wants to change something that was decided.",
        verbose: mine ? "What you decided stays in force until you confirm the change here."
          : "What was decided stays in force until the change is confirmed.",
        children: h("span", { className: "tag tag--decision" }, "Confirm a change"),
      }),
      h("span", { className: "spacer" }),
      h(Age, { at: proposal.at, clock: props.clock }),
    ]),
    note("p", tip("What Claude suggests to change, and why.", mine ? "Nothing changes before you confirm."
      : "Nothing changes before it is confirmed."),
      { className: "item-text" }, proposal.text),
    !props.canAnswer ? null : h("div", { className: "actions" }, [
      h(Tooltip, {
        short: "Make the change.",
        verbose: "The new version replaces what you had decided, and work follows it from now on.",
        control: true,
        children: h("button", { type: "button", className: "button",
          onClick: () => actions.decide(proposal.id, true) }, "Confirm"),
      }),
      h(Tooltip, {
        short: "Say no to the change.",
        verbose: "What you decided stays as it is. Claude carries on with it.",
        control: true,
        children: h("button", { type: "button", className: "button button--quiet",
          onClick: () => actions.decide(proposal.id, false) }, "Keep as it is"),
      }),
    ]),
  ]);
}

export function Inbox(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  const viewer = data.role === "viewer";
  const replies = repliesForYou(data);
  const count = data.questions.length + data.proposals.length + replies.length;
  return h("section", { className: "inbox" }, [
    h(Heading, {
      text: viewer ? "Open questions" : "Needs your input",
      count,
      tip: viewer ? "Questions waiting for an answer." : "Things only you can settle.",
      verbose: viewer
        ? "You can read them; the people who run these projects answer them."
        : "Work that depends on an answer waits; everything else carries on without you.",
    }),
    count === 0 ? note("p", tip("Nothing is waiting here right now.",
      "New questions and decisions to confirm show up in this place."), { className: "empty" },
    viewer ? "No open questions." : "Nothing needs you.") : null,
    ...data.questions.map((question) => h(QuestionCard, {
      key: question.id, question, project: projectOf(data, question.project), clock,
      canAnswer: mayAnswer(data, question.project), actions,
    })),
    ...data.proposals.map((proposal) => h(ProposalCard, {
      key: proposal.id, proposal, project: projectOf(data, proposal.project), clock,
      canAnswer: mayAnswer(data, proposal.project), actions,
    })),
    replies.length === 0
      ? null
      : note("div", tip("Conversations that wait for your reply.", "Newest first."), { className: "replies" }, [
        h("h3", null, h(Tooltip, {
          short: "Conversations where Claude asked you something back.",
          verbose: "Answer in the box under each one, or dismiss it once nothing more is needed.",
          children: "Replies waiting for you",
        })),
        ...replies.map(({ project, thread }) => h(ThreadCard, {
          key: thread.id, project, thread, clock, actions, showProject: true,
        })),
      ]),
  ]);
}

function NoticeCard(props: { readonly notice: Notice; readonly project: Project | null; readonly clock: Clock;
  readonly actions: HomeActions }) {
  const { notice, actions } = props;
  const [replying, setReplying] = useState(false);
  return note("article", tip(`A notice from AFClaude, ${ago(notice.at, props.clock.now)}.`,
    "News only: nothing waits on it. Dismiss it once you have seen it."), themed("item notice", props.project), [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      h("span", { className: "spacer" }),
      h(Age, { at: notice.at, clock: props.clock }),
    ]),
    h(Tooltip, {
      short: "A notice: nothing waits on it.",
      verbose: "News about something that happened. Reply if you want something done, or dismiss it.",
      className: "notice-title",
      children: h("strong", null, notice.title),
    }),
    note("p", tip("What happened.", "Reply below if you want something done about it."), { className: "item-text" },
      notice.text),
    notice.replies.length === 0 ? null : h(Bubbles, { messages: notice.replies, clock: props.clock }),
    replying
      ? h(Field, { placeholder: "Reply", button: "Send",
        tip: tip("Your reply to this notice.", "It goes to the task-manager."), onSend: (text, files) => actions.replyNotice(notice.id, text, files) })
      : null,
    h("div", { className: "actions actions--quiet" }, [
      replying
        ? null
        : h(Tooltip, {
          short: "Write back about this.",
          verbose: "Opens a box under the notice. What you write goes to the task-manager.",
          control: true,
          children: h("button", { type: "button", className: "link-button", onClick: () => setReplying(true) }, "Reply"),
        }),
      h(Tooltip, {
        short: "Put this notice away.",
        verbose: "It leaves the list. Nothing else changes.",
        control: true,
        children: h("button", { type: "button", className: "link-button",
          onClick: () => actions.dismissNotice(notice.id) }, "Dismiss"),
      }),
    ]),
  ]);
}

export function Notices(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  if (data.role === "viewer" || data.notices.length === 0) return null;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("section", { className: "notices" }, [
    h(Heading, {
      text: "Notices",
      count: data.notices.length,
      tip: "News from AFClaude. Nothing is waiting on these.",
      verbose: "Things that happened and that you may want to know. Reply if you want something done about one.",
    }),
    ...newestFirst(data.notices, (notice) => [notice.at, ...notice.replies.map((reply) => reply.at)])
      .map((notice) => h(NoticeCard, {
      key: notice.id, notice, clock, actions,
      project: projectOf(data, notice.project),
    })),
  ]);
}
