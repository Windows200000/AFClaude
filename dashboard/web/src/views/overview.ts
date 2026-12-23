// The glance (design F1, D-230): the usage and context tiles (tiles.ts), the current project's
// phase strip and the lineup. Numbers only, no narrative.
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { formatEta } from "../format.ts";
import { Heading } from "./parts.ts";
import { UsageTiles } from "./tiles.ts";
import type { HomeData, Phase, PhaseState } from "./types.ts";

const PHASE_WORDS: Readonly<Record<PhaseState, string>> = {
  done: "Done",
  doing: "Being worked on",
  finishing: "Basically done, waiting on a last piece",
  blocked: "Stopped until something is settled",
  pending: "Not started",
};

function PhaseTile(props: { readonly phase: Phase; readonly number: number }) {
  const { phase } = props;
  const eta = phase.state === "done" ? "✓" : formatEta(phase.etaMs);
  let expected = "";
  if (phase.state !== "done") {
    expected = phase.etaMs === null
      ? " No estimate yet."
      : ` Done in ${formatEta(phase.etaMs).replace("~", "about ")}.`;
  }
  return h(Tooltip, {
    short: `${PHASE_WORDS[phase.state]}.${expected}`,
    className: "phase-wrap",
    children: h("span", { className: `phase phase--${phase.state}` }, [
      h("span", { className: "phase-number" }, String(props.number)),
      h("span", { className: "phase-name" }, phase.name),
      // the state is a colour on screen; a screen reader gets it as a word
      h("span", { className: "unseen" }, PHASE_WORDS[phase.state]),
      h("span", { className: "phase-eta" }, eta),
    ]),
  });
}

function Phases(props: { readonly data: HomeData }) {
  const { phases, lineup } = props.data;
  return h("section", { className: "plan" }, [
    phases === null
      ? null
      : h("div", { className: "card phases" }, [
        h(Heading, {
          text: phases.project,
          tip: "The steps of the project being worked on.",
          verbose: "Green is done, amber is being worked on, blue is nearly done, red is stopped, grey is still to "
            + "come. The time is an estimate of when that step is finished.",
        }),
        h("div", { className: "phase-grid" }, phases.steps.map((phase, index) =>
          h(PhaseTile, { key: phase.id, phase, number: index + 1 }))),
      ]),
    lineup.length === 0
      ? null
      : h("div", { className: "card lineup" }, [
        h(Heading, {
          text: "Up next",
          tip: "What AFClaude works on after this, in order.",
          verbose: "The order follows your project ranking and each step's priority. Times add up: each one counts "
            + "the steps before it.",
        }),
        h("ol", null, lineup.map((item, index) => h("li", { key: index }, [
          h("span", { className: "lineup-position" }, String(index + 1)),
          h("span", { className: "lineup-name" }, [
            h("span", null, item.stage),
            h("span", { className: "lineup-project" }, item.project),
          ]),
          h(Tooltip, {
            short: item.etaMs === null ? "No estimate yet." : "Estimated time until it is done.",
            className: "lineup-eta",
            children: formatEta(item.etaMs),
          }),
        ]))),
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
