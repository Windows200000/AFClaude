// One project's page (16_pages.md "Project page"): the project as a large block with its switch and Run in it,
// its message box and conversations as on Home (D-461), its plan as Home's step tiles (D-453), then a row of
// tiles that open in place (lately, goals, reports, proposals) or lead on (decisions), and last its settings.
// A repeating project shows its steps, when it runs next and how the last run went instead of a plan.
import { join, kw, say } from "../glossary.ts";
import { Fragment, h, type ComponentChildren } from "preact";
import { useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatFull } from "../format.ts";
import { motionLevel, MS } from "../motion.ts";
import { colorName } from "../projectColor.ts";
import { DOC_LINK } from "./document.ts";
import { note } from "./explain.ts";
import { isQueued, Queued, SendState, settled, ThreadCard } from "./messages.ts";
import { PhaseTile, Subtasks } from "./overview.ts";
import { Age, Field, themed, WhenText, type Clock } from "./parts.ts";
import { StepsEditor, WhenItRuns } from "./flowEditor.ts";
import { Warning } from "../components/dialog.ts";
import { hasChoice, intoServer, PLACE_MEANS, PlaceChoice, placeOf } from "./places.ts";
import { Editable } from "./projectEdit.ts";
import { standing, workingLine } from "./projectParts.ts";
import { mayManage, scheduleWords, type Background, type ProjectInfo, type ProjectsActions, type ProjectsData,
  type Report } from "./projectTypes.ts";
import type { LinkProps, ProjectsProps } from "./projects.ts";
import { Block, BlockButton, Blocks, openOut } from "./shapes.ts";
import { ProjectTiles } from "./tiles.ts";
import { newestFirst, threadTimes } from "./types.ts";

interface PageProps {
  readonly project: ProjectInfo;
  readonly data: ProjectsData;
  readonly actions: ProjectsActions;
}

/** Lately shows this many at once. */
const SOME = 5;

/** Nothing to be done and nothing planned: a calm state (D-484), said at the message box. */
const isEmpty = (project: ProjectInfo): boolean => project.background === null && project.phases.length === 0
  && project.activity === "idle";

const clockOf = (data: ProjectsData): Clock => ({ now: data.now, timeZone: data.timeZone });

/** The one line under the name. */
function headLine(project: ProjectInfo): string | undefined {
  if (project.paused) return undefined;
  if (project.activity === "working") return project.background === null ? workingLine(project) : "Running…";
  if (project.activity === "you") return "Waiting for you";
  if (project.activity === "idle") return project.background === null ? "Nothing to do" : undefined;
  return "Waiting its turn";
}

function Head(props: PageProps) {
  const { project, data, actions } = props;
  const manage = mayManage(data, project);
  const running = project.activity === "working" && !project.paused;
  return h(Blocks, { kind: "column", className: "pp-head" }, h(Block, {
    project,
    name: project.name,
    tip: join([`${project.name}, known by its colour, ${colorName(project.color)}.`, standing(project)]),
    size: "large",
    look: project.paused ? "drained" : "full",
    marked: project.highlighted === true,
    // the one who can't switch it reads how it stands; what is asked stands below, to be answered
    status: manage || !project.paused ? undefined : "Paused",
    foot: headLine(project),
    beside: manage ? h(BlockButton, {
      label: project.paused ? "Paused" : "On",
      tip: project.paused ? "Paused: nothing new starts in this project. Press to let it go on."
        : "On: AFClaude works on it when its turn comes. Press to pause only this project.",
      on: !project.paused,
      side: "left",
      onPress: () => actions.setPaused(project.id, !project.paused),
    }) : undefined,
    buttons: manage && !isEmpty(project) ? h(BlockButton, {
      label: running ? "Running" : "Run",
      spot: "run",
      lasting: running,
      tip: project.paused ? "It is paused: switch it on first."
        : running ? "It is being worked on already."
          : "Starts it straight away, ahead of its turn and outside the set hours. It uses your Claude usage.",
      disabled: project.paused || running,
      onPress: () => actions.runNow(project.id),
    }) : undefined,
  }));
}

/** A repeating project whose last run stopped: said on top, as a notice to read (D-445). */
function Trouble(props: PageProps) {
  const last = props.project.background?.last ?? null;
  if (last === null || last.ok) return null;
  return note("div", "Why the last run stopped. Run starts it again from its first step.",
    { className: "pp-trouble", role: "status" }, [
      h("strong", null, "The last run failed"),
      h("span", null, last.text),
      h(Age, { at: last.at, clock: clockOf(props.data) }),
    ]);
}

function Conversation(props: PageProps) {
  const { project, data, actions } = props;
  const clock = clockOf(data);
  const mine = project.canWrite
    ? newestFirst(project.threads.filter((thread) => !thread.needsYou), threadTimes) : [];
  // one that asks the reader something stands first: this page is where it is answered
  const asking = project.canWrite
    ? newestFirst(project.threads.filter((thread) => thread.needsYou), threadTimes) : [];
  const threads = [...asking, ...mine.filter((thread) => !isQueued(thread) && settled(thread).length > 0)];
  const queued = mine.filter(isQueued);
  if (!project.canWrite) {
    const said = note("p", "Writing here is for those who run the project.", { className: "empty" },
      "You can look, not write.");
    if (data.viewersRead !== true || project.threads.length === 0) return said;
    return h("section", { className: "pp-talk" }, [said, h("div", { className: "threads" },
      newestFirst(project.threads, threadTimes).map((thread) =>
        h(ThreadCard, { key: thread.id, project, thread, clock, actions })))]);
  }
  return h("section", { className: "pp-talk" }, [
    h("div", { className: "composer" }, [
      h(Queued, { threads: queued, clock,
        onFollowUp: (id, text, files) => actions.followUp(project.id, id, text, files) }),
      h(Field, {
        placeholder: isEmpty(project) ? "Say what it should do first" : "Message…",
        label: `Message to ${project.name}`,
        button: "Send",
        keep: `send:${project.id}`,
        tip: say`Just write. It is answered now, or read with the ${kw("run", "next run")}, so no usage is spent for nothing.`,
        onSend: (text, files) => actions.send(project.id, text, files),
      }),
      h(SendState, { threads: project.threads }),
    ]),
    threads.length === 0 ? null : h("div", { className: "threads" }, threads.map((thread) =>
      h(ThreadCard, { key: thread.id, project, thread, clock, actions }))),
  ]);
}

function Plan(props: PageProps) {
  const { project } = props;
  const [open, setOpen] = useState<string | null>(null);
  const panel = useId();
  if (project.phases.length === 0) return null;
  const shown = project.phases.find((phase) => phase.id === open && phase.subtasks.length > 0);
  return h("section", { className: "pp-plan" }, [
    h("div", { className: "phase-grid" }, project.phases.map((phase, index) => h(PhaseTile, {
      key: phase.id, phase, number: index + 1, open: shown?.id === phase.id, panel,
      onToggle: () => setOpen((current) => current === phase.id ? null : phase.id),
    }))),
    shown === undefined ? null : h(Subtasks, { key: shown.id, id: panel, phase: shown }),
  ]);
}

/** A repeating project's steps as tiles, when it is due again and how the last run went. */
function Flow(props: PageProps & { readonly background: Background }) {
  const { project, data, background } = props;
  const { steps, schedule, nextAt, last, latestAfterDays } = background;
  const clock = clockOf(data);
  const next = schedule === null || nextAt === null || project.paused ? null : nextAt;
  const nights = schedule === null ? null : scheduleWords(schedule);
  const waits = latestAfterDays === null ? ""
    : ` More important work may go first, but for ${latestAfterDays} days at most.`;
  return h("section", { className: "pp-flow" }, [
    h("ol", { className: "pp-steps" }, steps.map((step, index) => h("li", { key: index },
      h(Tooltip, { text: `Step ${index + 1} of ${steps.length}, done in this order each time.`,
        children: [h("b", null, String(index + 1)), h("span", null, step)] })))),
    note("p", schedule === null ? "It never starts by itself: only when somebody presses Run."
      : `${nights}${next === null ? "" : `, next ${formatFull(next, data.timeZone)}`}.${waits}`,
    { className: "pp-next" }, [
      h("strong", null, next !== null ? h(WhenText, { at: next, clock })
        : schedule === null ? "On press" : "Paused"),
      h("span", null, nights ?? "Runs when you press Run"),
    ]),
    last !== null && !last.ok ? null : note("p", say`How the last ${kw("run", "run")} went.`, { className: "pp-last" }, last === null
      ? "It has not run yet."
      : [h("b", { "aria-label": "Went well" }, "✓"), h("span", null, last.text), h(Age, { at: last.at, clock })]),
  ]);
}

type Drawer = "lately" | "goals" | "reports" | "suggestions";

/** The panel flows out of the tile that opened it. Only vivid. */
function unfold(panel: HTMLElement, tile: Element): void {
  if (typeof panel.animate !== "function" || motionLevel() !== "vivid") return;
  const to = panel.getBoundingClientRect();
  const from = tile.getBoundingClientRect();
  const left = Math.max(0, Math.round(from.left - to.left));
  const right = Math.max(0, Math.round(to.right - from.right));
  panel.animate([
    { clipPath: `inset(0px ${right}px 100% ${left}px round 12px)` },
    { clipPath: "inset(0px 0px 0% 0px round 10px)" },
  ], { duration: MS.pop, easing: "cubic-bezier(0.2, 0.8, 0.25, 1)" });
}

function Lately(props: PageProps) {
  const { project, data } = props;
  const [shown, setShown] = useState(SOME);
  if (project.lately.length === 0) return note("p", "What gets done is noted here.", {}, "Nothing done yet.");
  return h("div", null, [
    h("ul", { className: "pp-lately" }, project.lately.slice(0, shown).map((done) => h("li", { key: done.id }, [
      h("span", null, done.text), h(Age, { at: done.at, clock: clockOf(data) }),
    ]))),
    project.lately.length <= shown ? null : h(Tooltip, { text: "Shows what was done before these.", control: true,
      children: h("button", { type: "button", className: "button button--quiet",
        onClick: () => setShown(shown + SOME) }, "More") }),
  ]);
}

const GOAL_TIPS = { done: "Reached.", doing: "Being worked on.", open: "Not started yet." } as const;

function Goals(props: PageProps) {
  return h("ul", { className: "pp-goals" }, props.project.goals.map((goal) => h("li", { key: goal.id },
    note("div", GOAL_TIPS[goal.state], { className: `pp-goal pp-goal--${goal.state}` }, [
      h("span", null, goal.text),
      h("span", { className: "unseen" }, GOAL_TIPS[goal.state]),
    ]))));
}

function ReportBody(props: { readonly report: Report }) {
  if (props.report.body !== undefined) return h(Fragment, null, props.report.body());
  return h("div", { className: "pp-article" }, props.report.blocks.map((block, index) =>
    "heading" in block ? h("h3", { key: index }, block.heading)
      : "text" in block ? h("p", { key: index }, block.text)
        : h("ul", { key: index }, block.list.map((item) => h("li", { key: item }, item)))));
}

function Reports(props: PageProps) {
  const { project, data } = props;
  const [open, setOpen] = useState<string | null>(null);
  // a link in one document to another opens that one here and brings its name into view
  const follow = (event: Event): void => {
    const link = (event.target as Element).closest?.(`a[href^="${DOC_LINK}"]`);
    if (!link) return;
    event.preventDefault();
    const id = link.getAttribute("href")!.slice(DOC_LINK.length);
    setOpen(id);
    (event.currentTarget as Element).querySelector(`[data-spot="${CSS.escape(id)}"]`)?.scrollIntoView?.();
  };
  return h("ul", { className: "pp-reports", onClick: follow }, project.reports.map((report) => h("li", { key: report.id }, [
    h(Tooltip, {
      text: `Written ${formatFull(report.at, data.timeZone)}. ${open === report.id ? "Press to close it."
        : "Press to read it here."}`,
      control: true,
      className: "pp-report-wrap",
      children: h("button", { type: "button", className: "pp-report", "data-spot": report.id, "aria-expanded": open === report.id
        ? "true" : "false", onClick: () => setOpen(open === report.id ? null : report.id) }, report.title),
    }),
    open === report.id ? h(ReportBody, { report }) : null,
  ])));
}

function Suggestions(props: PageProps) {
  const { project, data, actions } = props;
  const [failed, setFailed] = useState<{ readonly id: string; readonly line: string } | null>(null);
  const answer = (id: string, label: string, take: boolean, tip: string) => h(Tooltip, {
    text: tip,
    control: true,
    children: h("button", { type: "button", className: take ? "button" : "button button--quiet",
      onClick: () => {
        setFailed(null);
        const result = actions.decideSuggestion(project.id, id, take);
        if (result !== undefined) void result.then((line) => setFailed(line === null || line === "" ? null : { id, line }));
      } }, label),
  });
  return h("ul", { className: "pp-suggestions" }, project.suggestions.map((item) => h("li", { key: item.id, "data-part": "" }, [
    h("span", null, item.text),
    // editors answer too (D-190)
    project.canWrite ? h("span", { className: "pp-answers" }, [
      answer(item.id, "Take it", true, "It joins the project's work."),
      answer(item.id, "Drop it", false, "Nothing is done with it."),
    ]) : null,
    failed?.id === item.id ? h("p", { className: "unbuilt", role: "status" }, failed.line) : null,
  ])));
}

const DRAWERS = { lately: Lately, goals: Goals, reports: Reports, suggestions: Suggestions } as const;

function Tiles(props: PageProps & { readonly decisions: LinkProps }) {
  const { project, decisions } = props;
  const [open, setOpen] = useState<Drawer | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const tiles = useRef<HTMLDivElement | null>(null);
  const id = useId();
  useLayoutEffect(() => {
    const tile = tiles.current?.querySelector('[aria-expanded="true"]');
    if (panel.current !== null && tile !== null && tile !== undefined) unfold(panel.current, tile);
  }, [open]);
  const goalsDone = project.goals.filter((goal) => goal.state === "done").length;
  const content = (label: string, value: string) => [h("b", null, value), h("span", null, label)];
  const drawer = (name: Drawer, label: string, value: string, tip: string) => h(Tooltip, {
    key: name, text: tip, control: true, className: "pp-tile-wrap",
    children: h("button", { type: "button", className: "pp-tile flow", "data-spot": name, "aria-pressed": open === name
      ? "true" : "false", "aria-expanded": open === name ? "true" : "false",
    ...(open === name ? { "aria-controls": id } : {}), onClick: () => setOpen(open === name ? null : name) },
    content(label, value)),
  });
  // one that has nothing left in it closes
  const shown = open === "suggestions" && project.suggestions.length === 0 ? null : open;
  return h("section", { className: "pp-more" }, [
    h("div", { className: "pp-tiles", ref: tiles, "data-one": true }, [
      project.lately.length === 0 ? null : drawer("lately", "Lately", String(project.lately.length),
        "So you see what happened: what was done, the newest first."),
      project.goals.length === 0 ? null : drawer("goals", "Goals", `${goalsDone}/${project.goals.length}`,
        "What the project is meant to reach, and how much of it is."),
      project.reports.length === 0 ? null : drawer("reports", "Reports", String(project.reports.length),
        "To read more: longer write-ups and the project's other documents."),
      project.suggestions.length === 0 ? null : drawer("suggestions", "Suggested by Claude",
        String(project.suggestions.length), "What Claude's helper chats suggest. Nothing happens until you answer."),
      h(Tooltip, {
        key: "decisions", text: say`To see and change what holds here: this project's ${kw("decision", "decisions")}, in the words used.`, control: true,
        className: "pp-tile-wrap",
        children: h("a", { className: "pp-tile", href: decisions.href, onClick: (event: MouseEvent) => {
          const tile = event.currentTarget as Element;
          decisions.onClick(event);
          if (event.defaultPrevented) openOut(tile);
        } }, content("Decisions", String(project.decisions))),
      }),
    ]),
    shown === null ? null : h("div", { key: shown, id, ref: panel, className: "pp-panel" },
      h(DRAWERS[shown], props)),
  ]);
}

/** Where the project's chats run; a move to the server that hands somebody a way into it is asked first. */
function Where(props: PageProps) {
  const { project, data, actions } = props;
  const [asking, setAsking] = useState(false);
  const newcomers = project.newcomers ?? [];
  const place = placeOf(data.places, project.place);
  return h("div", { className: "pp-where" }, [
    note("h3", "So you decide how far its chats can reach: the server itself, or a space only this project has.", {}, "Where its chats run"),
    h(PlaceChoice, { value: place, onChoose: (next) => {
      if (next === "server" && newcomers.length > 0) return setAsking(true);
      setAsking(false);
      actions.setPlace(project.id, next);
    } }),
    !asking || place === "server" ? null : h(Warning, { title: `Run ${project.name}'s chats on this server?`,
      onClose: () => setAsking(false), keep: { label: "Keep its own space", tip: "Closes this and changes nothing." },
      go: [{ label: "Move it to the server anyway", tip: PLACE_MEANS.server,
        onPress: () => actions.setPlace(project.id, "server") }],
      children: [
        h("p", { className: "danger-lead" }, intoServer(newcomers,
          `On the server, what they write to ${project.name}'s chats can reach everything on it.`)),
        h("p", null, PLACE_MEANS.server),
        h("p", null, "Moving the chats back later does not undo what was already run there."),
      ] }),
  ]);
}

/** The last line: what rarely changes, opened in place. */
function Settings(props: PageProps & { readonly page: ProjectsProps["page"] }) {
  const { project, data, actions, page } = props;
  const [open, setOpen] = useState(false);
  const id = useId();
  const manage = mayManage(data, project);
  const fixed = !manage || project.builtIn;
  const flow = manage && project.background !== null ? project.background : null;
  // only owners say where chats run: a move to the server hands out a way into it; AFClaude's own stays there
  const places = data.role === "owner" && manage && !project.builtIn && hasChoice(data.places);
  const line = !manage ? "Purpose and colour" : `${
    flow === null ? "Name, purpose, colour, people" : "When it runs, steps, name, colour, people"}${
    places ? ", where chats run" : ""}`;
  const link = (to: "colors" | "people", label: string, tip: string): ComponentChildren => h(Tooltip, {
    text: tip, control: true, children: h("a", { className: "button button--quiet", ...page(to) }, label),
  });
  return h("section", { className: "pp-settings" }, [
    h(Tooltip, {
      text: manage ? "To change what this project is called and for, its colour and who is in it."
        : "What this project is for, and its colour.",
      control: true,
      className: "pp-line-wrap",
      children: h("button", { type: "button", className: "pp-line", "data-spot": "line", "aria-expanded": open ? "true" : "false",
        "aria-controls": open ? id : undefined, onClick: () => setOpen(!open) }, line),
    }),
    !open ? null : h("div", { key: "panel", id, className: "pp-panel" }, [
      fixed ? null : h(Editable, {
        key: "name", as: "p", className: "pj-title", value: project.name, what: "name",
        tip: "The project's name, shown everywhere and told to Claude. Press Rename to change it.",
        button: "Rename", required: true, version: project.version,
        onSave: (name, version) => actions.rename(project.id, name, version),
      }),
      project.builtIn ? h("p", { key: "built" }, "AFClaude's own project: its name and purpose stay.") : null,
      fixed ? note("p", "What the project is for.", { className: "pj-description" }, project.about)
        : h(Editable, {
          key: "about", as: "p", className: "pj-description", value: project.about, what: "description",
          multiline: true, tip: "The goal AFClaude works towards. A change is told to Claude once.",
          button: "Edit", placeholder: "What is it for?", version: project.version,
          onSave: (about, version) => actions.describe(project.id, about, version),
        }),
      places ? h(Where, { key: "where", project, data, actions }) : null,
      flow === null ? null : h(WhenItRuns, { key: "when", value: flow.schedule,
        onChange: (schedule) => actions.setSchedule(project.id, schedule) }),
      flow === null ? null : h(StepsEditor, { key: "steps", steps: flow.steps, keep: 1,
        onChange: (steps) => actions.setSteps(project.id, steps) }),
      h("div", { key: "links", className: "pp-links" }, [
        h("span", { className: "pp-swatch", role: "img", "aria-label": `Colour: ${colorName(project.color)}` }),
        manage ? link("colors", "Change colour", "Opens the colour picker.") : null,
        manage ? link("people", "People", "Who sees this project and who runs it.") : null,
      ]),
    ]),
  ]);
}

export function ProjectPage(props: PageProps & { readonly back: LinkProps; readonly page: ProjectsProps["page"] }) {
  const { project, back, page } = props;
  return h("article", themed("pp", project), [
    h(Tooltip, { text: "Back to all projects.", control: true, className: "page-back",
      children: h("a", { ...back }, "‹ Projects") }),
    h("h1", { className: "unseen" }, project.name),
    h(Trouble, props),
    h(Head, props),
    h(Conversation, props),
    project.background === null ? h(Plan, props) : h(Flow, { ...props, background: project.background }),
    project.chat === undefined || project.chat === null ? null : h(ProjectTiles, { chat: project.chat }),
    h(Tiles, { ...props, decisions: page("decisions", project.id) }),
    h(Settings, props),
  ]);
}
