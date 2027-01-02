// What needs the reader (design F1, D-083, D-300): open questions, each with its own answer
// field, decisions to confirm, replies that ask something back (D-324), and the notices.
import { focusBlock } from "../leave.ts";
import { kw, say } from "../glossary.ts";
import { h } from "preact";
import { useContext, useState } from "preact/hooks";
import { DraftContext, useReturned } from "../components/drafts.ts";
import { Files } from "../components/files.ts";
import { pairs, useViewer } from "../components/pictures.ts";
import { Tooltip } from "../components/tooltip.ts";
import { paintedClass, paintedLine } from "../components/marked.ts";
import { rich } from "../richText.ts";
import { ago, note } from "./explain.ts";
import { Bubbles, ThreadCard } from "./messages.ts";
import { Age, Field, Heading, ProjectTag, themed, type Clock } from "./parts.ts";
import {
  mayAnswer, newestFirst, noticeShows, projectOf, repliesForYou, type HomeActions, type HomeData, type Notice, type Project,
  type Proposal, type Question,
} from "./types.ts";

function QuestionCard(props: { readonly question: Question; readonly project: Project | null; readonly clock: Clock;
  readonly canAnswer: boolean; readonly actions: HomeActions }) {
  const { question, actions } = props;
  const [text, setText] = useState("");
  const drafts = useContext(DraftContext);
  const keep = `question:${question.id}`;
  // the answer as a click on an option filled it in: sent unchanged it is that option, not the reader's words
  const [picked, setPicked] = useState(() => drafts?.get(`${keep}:picked`) ?? "");
  const pictures = question.pictures ?? [];
  const paired = pairs(question.options, pictures);
  const loose = pictures.filter((picture) => ![...paired.values()].includes(picture));
  const thumb = useViewer(pictures);
  return note("article", `A question ${
    props.canAnswer ? "for you" : "to those who run the project"}, asked ${ago(question.at, props.clock.now)}. ${
    question.blocking ? "Claude asks, and only that work waits." : "No work waits for it."}`,
  { ...themed(`item question${paintedClass(props.project)}`, props.project), "data-part": "" }, [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      paintedLine(props.project),
      question.blocking
        ? h(Tooltip, {
          text: say`A ${kw("task", "task")} is stopped until this is answered. Everything else in the project carries on.`,
          children: h("span", { className: "tag tag--blocked" }, "Work waits"),
        })
        : null,
      h("span", { className: "spacer" }),
      h(Age, { at: question.at, clock: props.clock }),
    ]),
    note("p", props.canAnswer ? "What AFClaude wants to know. Pick an answer below or write your own."
      : "What AFClaude wants to know. Those who run the project answer it.", { className: "item-text" },
    rich(question.text)),
    loose.length === 0 ? null : h("div", { className: "pictures" }, loose.map(thumb)),
    question.options.length === 0
      ? null
      : h("div", { className: paired.size === 0 ? "options" : "options options--pictured", "data-one": true },
        question.options.map((option) => {
        const value = `${option.key}) ${option.text}`;
        const label = [h("span", { className: "option-key" }, option.key), h("span", null, option.text)];
        const choice = !props.canAnswer
          ? note("div", "One of the possible answers. Those who run the project pick one.",
            { key: option.key, className: "option option--static" }, label)
          : h(Tooltip, {
            key: option.key,
            text: "Puts this answer in the box. Nothing is sent yet: add to it if you like, then press Answer.",
            control: true,
            children: h("button", {
              type: "button",
              className: text === value ? "option option--picked" : "option",
              "aria-pressed": text === value ? "true" : "false",
              onClick: () => {
                setText(value);
                setPicked(value);
                drafts?.set(keep, value);
                drafts?.set(`${keep}:picked`, value);
              },
            }, label),
          });
        const picture = paired.get(option.key);
        // the picture with the same letter stands right over its answer
        return paired.size === 0 ? choice : h("div", { key: option.key,
          className: text === value ? "choice choice--picked" : "choice" },
        [picture === undefined ? null : thumb(picture), choice]);
      })),
    !props.canAnswer
      ? null
      : h(Field, {
        placeholder: "Your answer",
        tip: "Your answer to this question: pick an option above to fill it in, or write your own.",
        button: "Answer",
        buttonTip: say`Sends your answer to the ${kw("taskManager", "task-manager")}, so waiting work can go on. The question moves to Past.`,
        value: text,
        onValue: setText,
        keep,
        onSend: (answer, files) => {
          const option = question.options.findIndex((one) => `${one.key}) ${one.text}`.trim() === answer);
          actions.answer(question.id, answer, files, answer === picked.trim() && option >= 0 ? option : undefined);
        },
      }),
  ]);
}

function ProposalCard(props: { readonly proposal: Proposal; readonly project: Project | null; readonly clock: Clock;
  readonly canAnswer: boolean; readonly owner: boolean; readonly actions: HomeActions }) {
  const { proposal, actions } = props;
  const mine = props.canAnswer && props.owner;
  const global = proposal.project === "";
  return note("article", mine
    ? say`A change to one of your ${kw("decision", "decisions")} waits for your yes or no.`
    : say`A change to a ${kw("decision", "decision")} waits for ${props.canAnswer ? "your " : "a "}yes or no.`,
  { ...themed(`item proposal${paintedClass(props.project)}`, props.project), "data-part": "" }, [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      paintedLine(props.project),
      h(Tooltip, {
        text: mine ? "Nothing changes behind your back: what you decided stays in force until you confirm here."
          : `What was decided stays in force until ${props.canAnswer ? "you have" : global ? "the owner has" : "someone has"} said yes or no.`,
        children: h("span", { className: "tag tag--decision" }, "Confirm a change"),
      }),
      h("span", { className: "spacer" }),
      h(Age, { at: proposal.at, clock: props.clock }),
    ]),
    note("p", `What Claude suggests to change, and why. Nothing changes before ${
      props.canAnswer ? "you confirm" : global ? "the owner confirms" : "someone confirms"}.`,
      { className: "item-text" }, rich(proposal.text)),
    !props.canAnswer ? note("p", global ? "Only the owner can say yes or no to this."
      : "Only editors and managers of this project can say yes or no to this.", { className: "dec-meta" },
      global ? "Waiting for the owner." : "Waiting for an editor or manager.") : h("div", { className: "actions" }, [
      h(Tooltip, {
        text: "Makes the change: the new version replaces the old one, and work follows it from now on.",
        control: true,
        children: h("button", { type: "button", className: "button",
          onClick: () => actions.decide(proposal.id, true) }, "Confirm"),
      }),
      h(Tooltip, {
        text: "Says no to the change. What was decided stays, and Claude carries on with it.",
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
  const count = data.questions.length + data.proposals.filter((proposal) => mayAnswer(data, proposal.project)).length + replies.length;
  return h("section", { className: "inbox" }, [
    h(Heading, {
      text: viewer ? "Open questions" : "Needs your input",
      count,
      tip: viewer ? "So you know what is open. Those who run the project answer; you can read along."
        : "Only what you can settle, so you miss nothing. Behind a question for you, only that work waits.",
    }),
    count === 0 && data.proposals.length === 0 ? note("p", "Nothing is waiting. New questions and changes to confirm show up here.",
      { className: "empty" },
    viewer ? "No open questions." : "Nothing needs you.") : null,
    ...data.questions.map((question) => h(QuestionCard, {
      key: question.id, question, project: projectOf(data, question.project), clock,
      canAnswer: mayAnswer(data, question.project), actions,
    })),
    ...data.proposals.map((proposal) => h(ProposalCard, {
      key: proposal.id, proposal, project: projectOf(data, proposal.project), clock,
      canAnswer: mayAnswer(data, proposal.project), owner: data.role === "owner", actions,
    })),
    replies.length === 0
      ? null
      : note("div", "Conversations that wait for your reply, newest first.", { className: "replies" }, [
        h("h3", null, h(Tooltip, {
          text: "Claude asked you something back. Answer under each one, or dismiss it once nothing is needed.",
          children: "Replies waiting for you",
        })),
        ...replies.map(({ project, thread }) => h(ThreadCard, {
          key: thread.id, project, thread, clock, actions, showProject: true,
        })),
      ]),
  ]);
}

function NoticeCard(props: { readonly notice: Notice; readonly project: Project | null; readonly clock: Clock;
  readonly canReply: boolean; readonly actions: HomeActions }) {
  const { notice, actions } = props;
  const [replying, setReplying] = useState(false);
  const keep = `notice:${notice.id}`;
  useReturned(keep, () => setReplying(true));
  const thread = notice.thread;
  return note("article", `News for you from AFClaude, ${ago(notice.at, props.clock.now)}. Nothing waits on it; dismiss it once seen.`,
    { ...themed(`item notice${paintedClass(props.project)}`, props.project), "data-part": "" }, [
    h("header", { className: "item-head" }, [
      h(ProjectTag, { project: props.project }),
      paintedLine(props.project),
      h("span", { className: "spacer" }),
      h(Age, { at: notice.at, clock: props.clock }),
    ]),
    h(Tooltip, {
      text: "News for you, nothing waits on it. Reply if you want something done.",
      className: "notice-title",
      children: h("strong", null, notice.title),
    }),
    note("p", "What happened. Reply below if you want something done about it.", { className: "item-text" },
      rich(notice.text)),
    notice.pictures === undefined && notice.files === undefined ? null
      : h(Files, { files: notice.files, pictures: notice.pictures }),
    notice.replies.length === 0 ? null : h(Bubbles, { messages: notice.replies, clock: props.clock,
      ...(props.canReply ? { onSuggest: (text: string) => actions.replyNotice(notice.id, text, [], true) } : {}),
      ...(props.canReply && thread !== undefined
        ? { onRetry: () => actions.retry(notice.project ?? "", thread) } : {}) }),
    replying
      ? h(Field, { placeholder: "Reply", button: "Send", keep,
        tip: say`Your reply, which goes to the ${kw("taskManager", "task-manager")}.`, onSend: (text, files) => {
          // the box goes with the reply: the focus stays at its notice (D-673)
          const card = document.activeElement?.closest<HTMLElement>("article");
          if (card) focusBlock(card);
          setReplying(false);
          actions.replyNotice(notice.id, text, files);
        } })
      : null,
    h("div", { className: "actions actions--quiet" }, [
      !props.canReply ? null : h(Tooltip, {
        text: say`Want something done? Opens a box whose text goes to the ${kw("taskManager", "task-manager")}.`,
        control: true,
        children: h("button", { type: "button", className: "link-button", "aria-expanded": replying ? "true" : "false",
          onClick: () => setReplying(!replying) }, "Reply"),
      }),
      h(Tooltip, {
        text: "Puts this notice away, for you alone. A new reply by AFClaude or somebody else brings it back.",
        control: true,
        children: h("button", { type: "button", className: "link-button",
          onClick: () => actions.dismissNotice(notice.id) }, "Dismiss"),
      }),
    ]),
  ]);
}

export function Notices(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  const shown = data.notices.filter(noticeShows);
  if (shown.length === 0) return null;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("section", { className: "notices" }, [
    h(Heading, {
      text: "Notices",
      count: shown.length,
      tip: "Keeps you informed without holding anything up: news for you, nothing waits on it.",
    }),
    ...newestFirst(shown, (notice) => [notice.at, ...notice.replies.map((reply) => reply.at)])
      .map((notice) => h(NoticeCard, {
      key: notice.id, notice, clock, actions,
      project: projectOf(data, notice.project),
      // one who may only read a project sees its notices, without a box (D-196, D-635)
      canReply: notice.project === null || mayAnswer(data, notice.project),
    })),
  ]);
}
