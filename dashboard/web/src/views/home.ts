// Home (design F1, docs/phase6a_plan.md step S1): the inbox first, then the glance, then one
// block per project with its important tasks and its message box, then what is already settled
// (D-365). A pure function of HomeData; no data access here (6c connects it).
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { Inbox, Notices } from "./inbox.ts";
import { isQueued, Queued, SendState, settled, ThreadCard } from "./messages.ts";
import { Overview } from "./overview.ts";
import { Age, Field, Heading, WhenText, type Clock } from "./parts.ts";
import { cacheMinutes, rereadLevel } from "./tiles.ts";
import { statusClass } from "../theme.ts";
import type { HomeActions, HomeData, Project, Task, TaskState } from "./types.ts";

const TASK_WORDS: Readonly<Record<TaskState, string>> = {
  blocked: "Stopped: needs your input",
  doing: "Being worked on",
  next: "Important, up next",
  later: "Later",
};

function TaskRow(props: { readonly task: Task }) {
  const { task } = props;
  return h("li", { className: `task task--${task.state}` }, [
    h(Tooltip, {
      short: `${TASK_WORDS[task.state]}.`,
      className: "dot-wrap",
      children: h("span", { className: "dot", role: "img", "aria-label": TASK_WORDS[task.state] }),
    }),
    h("span", null, task.title),
  ]);
}

function Tasks(props: { readonly tasks: readonly Task[] }) {
  const [all, setAll] = useState(false);
  const important = props.tasks.filter((task) => task.state !== "later");
  const minor = props.tasks.filter((task) => task.state === "later");
  return h("div", { className: "tasks" }, [
    h("ul", null, (all ? [...important, ...minor] : important).map((task) => h(TaskRow, { key: task.id, task }))),
    minor.length === 0
      ? null
      : h("button", { type: "button", className: "link-button", "aria-expanded": all ? "true" : "false",
        onClick: () => setAll((value) => !value) }, all ? "Show less" : `+${minor.length} more`),
  ]);
}

/** Beside "Send" when the cache is cold, so an answer now would read the whole chat again (D-237); a
 * message that is only kept for later costs nothing extra. */
function RereadHint(props: { readonly data: HomeData }) {
  const cache = props.data.owner?.cache ?? null;
  if (cache === null || cacheMinutes(cache, props.data.now) > 0) return null;
  const cost = `${cache.rereadSession.toFixed(1)}%`;
  return h(Tooltip, {
    short: `If this needs an answer now, it costs about ${cost} of a session extra, once.`,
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
  const mine = project.canWrite ? project.threads.filter((thread) => !thread.needsYou) : [];
  const threads = mine.filter((thread) => !isQueued(thread) && settled(thread).length > 0);
  const queued = mine.filter(isQueued);
  return h("article", { className: "project" }, [
    h("header", { className: "item-head" }, [
      h("h3", null, project.name),
      project.current
        ? h(Tooltip, {
          short: data.holding.kind === "now" ? "Being worked on right now." : "The project in turn.",
          children: h("span", { className: "tag tag--current" }, "Current"),
        })
        : null,
    ]),
    project.tasks.length === 0 ? h("p", { className: "empty" }, "No open tasks.") : h(Tasks, { tasks: project.tasks }),
    threads.length === 0
      ? null
      : h("div", { className: "threads" }, threads.map((thread) =>
        h(ThreadCard, { key: thread.id, project, thread, clock, actions }))),
    // one box per project (D-444): the person just writes, the message sorting decides whether it is answered
    // now or waits for the next run
    project.canWrite
      ? h("div", { className: "composer" }, [
        h(Queued, { threads: queued, clock, onFollowUp: (id, text) => actions.followUp(project.id, id, text) }),
        h(Field, {
          placeholder: "Message…",
          label: `Message to ${project.name}`,
          button: "Send",
          // the cache figures are the current project's (one task-manager chat per project)
          hint: project.current ? h(RereadHint, { data }) : null,
          tip: {
            short: "Answered now or kept for the next run: AFClaude decides.",
            verbose: "A question that can't wait is answered right away. Anything else is noted and picked up "
              + "with the next piece of work on this project.",
          },
          onSend: (text) => actions.send(project.id, text),
        }),
        h(SendState, { threads: project.threads }),
      ])
      : null,
  ]);
}

function Projects(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("section", { className: "projects" }, [
    h(Heading, {
      text: "Projects",
      tip: "Your projects and their most important tasks.",
      verbose: "Write to a project in its box: a question is answered right away, the rest waits for its next run.",
    }),
    data.projects.length === 0 ? h("p", { className: "empty" }, "No projects yet.") : null,
    ...data.projects.map((project) => h(ProjectBlock, { key: project.id, project, data, clock, actions })),
  ]);
}

function Past(props: { readonly data: HomeData }) {
  const { data } = props;
  if (data.past.length === 0) return null;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("details", { className: "past" }, [
    h("summary", null, h(Tooltip, {
      short: "Answered, confirmed and put away.",
      children: ["Past", h("span", { className: "count count--quiet" }, String(data.past.length))],
    })),
    h("ul", null, data.past.map((item) => h("li", { key: item.id }, [
      h("span", { className: "tag" }, item.project),
      h("span", { className: "past-text" }, item.text),
      h("span", { className: "past-outcome" }, item.outcome),
      h(Age, { at: item.at, clock }),
    ]))),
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
      h("strong", null, "Can't reach AFClaude"),
      h("p", null, "Nothing on this page could be loaded."),
      h("button", { type: "button", className: "button", onClick: () => actions.reload() }, "Try again"),
    ]));
  }
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("div", { className: "home" }, [
    h("div", { className: "home-top" }, [
      ...data.problems.filter((problem) => problem.kind === "login").map((problem) =>
        h("div", { key: problem.kind, className: "problem", role: "alert" }, [
          h("strong", null, "Claude is signed out"),
          h("p", null, ["Nothing can run since ", h(WhenText, { at: problem.since, clock }),
            ". To fix it, sign in to Claude again on the server: it can't be done from here or from your phone's "
            + "Claude app."]),
        ])),
      // the bar and the tile already say "Paused": a box only when AFClaude stopped itself, with why
      data.paused === null || !data.paused.byError
        ? null
        : h("div", { className: "stopped" }, [
          h("strong", null, data.paused.reason),
          h("span", null, ["since ", h(WhenText, { at: data.paused.since, clock })]),
        ]),
      h(Inbox, { data, actions }),
      h(Notices, { data, actions }),
    ]),
    h(Overview, { data }),
    h("div", { className: "home-rest" }, [h(Projects, { data, actions }), h(Past, { data })]),
  ]);
}
