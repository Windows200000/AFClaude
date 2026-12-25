// Home (design F1, docs/phase6a_plan.md step S1): the inbox first, then the glance, then one
// block per project with its threads and its message box, then what is already settled
// (D-365). A pure function of HomeData; no data access here (6c connects it).
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "./explain.ts";
import { leaving } from "../motion.ts";
import { Inbox, Notices } from "./inbox.ts";
import { isQueued, Queued, SendState, settled, ThreadCard } from "./messages.ts";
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
    short: `If this needs an answer now, it costs about ${cost} of a session extra, once.`,
    verbose: "The task-manager's chat is no longer cached, so it has to be read again before it can answer. "
      + "A message kept for the next run costs nothing extra.",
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
  const mine = project.canWrite
    ? newestFirst(project.threads.filter((thread) => !thread.needsYou), threadTimes) : [];
  const threads = mine.filter((thread) => !isQueued(thread) && settled(thread).length > 0);
  const queued = mine.filter(isQueued);
  return note("article", tip(`Everything about ${project.name}: its message box and its conversations.`,
    project.canWrite ? "Write in the box; the newest conversation comes first below it."
      : "You can read it here; writing is for those who run the project."), themed("project", project), [
    h("header", { className: "item-head" }, [
      h("h3", null, h(Tooltip, {
        short: `Project ${project.name}, colour ${colorName(project.color)}.`,
        verbose: `Project ${project.name}, colour ${colorName(project.color)}. ${PROJECT_MORE}`,
        children: project.name,
      })),
      project.current
        ? h(Tooltip, {
          short: data.holding.kind === "now" ? "Being worked on right now." : "The project in turn.",
          verbose: "AFClaude works on one project at a time, by your ranking. This is the one whose turn it is.",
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
          tip: {
            short: "Answered now or kept for the next run: AFClaude decides.",
            verbose: "A question that can't wait is answered right away. Anything else is noted and picked up "
              + "with the next piece of work on this project.",
          },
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
      tip: "Your projects. Write to one in its box.",
      verbose: "Write to a project in its box: a question is answered right away, the rest waits for its next run.",
    }),
    data.projects.length === 0 ? note("p", tip("There is no project here yet.",
      "Once AFClaude works on one, it gets its own block with a message box."), { className: "empty" },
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
      short: "Answered, confirmed and put away.",
      verbose: "Settled questions and decisions and the conversations you dismissed. Press to open.",
      children: ["Past", h("span", { className: "count count--quiet" }, String(data.past.length))],
    })),
    h("ul", null, data.past.map((item) => {
      const project = projectOf(data, item.project);
      return note("li", tip("Settled: what it was about and how it ended.",
        "Kept so that you can look it up. Nothing here is waiting for anyone."),
      { key: item.id, ...themed("past-item", project) }, [
        h(ProjectTag, { project }),
        h("span", { className: "past-text" }, item.text),
        h("span", { className: "past-outcome" }, item.outcome),
        h(Age, { at: item.at, clock }),
      ]);
    })),
  ]);
}

export function Home(props: { readonly data: HomeData; readonly actions: HomeActions }) {
  const { data, actions } = props;
  if (data.load === "loading") {
    return h("div", { className: "home-state", "aria-busy": "true" }, [
      note("p", tip("The page is fetching its data.", "It shows nothing until that is here."),
        { className: "empty" }, "Loading…"),
    ]);
  }
  if (data.load === "unreachable") {
    return h("div", { className: "home-state" }, h("div", { className: "problem", role: "alert" }, [
      h(Tooltip, {
        short: "The page got no answer.",
        verbose: "The server that AFClaude runs on did not answer. It may be restarting, or your connection is down.",
        children: h("strong", null, "Can't reach AFClaude"),
      }),
      note("p", tip("What that means for this page.", "Nothing old is shown as if it were current."), {},
        "Nothing on this page could be loaded."),
      h(Tooltip, {
        short: "Load the page's data again.",
        verbose: "Asks the server once more. Nothing else changes.",
        control: true,
        children: h("button", { type: "button", className: "button", onClick: () => actions.reload() }, "Try again"),
      }),
    ]));
  }
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("div", { className: "home" }, [
    h("div", { className: "home-top" }, [
      ...data.problems.filter((problem) => problem.kind === "login").map((problem) =>
        note("div", tip("Why nothing is running.", "It stays here until the sign-in works again."),
          { key: problem.kind, className: "problem", role: "alert" }, [
          h(Tooltip, {
            short: "AFClaude can't use Claude right now.",
            verbose: "The sign-in of the Claude app on the server ran out. Until it is renewed there, no work starts.",
            children: h("strong", null, "Claude is signed out"),
          }),
          h("p", null, ["Nothing can run since ", h(TimeAt, { at: problem.since, clock }),
            ". To fix it, sign in to Claude again on the server: it can't be done from here or from your phone's "
            + "Claude app."]),
        ])),
      // the bar and the tile already say "Paused": a box only when AFClaude stopped itself, with why
      data.paused === null || !data.paused.byError
        ? null
        : note("div", tip("Why AFClaude stopped itself, and when.",
          "Fix the cause, then press the button at the top to let it work again."), { className: "stopped" }, [
          h(Tooltip, {
            short: "AFClaude paused itself.",
            verbose: "Something went wrong, so it starts nothing new until you resume it with the button at the top.",
            children: h("strong", null, data.paused.reason),
          }),
          h("span", null, ["since ", h(TimeAt, { at: data.paused.since, clock })]),
        ]),
      h(Inbox, { data, actions }),
      h(Notices, { data, actions }),
    ]),
    h(Overview, { data }),
    h("div", { className: "home-rest" }, [h(Projects, { data, actions }), h(Past, { data })]),
  ]);
}
