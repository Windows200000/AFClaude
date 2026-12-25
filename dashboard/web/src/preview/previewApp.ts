// The owner preview's root component (docs/phase6a_plan.md §3.9, D-211): the real `Shell` and
// screens over made-up data, under one line that says so, links to them and switches their states.
// Split from preview/main.ts (mirroring shell.ts/main.ts) so it can be rendered with
// preact-render-to-string in a test, never touching the real DOM.
import { Fragment, h, type ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { suggest } from "../colorMath.ts";
import { useMode } from "../colorPicker.ts";
import { DEFAULT_PALETTE, projectsSeen, rolesSeen, statusColors, useRoleColors, withChecks,
  type Colors } from "../palette.ts";
import { formatAge } from "../format.ts";
import { chooseMotion, motionLevel, showSmear, showSplat, type MotionSetting } from "../motion.ts";
import { href, resolve, type NavigationEnv, type ViewName } from "../router.ts";
import { Shell, type ShellState } from "../shell.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note } from "../views/explain.ts";
import { TimeZonePopup } from "../views/auth.ts";
import { replay } from "../welcome/pool.ts";
import { Home } from "../views/home.ts";
import { MotionSettingChoice } from "../views/motionSetting.ts";
import { NewProjectColor } from "../views/newProjectColor.ts";
import { ProjectSettings } from "../views/projectSettings.ts";
import { NEW_PATH, Projects, type LinkProps } from "../views/projects.ts";
import { mayCreate } from "../views/projectTypes.ts";
import { PRIORITY_STATES, PriorityDemo, type PriorityState } from "./priorityDemo.ts";
import { useProjectsPreview } from "./projectPreview.ts";
import { EMPTY_ID, isProjectsState, PROJECT_STATES, projectSample } from "./projectSamples.ts";
import { inboxCount, type HomeActions, type HomeData, type Role } from "../views/types.ts";
import { startGuide, startSetupGuide } from "../components/guide.ts";
import { toggleTouchLog } from "./touchLog.ts";
import { FileTest } from "./fileTest.ts";
import { NOT_DONE } from "./notDone.ts";
import { applyAction, names, isSorting, type PreviewAction } from "./previewActions.ts";
import { ACCOUNT_ANSWERS, AccountDemo, SETUP_ANSWERS, SetupDemo, SIGN_IN_ANSWERS, SignInDemo, type Answer }
  from "./previewAuth.ts";
import { DecisionsDemo } from "./recordsDemo.ts";
import { DECISION_STATES, type DecisionState } from "./recordSamples.ts";
import { GENERAL_STATES, GeneralDemo, type GeneralState } from "./generalDemo.ts";
import { HEALTH_STATES, HealthDemo, healthRole, type HealthState } from "./healthDemo.ts";
import { HOURS_STATES, HoursDemo, type HoursState } from "./hoursDemo.ts";
import { STALLED_STATES, StalledDemo, type StalledState } from "./stalledDemo.ts";
import { PROMPT_STATES, PromptsDemo, promptProjects, promptsRole, type PromptState } from "./promptsDemo.ts";
import { PEOPLE_STATES, PeopleDemo, peopleRole, type PeopleDemoState } from "./peopleDemo.ts";
import { HISTORY_STATES, HistoryDemo, historyRole, type HistoryDemoState } from "./historyDemo.ts";
import { SERVER_STATES, ServerDemo, type ServerDemoState } from "./serverDemo.ts";
import { SESSION_STATES, SessionsDemo, sessionsRole, type SessionDemoState } from "./sessionsDemo.ts";
import { isScenario, sample, SCENARIOS, type Scenario } from "./samples.ts";
import type { BoardData } from "../views/settingsBoard.ts";

const SCREENS = [
  { name: "inbox", label: "Home" },
  { name: "queue", label: "Projects" },
  { name: "priority", label: "Priority" },
  { name: "decisions", label: "Decisions" },
  { name: "chats", label: "Chats" },
  { name: "settings", label: "Settings" },
  { name: "window", label: "Hours" },
  { name: "colors", label: "Colours" },
  { name: "host", label: "Server" },
  { name: "login", label: "Sign in" },
  { name: "setup", label: "Set up" },
  { name: "account", label: "Account" },
] as const;

/** Who the Colours page can be shown to. */
const COLOR_ROLES: readonly { readonly id: Role; readonly label: string }[] = [
  { id: "owner", label: "owner" }, { id: "editor", label: "editor" }, { id: "viewer", label: "viewer" },
];

/** Not one of the app's routes: a page of the preview alone. */
const FILE_TEST = "/filetest";

/** Something to press in the preview's own line, with its explanation. */
function explained(text: string, children: ComponentChildren, key?: string) {
  return h(Tooltip, { ...(key === undefined ? {} : { key }), text, control: true, children });
}

/** The states one screen can be shown in. */
export interface Choice {
  readonly value: string;
  readonly options: readonly { readonly id: string; readonly label: string }[];
  readonly onChange: (next: string) => void;
}

/** To see the special moments without waiting for one. */
export interface Play {
  readonly splat: () => void;
  readonly smear: () => void;
  readonly finishStep: () => void;
  /** The two guides, started from the link pressed. */
  readonly guide: (from: HTMLElement) => void;
  readonly setupGuide: (from: HTMLElement) => void;
  readonly newProject: (as: NewProjectAs) => void;
}

/** Whose popup a new project shows: of an owner with own colours (both steps), an owner with the shared
 * ones (the first alone), or someone with own colours who may not set the shared ones (the second alone). */
export type NewProjectAs = "both" | "everyone" | "own";

const NEW_PROJECT_AS: readonly { readonly id: NewProjectAs; readonly label: string }[] = [
  { id: "both", label: "both steps" }, { id: "everyone", label: "for everyone only" },
  { id: "own", label: "only for you" },
];

export function PreviewBanner(props: { readonly view: ViewName; readonly linkTo: (path: string) => string;
  readonly choice: Choice; readonly play?: Play; readonly again?: () => void }) {
  const { choice } = props;
  const [newAs, setNewAs] = useState<NewProjectAs>("both");
  return note("div", "This line belongs to the preview, not the dashboard. Everything below is made up and nothing is sent.",
  { className: "preview-banner", role: "note" }, [
    h("span", null, "Preview with made-up data"),
    h("nav", { "aria-label": "Preview screens" }, [...SCREENS.map((screen) => h("a", {
      key: screen.name,
      className: "preview-link",
      "aria-current": props.view === screen.name ? "page" : undefined,
      // a plain link: following it changes the fragment, which the router hears
      href: props.linkTo(href(screen.name)),
    }, screen.label)), explained("Try the ways of choosing files. Only the preview has this page.",
      h("a", { className: "preview-link", href: props.linkTo(FILE_TEST) }, "File test"), "filetest")]),
    explained("Show what the phone sends for a touch. For finding a fault only a real phone has.",
      h("button", { type: "button", className: "link-button", onClick: toggleTouchLog }, "Touch log"), "touchlog"),
    explained("Show this screen in another situation. A normal day, something wrong, a guest, and so on.",
      h("label", null, [
      "Show: ",
      h("select", {
        // a new list per screen
        key: props.view,
        onChange: (event: Event) => {
          if (event.target instanceof HTMLSelectElement) choice.onChange(event.target.value);
        },
      }, choice.options.map((item) =>
        h("option", { key: item.id, value: item.id, selected: item.id === choice.value }, item.label))),
    ])),
    props.again === undefined ? null : explained("Play the screen from the start: its paint comes out again.",
      h("button", { type: "button", className: "link-button", onClick: props.again }, "Play again"), "again"),
    props.play === undefined ? null : h("span", { className: "preview-play" }, ["Play:",
      explained("Play the splat of paint. It comes when a question is answered or a step is finished.",
        h("button", { type: "button", className: "link-button", onClick: props.play.splat }, "Splat")),
      explained("Play the smear of paint. It comes when you move to another project.",
        h("button", { type: "button", className: "link-button", onClick: props.play.smear }, "Smear")),
      props.view === "inbox"
        ? explained("Mark one step of the plan as done. To see what happens then.",
          h("button", { type: "button", className: "link-button", onClick: props.play.finishStep }, "Finish a step"))
        : null,
      explained("Starts the guide behind the question mark, the same as pressing it.",
        h("button", { type: "button", className: "link-button",
          onClick: (event: Event) => props.play!.guide(event.currentTarget as HTMLElement) }, "Guide")),
      explained("Starts the guide as set-up ends with it: it starts over when let go too early; Escape gives it up.",
        h("button", { type: "button", className: "link-button",
          onClick: (event: Event) => props.play!.setupGuide(event.currentTarget as HTMLElement) }, "Set-up guide")),
      props.view === "colors"
        ? h(Fragment, null, [
          explained("A new project appears. To see how it gets its colour.",
            h("button", { type: "button", className: "link-button", onClick: () => props.play!.newProject(newAs) },
              "New project")),
          explained("Whose popup the new project shows: both steps, only the one for everyone, or only your own.",
            h("select", { "aria-label": "New project's popup", onChange: (event: Event) => {
              const next = NEW_PROJECT_AS.find((item) => item.id === (event.currentTarget as HTMLSelectElement).value);
              if (next !== undefined) setNewAs(next.id);
            } }, NEW_PROJECT_AS.map((item) =>
              h("option", { key: item.id, value: item.id, selected: item.id === newAs }, item.label)))),
        ])
        : null,
    ]),
    NOT_DONE.length === 0 ? null : h("details", { className: "preview-todo" }, [
      h("summary", null, h(Tooltip, { text: "So you don't report what is known: what this version lacks. The list changes with each version.",
      children: `Not done yet (${NOT_DONE.length})` })),
      h("ul", null, NOT_DONE.map((item) => h("li", { key: item }, item))),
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
    answer: (id, text, files) => change({ kind: "answer", id, text, files: names(files) }),
    decide: (id, accept) => change({ kind: "decide", id, accept }),
    dismissNotice: (id) => change({ kind: "dismissNotice", id }),
    replyNotice: (id, text, files) => change({ kind: "replyNotice", id, text, files: names(files) }),
    send: (project, text, files) => change({ kind: "send", project, text, files: names(files) }),
    followUp: (project, thread, text, files) => change({ kind: "followUp", project, thread, text, files: names(files) }),
    dismissThread: (project, thread) => change({ kind: "dismissThread", project, thread }),
    retry: (project, thread) => change({ kind: "retry", project, thread }),
    reload,
  };
}

/** What the board's tiles show, from the made-up data. */
function boardData(data: HomeData, projects: number): BoardData {
  const colors = data.projects.map((project) => project.color);
  const night = (from: number): readonly { readonly from: number; readonly to: number }[] =>
    [{ from, to: from + 0.21 }, { from: from + 0.23, to: from + 0.44 }];
  const stopped = data.problems.length > 0;
  return {
    window: { days: [night(0.54), night(0.54), night(0.52), [{ from: 0.52, to: 0.62 }, { from: 0.63, to: 0.72 }],
      night(0.08)], state: "today 23" },
    colors,
    host: { ok: !stopped, state: stopped ? "Needs you" : "All fine" },
    people: [{ name: "Sam", patches: colors.slice(0, 3).map((color, at) => ({ color, looks: at === 2 })) },
      { name: "Kim", patches: colors.slice(0, 1).map((color) => ({ color, looks: true })) }],
    account: { good: [true, true, false], state: "3 codes left" },
    audit: { colors: [0, 0, null, 1, 0, 2, null, 1].map((at) => at === null ? null : colors[at % projects] ?? null),
      state: "8 today" },
    prompts: { changed: [false, true, false], state: "2 changed" },
    general: { changed: [false, true, false, false, true, false, false], state: "2 changed" },
  };
}

export interface PreviewAppProps {
  readonly env: NavigationEnv;
  readonly scenario?: Scenario;
}

interface PreviewEnv extends NavigationEnv {
  /** Goes to a page from outside the shell, which has its own router. */
  go(path: string): void;
}

/** The env as the preview needs it: it hears every move, also the shell's own. */
function watched(env: NavigationEnv, seen: (view: ViewName, path: string) => void): PreviewEnv {
  const listeners = new Set<() => void>();
  const moved = (): void => seen(resolve(env.pathname()), env.pathname());
  return {
    ...env,
    pushState: (path) => {
      env.pushState(path);
      moved();
    },
    onPopState: (listener) => {
      listeners.add(listener);
      const stop = env.onPopState(() => {
        moved();
        listener();
      });
      return () => {
        listeners.delete(listener);
        stop();
      };
    },
    go: (path) => {
      env.pushState(path);
      moved();
      for (const listener of listeners) listener();
    },
  };
}

/** How long the preview takes to sort a message, so that the loading mark can be seen. */
const SORT_MS = 1500;


/** Names for the projects the preview can invent. */
const NEW_PROJECTS = ["Book club", "Photo sorter", "Budget sheet", "Language cards"];

const browserZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone;

export function PreviewApp(props: PreviewAppProps) {
  const [view, setView] = useState<ViewName>(() => resolve(props.env.pathname()));
  const [path, setPath] = useState(() => props.env.pathname());
  const [env] = useState(() => watched(props.env, (next, at) => {
    setView(next);
    setPath(at);
  }));
  const projects = useProjectsPreview();
  // what is marked on the Priority page, shown on the project pages too (D-503)
  const [marks, setMarks] = useState<ReadonlySet<string>>(() => new Set(
    projectSample("typical").projects.filter((project) => project.highlighted === true).map((project) => project.id)));
  const [scenario, setScenario] = useState<Scenario>(props.scenario ?? "typical");
  const [data, setData] = useState<HomeData>(() => sample(props.scenario ?? "typical"));
  const [signInAnswer, setSignInAnswer] = useState<Answer>("works");
  const [setupAnswer, setSetupAnswer] = useState<Answer>("new");
  const [accountAnswer, setAccountAnswer] = useState<Answer>("works");
  const [decisionState, setDecisionState] = useState<DecisionState>("normal");
  const [hoursState, setHoursState] = useState<HoursState>("normal");
  const [stalledState, setStalledState] = useState<StalledState>("normal");
  const [healthState, setHealthState] = useState<HealthState>("normal");
  const [promptState, setPromptState] = useState<PromptState>("changed");
  const [sessionState, setSessionState] = useState<SessionDemoState>("normal");
  const [historyState, setHistoryState] = useState<HistoryDemoState>("normal");
  const [peopleState, setPeopleState] = useState<PeopleDemoState>("normal");
  const [serverState, setServerState] = useState<ServerDemoState>("normal");
  const [priorityState, setPriorityState] = useState<PriorityState>("normal");
  const [askZone, setAskZone] = useState(false);
  // "Play again": the screen starts over, with its paint
  const [round, setRound] = useState(0);
  const [motion, setMotionChoice] = useState<MotionSetting>(motionLevel);
  const [colors, setColors] = useState<Colors>(DEFAULT_PALETTE);
  const [viewAs, setViewAs] = useState<Role>("owner");
  const [generalState, setGeneralState] = useState<GeneralState>("normal");
  /** A new project whose own colour is still to be chosen. */
  const [asked, setAsked] = useState<string | null>(null);
  const [defaults, setDefaults] = useState<Readonly<Record<string, string>>>(() =>
    Object.fromEntries(sample(props.scenario ?? "typical").projects.map((project) => [project.id, project.color])));
  const mode = useMode();
  const seenRoles = rolesSeen(colors);
  useRoleColors(seenRoles, mode);
  const seen: HomeData = { ...data, projects: projectsSeen(colors, data.projects) };
  const newProject = (as: NewProjectAs): void => {
    // the case asked for is set up as it would really come about, so that the page behind agrees
    setViewAs(as === "own" ? "editor" : "owner");
    setColors((current) => ({ ...current, onlyMe: as !== "everyone" }));
    const at = data.projects.length;
    const id = `new-${at}`;
    const name = NEW_PROJECTS[at % NEW_PROJECTS.length]!;
    // the shared colour: the furthest from the shared ones
    const color = suggest(data.projects, colors.checks, statusColors(colors.shared));
    setDefaults((current) => ({ ...current, [id]: color }));
    setData((current) => ({ ...current,
      projects: [...current.projects, { id, name, color, current: false, threads: [], canWrite: true }] }));
    setAsked(id);
  };
  // a new project made on the Projects page asks for its colour too
  const made = projects.data.projects.find((project) => project.id === asked);
  const askedProject = data.projects.find((project) => project.id === asked) ?? made;
  const openProject = path.startsWith(`${href("queue")}/`) ? path.slice(href("queue").length + 1) : null;
  const linkTo = (to: string): LinkProps => ({
    href: env.href === undefined ? to : env.href(to),
    onClick: (event: MouseEvent) => {
      if (event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      env.go(to);
    },
  });
  const show = (next: Scenario): void => {
    setScenario(next);
    setData(sample(next));
    setDefaults(Object.fromEntries(sample(next).projects.map((project) => [project.id, project.color])));
  };
  const change = (action: PreviewAction): void => {
    setData((current) => applyAction(current, action));
  };
  useEffect(() => {
    if (!isSorting(data)) return undefined;
    const timer = setTimeout(() => change({ kind: "sorted" }), SORT_MS);
    return () => clearTimeout(timer);
  }, [data]);
  // the file test has no shell, whose router otherwise hears the moves
  useEffect(() => env.onPopState(() => {}), [env]);
  const fileTest = view === "not_found" && env.pathname() === FILE_TEST;
  const actions = actionsFor(change, () => show("typical"));
  const answers = (value: Answer, options: readonly { readonly id: Answer; readonly label: string }[],
    set: (next: Answer) => void): Choice => ({
    value,
    options,
    onChange: (next) => {
      const found = options.find((item) => item.id === next);
      if (found !== undefined) set(found.id);
    },
  });
  /** A page made of two parts: the states of both in one list; choosing one keeps the other. */
  const both = <A extends string, B extends string>(first: A, firsts: readonly { readonly id: A; readonly label: string }[],
    setFirst: (next: A) => void, second: B, seconds: readonly { readonly id: B; readonly label: string }[],
    setSecond: (next: B) => void, named: string): Choice => ({
    value: second === seconds[0]!.id ? first : `+${second}`,
    options: [...firsts, ...seconds.slice(1).map((item) => ({ id: `+${item.id}`, label: `${named}${item.label}` }))],
    onChange: (next) => {
      const a = firsts.find((item) => item.id === next);
      const b = seconds.find((item) => `+${item.id}` === next);
      setFirst(a?.id ?? firsts[0]!.id);
      setSecond(b?.id ?? seconds[0]!.id);
    },
  });
  const choice: Choice = view === "login" ? answers(signInAnswer, SIGN_IN_ANSWERS, setSignInAnswer)
    : view === "setup" ? answers(setupAnswer, SETUP_ANSWERS, setSetupAnswer)
    : view === "account" ? answers(accountAnswer, ACCOUNT_ANSWERS, setAccountAnswer)
    : view === "decisions" ? { value: decisionState, options: DECISION_STATES,
      onChange: (next) => setDecisionState(DECISION_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "window" ? { value: hoursState, options: HOURS_STATES,
      onChange: (next) => setHoursState(HOURS_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "prompts" ? { value: promptState, options: PROMPT_STATES,
      onChange: (next) => setPromptState(PROMPT_STATES.find((item) => item.id === next)?.id ?? "changed") }
    : view === "audit" ? { value: historyState, options: HISTORY_STATES,
      onChange: (next) => setHistoryState(HISTORY_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "people" ? { value: peopleState, options: PEOPLE_STATES,
      onChange: (next) => setPeopleState(PEOPLE_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "host" ? both(serverState, SERVER_STATES, setServerState, healthState, HEALTH_STATES, setHealthState,
      "Health: ")
    : view === "chats" ? both(stalledState, STALLED_STATES, setStalledState, sessionState, SESSION_STATES,
      setSessionState, "Running: ")
    : view === "queue" ? { value: projects.state, options: PROJECT_STATES,
      onChange: (next) => {
        if (!isProjectsState(next)) return;
        projects.show(next);
        // the empty state shows that project's page, the others the list
        env.go(next === "empty" ? `${href("queue")}/${EMPTY_ID}` : href("queue"));
      } }
    : view === "priority" ? { value: priorityState, options: PRIORITY_STATES,
      onChange: (next) => setPriorityState(PRIORITY_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "general" ? { value: generalState, options: GENERAL_STATES,
      onChange: (next) => {
        const state = GENERAL_STATES.find((item) => item.id === next)?.id ?? "normal";
        setGeneralState(state);
        setViewAs(state === "editor" || state === "viewer" ? state : "owner");
      } }
    : view === "colors" ? { value: viewAs, options: COLOR_ROLES,
      onChange: (next) => setViewAs(COLOR_ROLES.find((item) => item.id === next)?.id ?? "owner") }
    : { value: scenario, options: SCENARIOS, onChange: (next) => { if (isScenario(next)) show(next); } };
  const setZone = (timeZone: string): void => setData((current) => ({ ...current, timeZone }));
  return h(Fragment, null, [
    h(PreviewBanner, { view, choice, linkTo: (path) => env.href === undefined ? path : env.href(path),
      ...(view === "login" || view === "setup" ? { again: () => {
        setRound((count) => count + 1);
        replay();
      } } : fileTest ? {} : { play: {
        newProject,
        splat: showSplat,
        smear: showSmear,
        finishStep: () => {
          // on a phone the plan is below the fold: show it first, then finish the step
          document.querySelector(".phase-grid")?.scrollIntoView({ block: "center" });
          change({ kind: "finishPhase" });
        },
        guide: (from: HTMLElement) => startGuide(from, false),
        setupGuide: (from: HTMLElement) => startSetupGuide(from, () => {}),
      } }) }),
    fileTest ? h(FileTest, null) : h(Shell, {
      env,
      // what someone without the right sees: the page is not in their menu, and its address says nothing
      state: (view === "window" && hoursState === "guest") || (view === "chats" && stalledState === "guest")
        ? { ...shellState(data), role: "viewer" }
        : view === "prompts" ? { ...shellState(data), role: promptsRole(promptState) }
        : view === "chats" && sessionState !== "normal" ? { ...shellState(data), role: sessionsRole(sessionState) }
        : view === "audit" ? { ...shellState(data), role: historyRole(historyState) }
        : view === "people" ? { ...shellState(data), role: peopleRole(peopleState) }
        : view === "colors" ? { ...shellState(data), role: viewAs }
        : view === "host" ? { ...shellState(data), role: healthRole(healthState),
          ...(healthState === "broken" ? { backupFailing: "1d" } : {}) }
        : shellState(data),
      onTogglePause: () => change({ kind: "togglePause" }),
      // keyed by the state shown, so half-typed text and opened lists don't carry over
      home: h(Home, { key: scenario, data: seen, actions }),
      decisions: h(DecisionsDemo, { key: decisionState, state: decisionState }),
      stalled: h(StalledDemo, { key: stalledState, state: stalledState, now: data.now, timeZone: data.timeZone,
        paused: data.paused !== null }),
      hours: h(HoursDemo, { key: hoursState, state: hoursState, now: data.now, timeZone: data.timeZone,
        paused: data.paused !== null }),
      prompts: h(PromptsDemo, { key: promptState, state: promptState, now: data.now,
        projects: promptProjects(seen.projects) }),
      driven: h(SessionsDemo, { key: sessionState, state: sessionState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects }),
      audit: h(HistoryDemo, { key: historyState, state: historyState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects }),
      people: h(PeopleDemo, { key: peopleState, state: peopleState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects }),
      server: h(ServerDemo, { key: serverState, state: serverState, now: data.now, timeZone: data.timeZone,
        links: { health: linkTo(href("host")), general: linkTo(href("general")) } }),
      health: h(HealthDemo, { key: healthState, state: healthState, now: data.now, timeZone: data.timeZone }),
      login: h(SignInDemo, { key: `${signInAnswer} ${round}`, answer: signInAnswer,
        onSignedIn: () => {
          setAskZone(true);
          env.go(href("inbox"));
        } }),
      setup: h(SetupDemo, { key: `${setupAnswer} ${round}`, answer: setupAnswer,
        next: { onProject: () => env.go(`${href("queue")}/${NEW_PATH}`), onSettings: () => env.go(href("settings")),
          onColors: () => env.go(href("colors")), onSkip: () => env.go(href("inbox")) } }),
      account: h(AccountDemo, { key: `${accountAnswer} ${data.role}`, answer: accountAnswer, role: data.role,
        now: data.now, timeZone: data.timeZone, onTimeZone: setZone, onSignOut: () => env.go(href("login")) }),
      projects: h(Projects, {
        key: projects.state,
        data: { ...projects.data, projects: (projectsSeen(colors, projects.data.projects) as typeof projects.data.projects)
          .map((project) => ({ ...project, highlighted: marks.has(project.id) })) },
        open: openProject,
        link: (to) => linkTo(to === null ? href("queue") : `${href("queue")}/${to}`),
        page: (name) => linkTo(href(name)),
        onCreated: (id) => {
          env.go(`${href("queue")}/${id}`);
          // the shared colour it starts with: the furthest from the others (D-496)
          projects.recolor(id, suggest(projects.data.projects, colors.checks, statusColors(colors.shared)));
          if (mayCreate(projects.data)) setAsked(id);
        },
        actions: projects.actions,
      }),
      priority: h(PriorityDemo, { key: priorityState, state: priorityState, marked: marks, onMarks: setMarks,
        colors: (list) => projectsSeen(colors, list) as typeof list,
        link: (to) => linkTo(to === null ? href("queue") : `${href("queue")}/${to}`) }),
      settings: h(Fragment, null, [
        h(GeneralDemo, { key: generalState, state: generalState, mayEdit: viewAs === "owner",
          paused: data.paused !== null, hours: linkTo(href("window")) }),
        h(MotionSettingChoice, { value: motion, onChange: (next) => {
          // at once, before the redraw: the knob's own movement is already the chosen kind
          chooseMotion(next);
          setMotionChoice(next);
        } }),
      ]),
      board: boardData(seen, projects.data.projects.length),
      colors: h(ProjectSettings, { projects: data.projects, colors, onColors: setColors, defaults, role: viewAs,
        onColor: (project, color) => change({ kind: "color", project, color }) }),
    }),
    askedProject === undefined ? null : h(NewProjectColor, {
      key: askedProject.id,
      project: askedProject,
      projects: made === undefined ? data.projects : projects.data.projects,
      colors,
      role: made === undefined ? viewAs : projects.data.role,
      onShared: (color) => made === undefined ? change({ kind: "color", project: askedProject.id, color })
        : projects.recolor(askedProject.id, color),
      onChecks: (checks, own) => setColors((current) => ({
        ...withChecks({ ...current, onlyMe: own }, checks), onlyMe: current.onlyMe })),
      onDone: (color) => {
        if (color !== undefined) {
          setColors((current) => ({ ...current,
            own: { ...current.own, projects: { ...current.own.projects, [askedProject.id]: color } } }));
        }
        setAsked(null);
      },
    }),
    askZone ? h(TimeZonePopup, {
      browser: browserZone(),
      current: data.timeZone,
      movesRunHours: data.role === "owner",
      onSave: (timeZone) => {
        setZone(timeZone);
        setAskZone(false);
      },
      onKeep: () => setAskZone(false),
    }) : null,
  ]);
}
