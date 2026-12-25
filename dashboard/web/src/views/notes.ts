// The Notes page (design F9): first what the reader comes for, what happened last and what is next; below it,
// for all projects or one, the progress by day, the goals and the reports to read. Notices already put away are
// at the bottom, closed (D-365).
import { h } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say, type Text } from "../glossary.ts";
import { formatAge, formatFull, formatWhen } from "../format.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { note } from "./explain.ts";
import { Bubbles } from "./messages.ts";
import { themed, type Clock } from "./parts.ts";
import {
  byDay, dayName, GOAL_ORDER, type Goal, type GoalState, type NotesData, type Report,
} from "./notesModel.ts";
import type { Project } from "./types.ts";

export type Tab = "progress" | "goals" | "reports";

const TABS: readonly { readonly id: Tab; readonly label: string; readonly tip: Text }[] = [
  { id: "progress", label: "Progress", tip: "What was done, day by day, the newest first." },
  { id: "goals", label: "Goals", tip: "What each project is for, and what of it is done, in work or open." },
  { id: "reports", label: "Reports", tip: "Longer write-ups to read: what was found out, reviewed or compared." },
];
/** Progress entries drawn at first. */
const PAGE = 20;

const projectOf = (data: NotesData, id: string | null): Project | null =>
  data.projects.find((project) => project.id === id) ?? null;
const nameOf = (project: Project | null): string => project === null ? "All projects" : project.name;

function clockTime(at: string, clock: Clock): string {
  const when = formatWhen(at, clock.now, clock.timeZone);
  return `${when.hour}:${when.minutes ?? "00"}`;
}

function Glance(props: { readonly data: NotesData; readonly clock: Clock }) {
  const { data, clock } = props;
  const run = data.lastRun;
  if (run === null && data.next.length === 0) return null;
  const next = data.nextAt === null ? null : formatWhen(data.nextAt, data.now, data.timeZone);
  return h("div", { className: "glance" }, [
    run === null ? null : h("section", { className: "glance-part" }, [
      h("h2", null, note("span", say`What the last ${kw("run", "run")} got done.`, {}, "Last run")),
      note("p", `From ${formatFull(run.from, data.timeZone)} to ${formatFull(run.to, data.timeZone)}.`,
        { className: "glance-when" },
        `${dayName(run.from, data.now, data.timeZone)} ${clockTime(run.from, clock)} to ${clockTime(run.to, clock)}`),
      ...run.projects.map((item) => {
        const project = projectOf(data, item.project);
        return note("div", `What was done for ${nameOf(project)}${item.stuck === null ? "." : ", and what stopped."}`,
          themed("line", project), [
            h("h3", null, nameOf(project)),
            h("ul", null, item.done.map((what) => h("li", { key: what }, what))),
            item.stuck === null ? null : h("p", { className: "stuck" }, [
              h("b", null, "Stopped: "), item.stuck,
            ]),
          ]);
      }),
    ]),
    data.next.length === 0 ? null : h("section", { className: "glance-part" }, [
      h("h2", null, note("span", "What comes next, in this order.", {}, "Next")),
      note("p", "When work may start next, if you leave the usage unused until then.", { className: "glance-when" },
        next === null ? "Start not known" : `${next.day} from ${next.hour}:${next.minutes ?? "00"}`),
      h("ol", { className: "upcoming" }, data.next.map((item) => {
        const project = projectOf(data, item.project);
        return h("li", { key: `${item.project} ${item.what}`, ...themed("line", project) },
          note("span", `Planned for ${nameOf(project)}.`, {}, [h("b", null, nameOf(project)), `: ${item.what}`]));
      })),
    ]),
  ]);
}

const GOAL_WORDS: Readonly<Record<GoalState, string>> = { done: "Done", doing: "In work", open: "Open" };
const GOAL_TIPS: Readonly<Record<GoalState, string>> = {
  done: "Reached: nothing more to do for it.",
  doing: "Being worked on now or in the coming runs.",
  open: "Not started yet.",
};

function Goals(props: { readonly data: NotesData; readonly shown: readonly Project[] }) {
  const { data } = props;
  return h("div", { className: "goals" }, props.shown.flatMap((project) => {
    const goals = data.goals.filter((goal) => goal.project === project.id);
    if (goals.length === 0) return [];
    const count = (state: GoalState): number => goals.filter((goal) => goal.state === state).length;
    const sorted: readonly Goal[] = GOAL_ORDER.flatMap((state) => goals.filter((goal) => goal.state === state));
    return [h("section", { key: project.id, ...themed("goal-group", project) }, [
      h("h3", null, note("span", `The goals of ${project.name}, shown in its colour, ${colorName(project.color)}.`, {},
        [project.name, h("small", null, `${count("done")} of ${goals.length} done`)])),
      h("ul", null, sorted.map((goal) => h("li", { key: goal.id, className: `goal goal--${goal.state}` },
        note("span", GOAL_TIPS[goal.state], { className: "goal-line" }, [
          h("span", { className: "goal-mark", "aria-hidden": "true" }),
          h("span", { className: "goal-text" }, goal.text),
          h("span", { className: "goal-state" }, GOAL_WORDS[goal.state]),
        ])))),
    ])];
  }));
}

function ReportEntry(props: { readonly report: Report; readonly data: NotesData; readonly open: boolean;
  readonly onToggle: () => void }) {
  const { report, data } = props;
  const project = projectOf(data, report.project);
  return h("li", themed(props.open ? "report report--open" : "report", project), [
    h(Tooltip, {
      text: `A report on ${nameOf(project)}. ${props.open ? "Press to close it." : "Press to read it."}`,
      control: true,
      className: "dec-wrap",
      children: h("button", { type: "button", className: "dec-head", "aria-expanded": props.open ? "true" : "false",
        onClick: props.onToggle }, [
        h("span", { className: "report-title" }, report.title),
        h("span", { className: "dec-meta" }, [h("b", null, nameOf(project)), ` · ${formatAge(report.at, data.now)}`]),
      ]),
    }),
    props.open ? note("div", "The report, as AFClaude wrote it.", { className: "article" },
      report.blocks.map((block, index) => "heading" in block ? h("h3", { key: index }, block.heading)
        : "text" in block ? h("p", { key: index }, block.text)
          : h("ul", { key: index }, block.list.map((item) => h("li", { key: item }, item))))) : null,
  ]);
}

export function Notes(props: { readonly data: NotesData }) {
  const { data } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  const [only, setOnly] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("progress");
  const [report, setReport] = useState<string | null>(null);
  const [drawn, setDrawn] = useState(PAGE);
  const inChosen = <T extends { readonly project: string }>(items: readonly T[]): readonly T[] =>
    only === null ? items : items.filter((item) => item.project === only);
  const progress = inChosen(data.progress);
  const reports = [...inChosen(data.reports)].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  const nothing = data.progress.length === 0 && data.goals.length === 0 && data.reports.length === 0;
  const days = byDay([...progress].sort((a, b) => Date.parse(b.at) - Date.parse(a.at)).slice(0, drawn),
    data.now, data.timeZone);
  const empty = (words: string) => note("p", "Nothing has been written down for this yet.", { className: "empty" },
    words);
  const shownProjects = only === null ? data.projects : data.projects.filter((project) => project.id === only);
  return h("div", { className: "notes" }, [
    h(Glance, { data, clock }),
    nothing ? note("p", say`AFClaude writes here what it did, what the goals are and its reports, after its first ${kw("run", "run")}.`,
      { className: "empty" }, "Nothing written yet.") : h("section", { className: "library" }, [
      h("div", { className: "chips", role: "group", "data-one": true, "aria-label": "Projects" }, data.projects.map((project) =>
        h(Tooltip, { key: project.id, control: true,
          text: `Shows only ${project.name}. Press again for all projects.`,
          children: h("button", { type: "button", className: "chip flow themed", style: projectVars(project.color),
            "aria-pressed": only === project.id ? "true" : "false",
            onClick: () => {
              setOnly(only === project.id ? null : project.id);
              setDrawn(PAGE);
            } }, project.name),
        }))),
      h("div", { className: "tabs", role: "group", "data-one": true, "aria-label": "What to read" }, TABS.map((item) => h(Tooltip, {
        key: item.id, text: item.tip, control: true,
        children: h("button", { type: "button", className: "tab flow", "aria-pressed": tab === item.id ? "true" : "false",
          onClick: () => setTab(item.id) }, item.label),
      }))),
      tab === "progress" ? h("div", null, [
        progress.length === 0 ? empty("No progress yet.") : null,
        ...days.map((group) => h("section", { key: group.day, className: "day" }, [
          h("h2", { className: "quiet-head" }, note("span", "The day it was done.", {}, group.day)),
          h("ul", null, group.items.map((entry) => {
            const project = projectOf(data, entry.project);
            return h("li", { key: entry.id, ...themed("line", project) },
              note("span", `Done for ${nameOf(project)} at ${clockTime(entry.at, clock)}.`, {},
                [h("b", null, nameOf(project)), h("span", null, entry.text)]));
          })),
        ])),
        progress.length > drawn ? h(Tooltip, { text: "Shows the days before these.", control: true,
          children: h("button", { type: "button", className: "button button--quiet",
            onClick: () => setDrawn(drawn + PAGE) }, "Show older") }) : null,
      ]) : tab === "goals" ? (inChosen(data.goals).length === 0 ? empty("No goals yet.")
        : h(Goals, { data, shown: shownProjects }))
        : reports.length === 0 ? empty("No reports yet.")
          : h("ul", { className: "reports" }, reports.map((item) => h(ReportEntry, { key: item.id, report: item, data,
            open: report === item.id, onToggle: () => setReport(report === item.id ? null : item.id) }))),
    ]),
    data.role === "viewer" || data.past.length === 0 ? null : h("details", { className: "past-notices" }, [
      h("summary", null, h(Tooltip, { text: say`Each ${kw("notice", "notice")} you have put away, newest first. None needs anything from you.`,
        children: `Past notices (${data.past.length})` })),
      h("ul", null, data.past.map((notice) => {
        const project = projectOf(data, notice.project);
        return h("li", { key: notice.id, ...themed("line", project) }, [
          note("div", `A notice from ${formatFull(notice.at, data.timeZone)}, put away since.`, {}, [
            h("b", null, `${nameOf(project)} · ${formatAge(notice.at, data.now)}`),
            h("strong", null, notice.title),
            h("p", null, notice.text),
          ]),
          notice.replies.length === 0 ? null : h(Bubbles, { messages: notice.replies, clock }),
        ]);
      })),
    ]),
  ]);
}
