// Home (design F1, docs/phase6a_plan.md step S1): the inbox first, then the glance, then one
// block per project with its threads and its message box, then what is already settled
// (D-365). A pure function of HomeData; no data access here (6c connects it).
import { kw, say } from "../glossary.ts";
import { Fragment, h } from "preact";
import { CopyBox } from "../components/copyBox.ts";
import { blocks, plain, rich } from "../richText.ts";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark, paintedClass, paintedLine } from "../components/marked.ts";
import { note } from "./explain.ts";
import { leaving } from "../motion.ts";
import { Inbox, Notices } from "./inbox.ts";
import { Bubbles, isQueued, Queued, SendState, settled, ThreadCard } from "./messages.ts";
import { Overview } from "./overview.ts";
import { Age, Field, Heading, PROJECT_MORE, ProjectTag, themed, TimeAt, type Clock } from "./parts.ts";
import { cacheMinutes, rereadLevel } from "./tiles.ts";
import { colorName } from "../projectColor.ts";
import { statusClass } from "../theme.ts";
import { newestFirst, projectOf, threadTimes, type HomeActions, type HomeData, type Project } from "./types.ts";

/** Beside "Send" when the cache is cold, so an answer now would read the whole chat again (D-237); a
 * message that is only kept for later costs nothing extra. */
function RereadHint(props: { readonly data: HomeData }) {
  const cache = props.data.owner?.cache ?? null;
  if (cache === null || cacheMinutes(cache, props.data.now) > 0) return null;
  const cost = `${cache.rereadSession.toFixed(1)}%`;
  return h(Tooltip, {
    text: say`Before you send: an answer now takes about ${cost} of your 5 hours extra, once. Read with the ${
      kw("run", "next run")}, it costs nothing extra.`,
    className: "input-cost",
    children: h("span", { className: statusClass(rereadLevel(cache.rereadSession)) }, `+${cost} if now`),
  });
}

function ProjectBlock(props: { readonly project: Project; readonly data: HomeData; readonly clock: Clock;
  readonly actions: HomeActions }) {
  const { project, data, clock, actions } = props;
  // a thread shows once: one that asks the reader something sits in the inbox instead (D-324), and one
  // only kept for the next run sits in the list at the message box (D-250); a message just sent is only
  // the loading mark at the box until it is sorted (D-246)
  // someone who may only read sees the conversations too (D-196), and as cards all of them: there is no box
  const mine = newestFirst(project.threads.filter((thread) => !(project.canWrite && thread.needsYou)), threadTimes);
  const threads = mine.filter((thread) => !(project.canWrite && isQueued(thread)) && settled(thread).length > 0);
  const queued = project.canWrite ? mine.filter(isQueued) : [];
  return note("article", project.canWrite ? "" : "You can read along here; writing is for those who run it.",
    themed(`project${paintedClass(project)}`, project), [
    paintedLine(project),
    h("header", { className: "item-head" }, [
      h("h3", null, project.highlighted === true
        ? h("span", themed(`pj-name${litClass(project)}`, project), [project.name, litMark(project)]) : project.name),
      project.current
        ? h(Tooltip, {
          text: data.holding.kind === "now" ? say`Being worked on right now, in a ${kw("run", "run")}.`
            : "The project whose turn it is: first in your priority order.",
          children: h("span", { className: "tag tag--current" }, "Current"),
        })
        : null,
    ]),
    // one box per project (D-444): the person just writes, the message sorting decides whether it is answered
    // now or waits for the next run
    project.canWrite
      ? h("div", { className: "composer" }, [
        h(Queued, { threads: queued, clock, onFollowUp: (id, text, files) => actions.followUp(project.id, id, text, files) }),
        h(Field, {
          placeholder: "Message…",
          label: `Message to ${project.name}`,
          button: "Send",
          // the cache figures are the current project's (one task-manager chat per project)
          hint: project.current ? h(RereadHint, { data }) : null,
          tip: say`Just write. It is answered now, or read with the ${kw("run", "next run")}, so no usage is spent for nothing.`,
          onSend: (text, files) => actions.send(project.id, text, files),
        }),
        h(SendState, { threads: project.threads }),
      ])
      : null,
    // the newest conversation first, under the box
    threads.length === 0
      ? null
      : h("div", { className: "threads" }, threads.map((thread) =>
        h(ThreadCard, { key: thread.id, project, thread, clock, actions }))),
  ]);
}

function Projects(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("section", { className: "projects" }, [
    h(Heading, {
      text: "Projects",
      tip: "Your projects. Write to one in its box: a question is answered right away, the rest waits.",
    }),
    data.projects.length === 0 ? note("p",
      "No project here yet. Once AFClaude works on one, it gets its own block with a message box.",
      { className: "empty" },
    "No projects yet.") : null,
    ...data.projects.map((project) => h(ProjectBlock, { key: project.id, project, data, clock, actions })),
  ]);
}

function Past(props: { readonly data: HomeData }) {
  const { data } = props;
  if (data.past.length === 0) return null;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("details", { className: "past" }, [
    h("summary", {
      onClick: (event: Event) => {
        // about to close: the list fades where it was
        const details = (event.currentTarget as Element).parentElement as HTMLDetailsElement | null;
        if (details?.open === true) leaving(details.querySelector("ul"));
      },
    }, h(Tooltip, {
      text: say`So you can look things up: settled questions, ${kw("decision", "decisions")} and dismissed conversations. Press to open.`,
      children: ["Past", h("span", { className: "count count--quiet" }, String(data.past.length))],
    })),
    h("ul", null, data.past.map((item) => {
      const project = projectOf(data, item.project);
      return note("li", "Settled, kept so you can look it up: what it was about and how it ended.",
      { key: item.id, ...themed(`past-item${paintedClass(project)}`, project) }, [
        paintedLine(project),
        h(ProjectTag, { project }),
        item.more === undefined ? h("span", { className: "past-text" }, plain(item.text))
          : h("details", { className: "past-text past-more" }, [
            h("summary", null, plain(item.text)),
            h("p", null, rich(item.more.text)),
            item.more.replies.length === 0 ? null : h(Bubbles, { messages: item.more.replies, clock }),
          ]),
        h("span", { className: "past-outcome" }, item.outcome),
        h(Age, { at: item.at, clock }),
      ]);
    })),
  ]);
}

/** The pause's own words: what is read in bold, a text to copy under it with its button (D-680). */
function PausedReason(props: { readonly reason: string }) {
  const found = blocks(props.reason);
  const first = found[0];
  return h(Fragment, null, [
    h(Tooltip, {
      text: "Something went wrong, so to spare your usage it starts nothing new until you resume it.",
      children: h("strong", null, first !== undefined && "prose" in first ? first.prose : "AFClaude stopped itself"),
    }),
    found.length === 1 ? null : h("span", { className: "stopped-more" }, found.slice(1).map((block, index) =>
      "code" in block ? h(CopyBox, { key: index, code: block.code }) : h(Fragment, { key: index }, block.prose))),
  ]);
}

export function Home(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  if (data.load === "loading") {
    return h("div", { className: "home-state", "aria-busy": "true" }, [
      h("p", { className: "empty" }, "Loading…"),
    ]);
  }
  if (data.load === "unreachable") {
    return h("div", { className: "home-state" }, h("div", { className: "problem", role: "alert" }, [
      h(Tooltip, {
        text: "The server AFClaude runs on did not answer. It may be restarting, or your connection is down.",
        children: h("strong", null, "Can't reach AFClaude"),
      }),
      note("p", "So that you never take something old for current, nothing is shown.", {},
        "Nothing on this page could be loaded."),
      h(Tooltip, {
        text: "Asks the server once more. Nothing else changes.",
        control: true,
        children: h("button", { type: "button", className: "button", onClick: () => actions.reload() }, "Try again"),
      }),
    ]));
  }
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("div", { className: "home" }, [
    h("div", { className: "home-top" }, [
      ...data.problems.filter((problem) => problem.kind === "login").map((problem) =>
        note("div", "Why nothing gets done right now. It stays here until the sign-in works again.",
          { key: problem.kind, className: "problem", role: "alert" }, [
          h(Tooltip, {
            text: "No work starts: the sign-in of the Claude account on the server ran out.",
            children: h("strong", null, "Claude is signed out"),
          }),
          h("p", null, ["Nothing can run since ", h(TimeAt, { at: problem.since, clock }),
            ". To fix it, sign in to Claude again on the server: it can't be done from here or from your phone's "
            + "Claude app."]),
          problem.text === undefined ? null : h("p", null, rich(problem.text)),
        ])),
      // the bar and the tile already say "Paused": a box only when AFClaude stopped itself, with why
      data.paused === null || !data.paused.byError
        ? null
        : note("div", "Why AFClaude stopped itself. Fix the cause, then press the button at the top to let it work again.",
          { className: "stopped" }, [
          h(PausedReason, { reason: data.paused.reason }),
          h("span", null, ["since ", h(TimeAt, { at: data.paused.since, clock })]),
        ]),
      h(Inbox, { data, actions }),
      h(Notices, { data, actions }),
    ]),
    data.overviewUnbuilt === undefined ? h(Overview, { data })
      : h("p", { className: "unbuilt", role: "status" }, data.overviewUnbuilt),
    h("div", { className: "home-rest" }, [h(Projects, { data, actions }), h(Past, { data })]),
  ]);
}
