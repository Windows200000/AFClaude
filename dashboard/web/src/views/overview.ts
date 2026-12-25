// The glance (design F1, D-230): the usage and context tiles (tiles.ts), the current project's
// phase strip and the lineup. Numbers only, no narrative.
import { kw, say } from "../glossary.ts";
import { h } from "preact";
import { useId, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { paintedClass, paintedLine } from "../components/marked.ts";
import { note } from "./explain.ts";
import { formatEta } from "../format.ts";
import { LastRun } from "./lastRun.ts";
import { Heading, ProjectTag, themed } from "./parts.ts";
import { UsageTiles } from "./tiles.ts";
import { projectOf, type HomeData, type Phase, type PhaseState } from "./types.ts";

const PHASE_WORDS: Readonly<Record<PhaseState, string>> = {
  done: "Done",
  doing: "Being worked on",
  finishing: "Basically done, waiting on a last piece",
  blocked: "Stopped until something is settled",
  pending: "Not started",
};

export function PhaseTile(props: { readonly phase: Phase; readonly number: number; readonly open: boolean;
  readonly panel: string; readonly onToggle: () => void }) {
  const { phase } = props;
  const eta = phase.state === "done" ? "✓" : formatEta(phase.etaMs);
  let expected = "";
  if (phase.state !== "done") {
    expected = phase.etaMs === null
      ? " No estimate yet."
      : ` Done in ${formatEta(phase.etaMs).replace("~", "about ")}.`;
  }
  const total = phase.subtasks.length;
  // finishing counts as done (D-395)
  const done = phase.subtasks.filter((subtask) => subtask.state === "done" || subtask.state === "finishing").length;
  // a count only while it says something the colour doesn't (D-453)
  const partly = done > 0 && done < total;
  const className = `phase phase--${phase.state}`;
  const inner = [
    h("span", { className: "phase-number" }, String(props.number)),
    h("span", { className: "phase-name" }, phase.name),
    // the state is a colour on screen; a screen reader gets it as a word
    h("span", { className: "unseen" }, PHASE_WORDS[phase.state]),
    h("span", { className: "phase-eta" }, [
      h("span", null, eta),
      partly ? h("span", { className: "phase-count" }, `${done}/${total}`) : null,
    ]),
  ];
  const text = say`${kw("phase", "Phase")} ${props.number}: ${phase.name}. ${PHASE_WORDS[phase.state]}.${
    expected}${partly ? ` ${done} of ${total} done.` : ""}${total > 0 ? " Press to see them." : ""}`;
  return h(Tooltip, {
    text,
    className: "phase-wrap",
    control: total > 0,
    children: total === 0
      ? h("span", { className }, inner)
      : h("button", {
        type: "button",
        className,
        "data-spot": phase.id,
        "aria-expanded": props.open ? "true" : "false",
        "aria-controls": props.open ? props.panel : undefined,
        onClick: () => props.onToggle(),
      }, inner),
  });
}

/** The opened phase's parts, right below the strip. */
export function Subtasks(props: { readonly id: string; readonly phase: Phase }) {
  const { phase } = props;
  return h("div", { id: props.id, className: "subtasks", role: "region", "aria-label": `Parts of ${phase.name}` }, [
    h("h3", null, h(Tooltip, {
      text: say`The ${kw("task", "tasks")} this step is made of, so you see what is left. The mark before each shows how far it is.`,
      children: phase.name,
    })),
    h("ul", null, phase.subtasks.map((subtask) => h("li", {
      key: subtask.id, className: `subtask subtask--${subtask.state}`,
    }, h(Tooltip, {
      text: say`${subtask.title}: ${PHASE_WORDS[subtask.state].toLowerCase()}. One ${kw("task", "task")} of ${phase.name}.`,
      children: [
        h("span", { className: "dot", role: "img", "aria-label": PHASE_WORDS[subtask.state] }),
        h("span", null, subtask.title),
      ],
    })))),
  ]);
}

function Phases(props: { readonly data: HomeData }) {
  const { phases, lineup } = props.data;
  const [open, setOpen] = useState<string | null>(null);
  const panel = useId();
  const shown = phases?.steps.find((phase) => phase.id === open && phase.subtasks.length > 0);
  const current = projectOf(props.data, phases?.project ?? null);
  return h("section", { className: "plan" }, [
    phases === null
      ? null
      : h("div", themed(`phases${paintedClass(current)}`, current), [
        paintedLine(current),
        h(Heading, {
          text: current?.name ?? phases.project,
          tip: say`Where the project stands, ${kw("phase", "phase")} by ${kw("phase", "phase")}. The colour tells how far, the time when it is done. Press one.`,
        }),
        h("div", { className: "phase-grid" }, phases.steps.map((phase, index) =>
          h(PhaseTile, {
            key: phase.id, phase, number: index + 1, open: shown?.id === phase.id, panel,
            onToggle: () => setOpen((current) => current === phase.id ? null : phase.id),
          }))),
        shown === undefined ? null : h(Subtasks, { key: shown.id, id: panel, phase: shown }),
      ]),
    lineup.length === 0
      ? null
      : h("div", { className: "lineup" }, [
        h(Heading, {
          text: "Up next",
          tip: say`So you know what comes after this. In your priority order; each time counts the ${kw("phase", "phases")} before it.`,
        }),
        h("ol", null, lineup.map((item, index) => {
          const project = projectOf(props.data, item.project);
          return note("li", `Number ${index + 1} of what comes next. The list is worked through from the top.`,
            { key: index, ...themed(`lineup-item${paintedClass(project)}`, project) }, [
              paintedLine(project),
            h("span", { className: "lineup-position" }, String(index + 1)),
            h("span", { className: "lineup-name" }, [
              item.stage,
              h(ProjectTag, { project }),
            ]),
            h(Tooltip, {
              text: item.etaMs === null ? "No estimate yet: too little is known to say how long it takes."
                : say`So you can plan: about when it is done, with the ${kw("phase", "phases")} before it, from how long earlier ones took.`,
              className: "lineup-eta",
              children: formatEta(item.etaMs),
            }),
          ]);
        })),
      ]),
  ]);
}

export function Overview(props: { readonly data: HomeData }) {
  const { data } = props;
  const clock = { now: data.now, timeZone: data.timeZone };
  return h("aside", { className: "overview" }, [
    h(UsageTiles, { data, clock }),
    h(LastRun, { data }),
    h(Phases, { data }),
  ]);
}
