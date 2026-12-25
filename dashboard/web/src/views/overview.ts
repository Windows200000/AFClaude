// The glance (design F1, D-230): the usage and context tiles (tiles.ts), the current project's
// phase strip and the lineup. Numbers only, no narrative.
import { h } from "preact";
import { useId, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "./explain.ts";
import { formatEta } from "../format.ts";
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

function PhaseTile(props: { readonly phase: Phase; readonly number: number; readonly open: boolean;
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
  const done = phase.subtasks.filter((subtask) => subtask.state === "done").length;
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
  const short = `${PHASE_WORDS[phase.state]}.${expected}${partly ? ` ${done} of ${total} parts done.` : ""}`;
  return h(Tooltip, {
    short,
    verbose: `Step ${props.number}, ${phase.name}. ${short}${total > 0 ? " Press to see its parts." : ""}`,
    className: "phase-wrap",
    control: total > 0,
    children: total === 0
      ? h("span", { className }, inner)
      : h("button", {
        type: "button",
        className,
        "aria-expanded": props.open ? "true" : "false",
        "aria-controls": props.open ? props.panel : undefined,
        onClick: () => props.onToggle(),
      }, inner),
  });
}

/** The opened phase's parts, right below the strip. */
function Subtasks(props: { readonly id: string; readonly phase: Phase }) {
  const { phase } = props;
  return h("div", { id: props.id, className: "subtasks", role: "region", "aria-label": `Parts of ${phase.name}` }, [
    h("h3", null, h(Tooltip, {
      short: `The parts of ${phase.name}.`,
      verbose: "The smaller pieces this step is made of. The dot before each tells how far it is.",
      children: phase.name,
    })),
    h("ul", null, phase.subtasks.map((subtask) => h("li", {
      key: subtask.id, className: `subtask subtask--${subtask.state}`,
    }, h(Tooltip, {
      short: `${PHASE_WORDS[subtask.state]}.`,
      verbose: `${subtask.title}: ${PHASE_WORDS[subtask.state].toLowerCase()}. It is one part of the step `
        + `${phase.name}.`,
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
      : h("div", themed("phases", current), [
        h(Heading, {
          text: current?.name ?? phases.project,
          tip: "The steps of the project being worked on. Press one to see its parts.",
          verbose: "Green is done, amber is being worked on, blue is nearly done, red is stopped, grey is still to "
            + "come. The time is an estimate of when that step is finished. Press a step to see its parts.",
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
          tip: "What AFClaude works on after this, in order.",
          verbose: "The order follows your project ranking and each step's priority. Times add up: each one counts "
            + "the steps before it.",
        }),
        h("ol", null, lineup.map((item, index) => {
          const project = projectOf(props.data, item.project);
          return note("li", tip(`Number ${index + 1} of what comes next.`, "The list is worked through from the top."),
            { key: index, ...themed("lineup-item", project) }, [
            h("span", { className: "lineup-position" }, String(index + 1)),
            h("span", { className: "lineup-name" }, [
              h(Tooltip, {
                short: `Number ${index + 1} in line.`,
                verbose: `Number ${index + 1} in line: the step ${item.stage}. It starts when the ones above are done.`,
                children: item.stage,
              }),
              h(ProjectTag, { project }),
            ]),
            h(Tooltip, {
              short: item.etaMs === null ? "No estimate yet." : "Estimated time until it is done.",
              verbose: item.etaMs === null ? "There is not enough known yet to say how long it takes."
                : "Counted from now, with the steps before it. An estimate from how long earlier steps took.",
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
    h(Phases, { data }),
  ]);
}
