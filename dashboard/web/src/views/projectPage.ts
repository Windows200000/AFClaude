// One project's page: its name and what it is for, its controls, its message box with the latest conversation
// first (D-461), then its plan (phases, D-453), or for a background project its flow and schedule
// (D-485 to D-487), and where its decisions and notes are. The order among projects is not set here.
import { kw, say } from "../glossary.ts";
import { h, type ComponentChildren } from "preact";
import { useId, useState } from "preact/hooks";
import { SlideTrack } from "../components/slideSwitch.ts";
import { Tooltip } from "../components/tooltip.ts";
import { formatDuration } from "../format.ts";
import { colorName } from "../projectColor.ts";
import { note } from "./explain.ts";
import { isQueued, Queued, SendState, settled, ThreadCard } from "./messages.ts";
import { PhaseTile, Subtasks } from "./overview.ts";
import { Age, Field, themed, TimeAt, type Clock } from "./parts.ts";
import { Editable } from "./projectEdit.ts";
import { STATE_TIPS, StateMark } from "./projectParts.ts";
import { mayManage, progress, stateOf, type Background, type ProjectInfo, type ProjectsActions, type ProjectsData }
  from "./projectTypes.ts";
import type { LinkProps, ProjectsProps } from "./projects.ts";
import { newestFirst, threadTimes } from "./types.ts";

interface PageProps {
  readonly project: ProjectInfo;
  readonly data: ProjectsData;
  readonly actions: ProjectsActions;
}

/** Where nothing is to be done and nothing waits: said calmly, with the way on (D-484). */
const isEmpty = (project: ProjectInfo): boolean => project.background === null && project.phases.length === 0
  && project.activity === "idle";

function RunNow(props: PageProps) {
  const { project, actions } = props;
  const running = project.activity === "working" && !project.paused;
  const off = project.paused || running;
  const why = project.paused ? "It is paused: switch it on first."
    : running ? "It is being worked on already."
      : "Starts it straight away, ahead of its turn and outside the set hours. It uses your Claude usage.";
  return h(Tooltip, {
    text: why,
    control: true,
    children: h("button", {
      type: "button",
      className: "button button--quiet pj-run",
      "aria-disabled": off ? "true" : undefined,
      onClick: () => {
        if (!off) actions.runNow(project.id);
      },
    }, running ? "Running…" : "Run now"),
  });
}

function PauseSwitch(props: PageProps) {
  const { project, actions } = props;
  return h(Tooltip, {
    text: project.paused ? "Paused: nothing new starts in this project. Press to let it go on."
      : "On: AFClaude works on it when its turn comes. Press to pause only this project.",
    control: true,
    className: "automation",
    children: h("button", {
      type: "button",
      className: `${project.paused ? "pill pill--paused" : "pill"} sw`,
      "aria-label": `${project.paused ? "Resume" : "Pause"} ${project.name}`,
      onClick: () => actions.setPaused(project.id, !project.paused),
    }, h(SlideTrack, { level: project.paused ? "warn" : "ok", knob: project.paused ? "left" : "right",
      word: project.paused ? "Paused" : "On", icon: project.paused ? "play" : "pause" })),
  });
}

function Head(props: PageProps) {
  const { project, data, actions } = props;
  const manage = mayManage(data, project);
  const state = stateOf(project);
  return h("header", { className: "pj-head" }, [
    project.builtIn || !manage
      ? note("h1", project.builtIn
        ? "AFClaude's own project, on every install. It can't be renamed or deleted."
        : "The project's name. Those who run it can change it.", { className: "pj-title" }, project.name)
      : h(Editable, {
        key: "name", as: "h1", className: "pj-title", value: project.name, what: "name",
        tip: "The project's name, shown everywhere and told to Claude. Press Rename to change it.",
        button: "Rename", required: true, onSave: (name) => actions.rename(project.id, name),
      }),
    h("div", { className: "pj-controls" }, [
      h(Tooltip, { text: STATE_TIPS[state], children: h(StateMark, { state }) }),
      project.builtIn ? h(Tooltip, {
        text: "AFClaude's own project, on every install: it can be paused, but not renamed or deleted.",
        children: h("span", { className: "tag" }, "Built in"),
      }) : null,
      h("span", { className: "spacer" }),
      manage ? h(PauseSwitch, props) : null,
      manage && project.background === null && !isEmpty(project) ? h(RunNow, props) : null,
    ]),
  ]);
}

function About(props: PageProps) {
  const { project, data, actions } = props;
  if (project.builtIn || !mayManage(data, project)) {
    return note("p", "What the project is for: the goal AFClaude works towards.", { className: "pj-description" },
      project.about);
  }
  return h(Editable, {
    key: "about", as: "p", className: "pj-description", value: project.about, what: "description", multiline: true,
    tip: "What the project is for: the goal AFClaude works towards. A change is told to Claude once.",
    button: "Edit", placeholder: "What is it for?", onSave: (about) => actions.describe(project.id, about),
  });
}

function Conversation(props: PageProps) {
  const { project, data, actions } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const mine = project.canWrite
    ? newestFirst(project.threads.filter((thread) => !thread.needsYou), threadTimes) : [];
  // one that asks the reader something stands first: this page is where it is answered
  const asking = project.canWrite
    ? newestFirst(project.threads.filter((thread) => thread.needsYou), threadTimes) : [];
  const threads = [...asking, ...mine.filter((thread) => !isQueued(thread) && settled(thread).length > 0)];
  const queued = mine.filter(isQueued);
  const empty = isEmpty(project);
  return h("section", { className: "pj-talk" }, [
    project.canWrite
      ? h("div", { className: "composer" }, [
        h(Queued, { threads: queued, clock,
          onFollowUp: (id, text, files) => actions.followUp(project.id, id, text, files) }),
        h(Field, {
          placeholder: empty ? "Give it something to do…" : "Message…",
          label: `Message to ${project.name}`,
          button: "Send",
          tip: say`Just write. AFClaude decides, ${kw("sorting", "now or next run")}, so that you don't spend usage for nothing.`,
          onSend: (text, files) => actions.send(project.id, text, files),
        }),
        h(SendState, { threads: project.threads }),
      ])
      : note("p", "Writing here is for those who run the project.", { className: "empty" },
        "You can look, not write."),
    threads.length === 0 ? null : h("div", { className: "threads" }, threads.map((thread) =>
      h(ThreadCard, { key: thread.id, project, thread, clock, actions }))),
  ]);
}

function Section(props: { readonly title: string; readonly tip: string; readonly className: string;
  readonly aside?: string; readonly children: ComponentChildren }) {
  return h("section", { className: `pj-section ${props.className}` }, [
    h("h2", null, h(Tooltip, { text: props.tip, children: [props.title,
      props.aside === undefined ? null : h("span", { className: "pj-aside" }, props.aside)] })),
    props.children,
  ]);
}

function Plan(props: PageProps) {
  const { project } = props;
  const [open, setOpen] = useState<string | null>(null);
  const panel = useId();
  const shown = project.phases.find((phase) => phase.id === open && phase.subtasks.length > 0);
  const { done, total } = progress(project.phases);
  return h(Section, {
    title: "Plan", className: "pj-plan phases", aside: `${done}/${total}`,
    tip: "Where the project stands, step by step. The colour tells how far each one is, the time when it is done.",
    children: [
      h("div", { className: "phase-grid" }, project.phases.map((phase, index) => h(PhaseTile, {
        key: phase.id, phase, number: index + 1, open: shown?.id === phase.id, panel,
        onToggle: () => setOpen((current) => current === phase.id ? null : phase.id),
      }))),
      shown === undefined ? null : h(Subtasks, { key: shown.id, id: panel, phase: shown }),
    ],
  });
}

function Empty(props: PageProps) {
  const { project } = props;
  return h(Section, {
    title: "Nothing to do", className: "pj-empty",
    tip: "A project can rest: its decisions are kept, and new work starts where you left off.",
    children: note("p", "Nothing is wrong: it waits until you want something done.", {},
      project.decisions === 0 ? "It waits for your first wish."
        : "Its decisions are kept. Write to it when you want something done."),
  });
}

function Flow(props: PageProps & { readonly background: Background }) {
  const { project, data, background } = props;
  const clock: Clock = { now: data.now, timeZone: data.timeZone };
  const { last, schedule, nextAt, latestAfterDays } = background;
  const fact = (name: string, tip: string, value: ComponentChildren) => h("div", { className: "pj-fact" }, [
    h("dt", null, h(Tooltip, { text: tip, children: name })),
    h("dd", null, value),
  ]);
  return h(Section, {
    title: "Each run", className: "pj-flow",
    tip: "Background work: the same steps every time, with no plan that ends.",
    children: [
      h("ol", { className: "pj-steps" }, background.steps.map((step, index) => h("li", { key: index },
        h(Tooltip, { text: `Step ${index + 1} of ${background.steps.length}, done in this order each time.`,
          children: step })))),
      h("dl", { className: "pj-facts" }, [
        fact("Runs", schedule === null ? "It never starts by itself: only when somebody presses Run now."
          : "When it starts by itself. More important work may go first.", note("span",
          schedule === null ? "It never starts by itself." : "Its schedule.", {},
          schedule ?? "Only when you press the button")),
        latestAfterDays === null || schedule === null ? null : fact("Waits",
          "It lets more important work go first, but not for ever.", note("span",
          "After this long it is started even if other work waits.", {},
          `at the latest after ${latestAfterDays} days`)),
        fact("Last run", "How it went the last time.", last === null
          ? note("span", "It has not run yet.", {}, "Never yet")
          : h("span", { className: "pj-last" }, [
            h(Age, { at: last.at, clock }),
            note("span", last.ok ? "All its steps were done." : "It stopped early.",
              { className: last.ok ? "status-ok" : "status-error" }, last.ok ? "✓ Went well" : "✕ Failed"),
            note("span", "What it found.", { className: "pj-found" }, last.text),
          ])),
        nextAt === null || schedule === null || project.paused ? null : fact("Next",
          "When it is due again.", [h(TimeAt, { at: nextAt, clock }), note("span", "How long until then.",
            { className: "pj-aside" }, `in ${formatDuration(Date.parse(nextAt) - Date.parse(data.now))}`)]),
      ]),
      mayManage(data, project) ? h(RunNow, props) : null,
    ],
  });
}

function Colour(props: PageProps & { readonly settings: LinkProps }) {
  const { project, data, settings } = props;
  return h("div", { className: "pj-colour" }, [
    h(Tooltip, {
      text: `The project's colour, ${colorName(project.color)}: how you know what is its own, everywhere.`,
      children: h("span", { className: "pj-swatch-line" }, [
        h("span", { className: "pj-swatch", "aria-hidden": "true" }),
        h("code", null, project.color),
      ]),
    }),
    mayManage(data, project) ? h(Tooltip, {
      text: "Opens the colour picker, where every project's colour is chosen.",
      control: true,
      children: h("a", { className: "link-button", ...settings }, "Change colour"),
    }) : null,
  ]);
}

export function ProjectPage(props: PageProps & { readonly back: LinkProps; readonly page: ProjectsProps["page"] }) {
  const { project, back, page } = props;
  const link = (name: "decisions" | "docs", label: string, count: number, tip: string) => h(Tooltip, {
    text: tip,
    control: true,
    children: h("a", { className: "pj-link", ...page(name) }, [label, h("span", { className: "pj-aside" },
      String(count))]),
  });
  return h("article", themed("pj-page", project), [
    h(Tooltip, { text: "Back to all projects.", control: true, className: "pj-back",
      children: h("a", { className: "link-button", ...back }, "‹ All projects") }),
    h(Head, props),
    h(About, props),
    h("div", { className: "pj-columns" }, [
      h(Conversation, props),
      h("div", { className: "pj-side" }, [
        project.background !== null ? h(Flow, { ...props, background: project.background })
          : project.phases.length > 0 ? h(Plan, props) : null,
        isEmpty(project) ? h(Empty, props) : null,
        h("nav", { className: "pj-links", "aria-label": `More of ${project.name}` }, [
          link("decisions", "Decisions", project.decisions, "What was settled for this project, in the words used."),
          link("docs", "Notes", project.notes, "Its goals, its progress and what went wrong."),
        ]),
        h(Colour, { ...props, settings: page("settings") }),
      ]),
    ]),
  ]);
}
