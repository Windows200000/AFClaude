// The owner preview's root component (docs/phase6a_plan.md §3.9, D-211): the real `Shell` and
// Home over made-up data, under one line that says so and switches between the page's states.
// Split from preview/main.ts (mirroring shell.ts/main.ts) so it can be rendered with
// preact-render-to-string in a test, never touching the real DOM.
import { Fragment, h } from "preact";
import { useState } from "preact/hooks";
import { formatAge } from "../format.ts";
import type { NavigationEnv } from "../router.ts";
import { Shell, type ShellState } from "../shell.ts";
import { Home } from "../views/home.ts";
import { inboxCount, type HomeActions, type HomeData } from "../views/types.ts";
import { applyAction, type PreviewAction } from "./previewActions.ts";
import { isScenario, sample, SCENARIOS, type Scenario } from "./samples.ts";

export function PreviewBanner(props: { readonly scenario: Scenario; readonly onChange: (next: Scenario) => void }) {
  return h("div", { className: "preview-banner", role: "note" }, [
    h("span", null, "Preview with made-up data"),
    h("label", null, [
      "Show: ",
      h("select", {
        value: props.scenario,
        onChange: (event: Event) => {
          if (event.target instanceof HTMLSelectElement && isScenario(event.target.value)) {
            props.onChange(event.target.value);
          }
        },
      }, SCENARIOS.map((item) =>
        h("option", { key: item.id, value: item.id, selected: item.id === props.scenario }, item.label))),
    ]),
  ]);
}

export function shellState(data: HomeData): ShellState {
  const backup = data.problems.find((problem) => problem.kind === "backup");
  const ready = data.load === "ok";
  return {
    ready,
    role: data.role,
    paused: data.paused !== null,
    runner: data.runner,
    inboxCount: ready ? inboxCount(data) : 0,
    canPause: ready && data.role === "owner",
    backupFailing: backup === undefined ? null : formatAge(backup.since, data.now),
  };
}

function actionsFor(change: (action: PreviewAction) => void, reload: () => void): HomeActions {
  return {
    answer: (id, text) => change({ kind: "answer", id, text }),
    decide: (id, accept) => change({ kind: "decide", id, accept }),
    dismissNotice: (id) => change({ kind: "dismissNotice", id }),
    replyNotice: (id, text) => change({ kind: "replyNotice", id, text }),
    ask: (project, text) => change({ kind: "ask", project, text }),
    instruct: (project, text) => change({ kind: "instruct", project, text }),
    followUp: (project, thread, text) => change({ kind: "followUp", project, thread, text }),
    dismissThread: (project, thread) => change({ kind: "dismissThread", project, thread }),
    retry: (project, thread) => change({ kind: "retry", project, thread }),
    reload,
  };
}

export interface PreviewAppProps {
  readonly env: NavigationEnv;
  readonly scenario?: Scenario;
}

export function PreviewApp(props: PreviewAppProps) {
  const [scenario, setScenario] = useState<Scenario>(props.scenario ?? "typical");
  const [data, setData] = useState<HomeData>(() => sample(props.scenario ?? "typical"));
  const show = (next: Scenario): void => {
    setScenario(next);
    setData(sample(next));
  };
  const change = (action: PreviewAction): void => setData((current) => applyAction(current, action));
  const actions = actionsFor(change, () => show("typical"));
  return h(Fragment, null, [
    h(PreviewBanner, { scenario, onChange: show }),
    h(Shell, {
      env: props.env,
      state: shellState(data),
      onTogglePause: () => change({ kind: "togglePause" }),
      // keyed by the state shown, so half-typed text and opened lists don't carry over
      home: h(Home, { key: scenario, data, actions }),
    }),
  ]);
}
