// The glance (design F1, D-201, D-230, D-297): the two usage lines, "Holding until", the current
// project's phase strip and the lineup. Numbers only, no narrative.
import { h } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatEta, formatFull } from "../format.ts";
import { Heading, WhenText, type Clock } from "./parts.ts";
import type { HomeData, Meter, Phase, PhaseState } from "./types.ts";

/** A usage bar as an SVG rectangle: the CSP allows no style attribute to set a width. */
function UsageLine(props: { readonly label: string; readonly meter: Meter | null; readonly clock: Clock;
  readonly short: string; readonly verbose: string }) {
  const { meter, clock } = props;
  const percent = meter === null ? 0 : Math.max(0, Math.min(100, meter.percent));
  return h(Tooltip, {
    short: props.short,
    verbose: props.verbose,
    className: "usage-line",
    children: [
      h("span", { className: "usage-label" }, props.label),
      h("span", { className: "usage-percent" }, meter === null ? "?" : `${Math.round(meter.percent)}%`),
      h("svg", {
        className: percent >= 90 ? "bar bar--high" : "bar",
        viewBox: "0 0 100 6",
        preserveAspectRatio: "none",
        "aria-hidden": "true",
      }, h("rect", { x: "0", y: "0", width: String(percent), height: "6" })),
      h("span", { className: "usage-reset" },
        meter === null ? "no reading" : ["resets ", h(WhenText, { at: meter.resetsAt, clock })]),
    ],
  });
}

function Usage(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { usage } = props.data;
  const read = usage.readAt === null ? "" : ` Last read ${formatAge(usage.readAt, props.clock.now)} ago.`;
  return h("section", { className: "card usage", "aria-label": "Usage" }, [
    h(UsageLine, {
      label: "Session",
      meter: usage.session,
      clock: props.clock,
      short: `Used in this 5-hour session.${read}`,
      verbose: `Claude limits usage per 5-hour session. At 100% everything waits for the reset.${read}`,
    }),
    h(UsageLine, {
      label: "Week",
      meter: usage.week,
      clock: props.clock,
      short: `Used this week.${read}`,
      verbose: `Claude also limits usage per week, shared by you and AFClaude.${read}`,
    }),
  ]);
}

function Holding(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { holding } = props.data;
  let value;
  let short;
  if (holding.kind === "now") {
    value = h("span", { className: "holding-now" }, "Working now");
    short = "AFClaude is working right now.";
  } else if (holding.kind === "paused") {
    value = h("span", { className: "holding-paused" }, "Paused");
    short = "Nothing starts until you resume.";
  } else {
    value = h(WhenText, { at: holding.at, clock: props.clock });
    short = `Next start: ${formatFull(holding.at, props.clock.timeZone)}.`;
  }
  return h("section", { className: "card holding" }, h(Tooltip, {
    short,
    verbose: `${short} It starts by itself inside its hours if there is usage to spare; the time can move later.`,
    className: "holding-line",
    children: [
      h("span", { className: "holding-caption" }, holding.kind === "until" ? "Holding until" : "Now"),
      h("span", { className: "holding-value" }, value),
    ],
  }));
}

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
    expected = phase.etaMs === null ? " No estimate yet." : ` Done in about ${formatEta(phase.etaMs).slice(1)}.`;
  }
  return h(Tooltip, {
    short: `${PHASE_WORDS[phase.state]}.${expected}`,
    className: "phase-wrap",
    children: h("span", { className: `phase phase--${phase.state}` }, [
      h("span", { className: "phase-number" }, String(props.number)),
      h("span", { className: "phase-name" }, phase.name),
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
    h(Usage, { data, clock }),
    h(Holding, { data, clock }),
    h(Phases, { data }),
  ]);
}
