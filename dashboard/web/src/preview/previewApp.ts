// The owner preview's root component (docs/phase6a_plan.md §3.9, D-211): the real `Shell` and
// screens over made-up data, under one line that says so, links to them and switches their states.
// Split from preview/main.ts (mirroring shell.ts/main.ts) so it can be rendered with
// preact-render-to-string in a test, never touching the real DOM.
import { kw, say, type Text } from "../glossary.ts";
import { Fragment, h, type ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { suggest } from "../colorMath.ts";
import { useMode } from "../colorPicker.ts";
import { DEFAULT_PALETTE, projectsSeen, mayEditShared, rolesSeen, statusColors, useRoleColors, withChecks,
  type Colors } from "../palette.ts";
import { formatAge } from "../format.ts";
import { showSmear, showSplat } from "../motion.ts";
import { href, resolve, watchedEnv, type NavigationEnv, type ViewName } from "../router.ts";
import { PLACEHOLDER_STATE, Shell, type ShellState } from "../shell.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note } from "../views/explain.ts";
import { TimeZonePopup } from "../views/auth.ts";
import { replay } from "../welcome/pool.ts";
import { Home } from "../views/home.ts";
import { useCalmMoment } from "../components/calm.ts";
import { TidyOfferPopup } from "../views/tidy.ts";
import { NewProjectColor, unasked } from "../views/newProjectColor.ts";
import { ColoursPage } from "../views/projectSettings.ts";
import { NEW_PATH, Projects, type LinkProps } from "../views/projects.ts";
import { mayCreate } from "../views/projectTypes.ts";
import { PRIORITY_STATES, PriorityDemo, type PriorityState } from "./priorityDemo.ts";
import { useProjectsPreview } from "./projectPreview.ts";
import { EMPTY_ID, isProjectsState, PROJECT_STATES, projectSample } from "./projectSamples.ts";
import { type HomeActions, type HomeData, type Role } from "../views/types.ts";
import { startGuide, startSetupGuide } from "../components/guide.ts";
import { toggleTouchLog } from "./touchLog.ts";
import { FileTest } from "./fileTest.ts";
import { NOT_DONE } from "./notDone.ts";
import { applyAction, sentFiles, isSorting, type PreviewAction } from "./previewActions.ts";
import { ACCOUNT_ANSWERS, AccountDemo, SETUP_ANSWERS, SetupDemo, SIGN_IN_ANSWERS, SignInDemo, type Answer }
  from "./previewAuth.ts";
import { DecisionsDemo, useDecisionsDemo } from "./recordsDemo.ts";
import { DECISION_STATES, OFFER_STATES } from "./recordSamples.ts";
import { GENERAL_STATES, GeneralDemo, type GeneralState } from "./generalDemo.ts";
import { HOURS_STATES, HoursDemo, MIXED, type HoursState } from "./hoursDemo.ts";
import { bars } from "../views/hoursModel.ts";
import { CHATS_STATES, ChatsDemo, chatsRole, type ChatsState } from "./chatsDemo.ts";
import { PROMPT_STATES, PromptsDemo, promptProjects, promptsRole, type PromptState } from "./promptsDemo.ts";
import { PEOPLE_STATES, PeopleDemo, peopleRole, type PeopleDemoState } from "./peopleDemo.ts";
import { HISTORY_STATES, HistoryDemo, historyRole, type HistoryDemoState } from "./historyDemo.ts";
import { SIGNIN_STATES, SignInSettingsDemo, type SignInDemoState } from "./signinDemo.ts";
import { SERVER_STATES, ServerDemo, type ServerDemoState } from "./serverDemo.ts";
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
  { name: "colors", label: "Personalisation" },
  { name: "host", label: "Server" },
  { name: "login", label: "Sign in" },
  { name: "setup", label: "Set up" },
  { name: "account", label: "Account" },
  { name: "signin", label: "Sign-in" },
] as const;

/** Who the Personalisation page can be shown to. */
const COLOR_ROLES: readonly { readonly id: Role; readonly label: string }[] = [
  { id: "owner", label: "owner" }, { id: "editor", label: "editor" }, { id: "viewer", label: "viewer" },
];

/** Not one of the app's routes: a page of the preview alone. */
const FILE_TEST = "/filetest";

/** Something to press in the preview's own line, with its explanation. */
function explained(text: Text, children: ComponentChildren, key?: string) {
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
        ? explained(say`Mark one ${kw("phase", "phase")} of the plan as done. To see what happens then.`,
          h("button", { type: "button", className: "link-button", onClick: props.play.finishStep }, "Finish a phase"))
        : null,
      explained("Starts the guide behind the question mark, the same as pressing it.",
        h("button", { type: "button", className: "link-button",
          onClick: (event: Event) => props.play!.guide(event.currentTarget as HTMLElement) }, "Guide")),
      explained("Starts the guide as set-up ends with it: no way past it, and it starts over when let go too early.",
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
    canPause: ready && data.role === "owner",
    backupFailing: backup === undefined ? null : formatAge(backup.since, data.now),
  };
}

function actionsFor(change: (action: PreviewAction) => void, reload: () => void): HomeActions {
  return {
    answer: (id, text, files) => change({ kind: "answer", id, text, files: sentFiles(files) }),
    decide: (id, accept) => change({ kind: "decide", id, accept }),
    dismissNotice: (id) => change({ kind: "dismissNotice", id }),
    replyNotice: (id, text, files) => change({ kind: "replyNotice", id, text, files: sentFiles(files) }),
    send: (project, text, files) => change({ kind: "send", project, text, files: sentFiles(files) }),
    followUp: (project, thread, text, files) => change({ kind: "followUp", project, thread, text, files: sentFiles(files) }),
    dismissThread: (project, thread) => change({ kind: "dismissThread", project, thread }),
    retry: (project, thread) => change({ kind: "retry", project, thread }),
    reload,
  };
}

/** What the board's tiles show, from the made-up data. */
function boardData(data: HomeData, projects: number): BoardData {
  const colors = data.projects.map((project) => project.color);
  const stopped = data.problems.length > 0;
  return {
    window: { days: bars(MIXED), state: "today 23" },
    colors,
    host: { ok: !stopped, state: stopped ? "Needs you" : "All fine" },
    people: [{ name: "Sam", patches: colors.slice(0, 3).map((color, at) => ({ color, looks: at === 2 })) },
      { name: "Kim", patches: colors.slice(0, 1).map((color) => ({ color, looks: true })) }],
    account: { good: [true, true, false], state: "3 codes left" },
    audit: { colors: [0, 0, null, 1, 0, 2, null, 1].map((at) => at === null ? null : colors[at % projects] ?? null),
      state: "8 today" },
    prompts: { changed: [false, true, false], state: "2 changed" },
    general: { changed: [false, true, false, false, true, false, false], state: "2 changed" },
    signin: { open: [true, true, true], state: "Every way" },
  };
}

export interface PreviewAppProps {
  readonly env: NavigationEnv;
  readonly scenario?: Scenario;
}

/** How long the preview takes to sort a message, so that the loading mark can be seen. */
const SORT_MS = 1500;


/** Names for the projects the preview can invent. */
const NEW_PROJECTS = ["Book club", "Photo sorter", "Budget sheet", "Language cards"];

const browserZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone;

export function PreviewApp(props: PreviewAppProps) {
  const [view, setView] = useState<ViewName>(() => resolve(props.env.pathname()));
  const [path, setPath] = useState(() => props.env.pathname());
  const [env] = useState(() => watchedEnv(props.env, (next, at) => {
    setView(next);
    setPath(at);
  }));
  const projects = useProjectsPreview();
  // what is highlighted on the Priority page: the one place every page of the preview reads it from (D-537)
  const [marks, setMarks] = useState<ReadonlySet<string>>(() => new Set(
    projectSample("typical").projects.filter((project) => project.highlighted === true).map((project) => project.id)));
  const [scenario, setScenario] = useState<Scenario>(props.scenario ?? "typical");
  const [data, setData] = useState<HomeData>(() => sample(props.scenario ?? "typical"));
  const [signInAnswer, setSignInAnswer] = useState<Answer>("works");
  const [setupAnswer, setSetupAnswer] = useState<Answer>("new");
  const [accountAnswer, setAccountAnswer] = useState<Answer>("works");
  const decisions = useDecisionsDemo();
  const [hoursState, setHoursState] = useState<HoursState>("normal");
  const [chatsState, setChatsState] = useState<ChatsState>("normal");
  const [promptState, setPromptState] = useState<PromptState>("changed");
  const [historyState, setHistoryState] = useState<HistoryDemoState>("normal");
  const [peopleState, setPeopleState] = useState<PeopleDemoState>("normal");
  const [serverState, setServerState] = useState<ServerDemoState>("normal");
  const [priorityState, setPriorityState] = useState<PriorityState>("normal");
  const [askZone, setAskZone] = useState(false);
  // signed in without a role (D-622): Home and the own account show what that person gets, until the next sign-in
  const [roleless, setRoleless] = useState(false);
  const noRole = roleless && (view === "inbox" || view === "settings" || view === "account");
  useEffect(() => {
    if (view === "login") setRoleless(false);
  }, [view]);
  // "Play again": the screen starts over, with its paint
  const [round, setRound] = useState(0);
  const [colors, setColors] = useState<Colors>(DEFAULT_PALETTE);
  const [viewAs, setViewAs] = useState<Role>("owner");
  const [generalState, setGeneralState] = useState<GeneralState>("normal");
  const [signInState, setSignInState] = useState<SignInDemoState>("normal");
  /** A new project whose own colour is still to be chosen. */
  const [asked, setAsked] = useState<string | null>(null);
  // the projects this reader has been asked about, or that were there before (D-557)
  const [known, setKnown] = useState<ReadonlySet<string>>(() => new Set(
    [...sample(props.scenario ?? "typical").projects, ...projects.data.projects].map((project) => project.id)));
  const know = (list: readonly { readonly id: string }[]): void => {
    setKnown((current) => list.every((project) => current.has(project.id)) ? current
      : new Set([...current, ...list.map((project) => project.id)]));
  };
  const [defaults, setDefaults] = useState<Readonly<Record<string, string>>>(() =>
    Object.fromEntries(sample(props.scenario ?? "typical").projects.map((project) => [project.id, project.color])));
  const mode = useMode();
  const seenRoles = rolesSeen(colors);
  useRoleColors(seenRoles, mode);
  const seen: HomeData = { ...data, projects: projectsSeen(colors, data.projects)
    .map((project) => ({ ...project, highlighted: marks.has(project.id) })) };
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
    // "only for you" is one somebody else made: it is asked about by itself, like any such one
    if (as !== "own") setAsked(id);
  };
  const everyProject = [...data.projects, ...projects.data.projects];
  // without own colours nothing has to be chosen, so what comes meanwhile counts as known
  useEffect(() => {
    if (!colors.onlyMe) know(everyProject);
  }, [colors.onlyMe, data.projects, projects.data.projects]);
  const waiting = asked !== null || view === "login" || view === "setup" ? undefined
    : unasked(colors, everyProject, known);
  const calm = useCalmMoment(waiting?.id ?? null);
  const due = asked ?? calm;
  // a new project made on the Projects page asks for its colour too
  const made = projects.data.projects.find((project) => project.id === due);
  const askedProject = data.projects.find((project) => project.id === due) ?? made;
  const openDecisions = path.startsWith(`${href("decisions")}/`)
    ? path.slice(href("decisions").length + 1) : null;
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
    know(sample(next).projects);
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
  const choice: Choice = view === "login" ? answers(signInAnswer, SIGN_IN_ANSWERS, setSignInAnswer)
    : view === "setup" ? answers(setupAnswer, SETUP_ANSWERS, setSetupAnswer)
    : view === "account" ? answers(accountAnswer, ACCOUNT_ANSWERS, setAccountAnswer)
    : view === "decisions" ? { value: decisions.state, options: DECISION_STATES,
      onChange: (next) => decisions.show(DECISION_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "window" ? { value: hoursState, options: HOURS_STATES,
      onChange: (next) => setHoursState(HOURS_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "prompts" ? { value: promptState, options: PROMPT_STATES,
      onChange: (next) => setPromptState(PROMPT_STATES.find((item) => item.id === next)?.id ?? "changed") }
    : view === "audit" ? { value: historyState, options: HISTORY_STATES,
      onChange: (next) => setHistoryState(HISTORY_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "people" ? { value: peopleState, options: PEOPLE_STATES,
      onChange: (next) => setPeopleState(PEOPLE_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "host" ? { value: serverState, options: SERVER_STATES,
      onChange: (next) => setServerState(SERVER_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "chats" ? { value: chatsState, options: CHATS_STATES,
      onChange: (next) => setChatsState(CHATS_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "queue" ? { value: projects.state, options: PROJECT_STATES,
      onChange: (next) => {
        if (!isProjectsState(next)) return;
        projects.show(next);
        know(projectSample(next).projects);
        // the empty state shows that project's page, the others the list
        env.go(next === "empty" ? `${href("queue")}/${EMPTY_ID}` : href("queue"));
      } }
    : view === "priority" ? { value: priorityState, options: PRIORITY_STATES,
      onChange: (next) => setPriorityState(PRIORITY_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "signin" ? { value: signInState, options: SIGNIN_STATES,
      onChange: (next) => setSignInState(SIGNIN_STATES.find((item) => item.id === next)?.id ?? "normal") }
    : view === "general" ? { value: generalState, options: GENERAL_STATES,
      onChange: (next) => {
        const state = GENERAL_STATES.find((item) => item.id === next)?.id ?? "normal";
        setGeneralState(state);
        setViewAs(state === "editor" || state === "viewer" ? state : "owner");
      } }
    : view === "colors" ? { value: viewAs, options: COLOR_ROLES,
      onChange: (next) => setViewAs(COLOR_ROLES.find((item) => item.id === next)?.id ?? "owner") }
    // Home's list has the tidy-up's popup too
    : view === "inbox" ? { value: OFFER_STATES.find((item) => item.id === decisions.state)?.id ?? scenario,
      options: [...SCENARIOS, ...OFFER_STATES], onChange: (next) => {
        const offer = OFFER_STATES.find((item) => item.id === next);
        if (offer === undefined && !isScenario(next)) return;
        decisions.show(offer?.id ?? "normal");
        show(isScenario(next) ? next : "typical");
      } }
    : { value: scenario, options: SCENARIOS, onChange: (next) => { if (isScenario(next)) show(next); } };
  const chats = h(ChatsDemo, { key: chatsState, state: chatsState, now: data.now, timeZone: data.timeZone,
    paused: data.paused !== null, projects: seen.projects });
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
      noRole,
      state: noRole ? PLACEHOLDER_STATE
        : (view === "window" && hoursState === "guest")
        ? { ...shellState(data), role: "viewer" }
        : view === "prompts" ? { ...shellState(data), role: promptsRole(promptState) }
        : view === "chats" ? { ...shellState(data), role: chatsRole(chatsState) }
        : view === "audit" ? { ...shellState(data), role: historyRole(historyState) }
        : view === "people" ? { ...shellState(data), role: peopleRole(peopleState) }
        : view === "colors" ? { ...shellState(data), role: viewAs }
        : view === "host" && serverState === "failing" ? { ...shellState(data), backupFailing: "1d" }
        : shellState(data),
      onTogglePause: () => change({ kind: "togglePause" }),
      postbox: { entries: data.load === "ok" ? data.post ?? [] : [], projects: seen.projects,
        clock: { now: data.now, timeZone: data.timeZone }, link: linkTo,
        onDismiss: (id: string) => change({ kind: "dismissPost", id }) },
      // keyed by the state shown, so half-typed text and opened lists don't carry over
      home: h(Home, { key: scenario, data: seen, actions }),
      decisions: h(DecisionsDemo, { key: decisions.round, demo: decisions, marked: marks, open: openDecisions,
        also: projectsSeen(colors, projects.data.projects),
        onShow: (key) => env.go(key === null ? href("decisions") : `${href("decisions")}/${key}`) }),
      chats,
      hours: h(HoursDemo, { key: hoursState, state: hoursState, now: data.now, timeZone: data.timeZone,
        paused: data.paused !== null }),
      prompts: h(PromptsDemo, { key: promptState, state: promptState, now: data.now,
        projects: promptProjects(seen.projects) }),
      audit: h(HistoryDemo, { key: historyState, state: historyState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects }),
      people: h(PeopleDemo, { key: peopleState, state: peopleState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects }),
      signin: h(SignInSettingsDemo, { key: signInState, state: signInState,
        projects: seen.projects.map((project) => project.name) }),
      server: h(ServerDemo, { key: serverState, state: serverState, now: data.now, timeZone: data.timeZone,
        projects: seen.projects, path, link: linkTo, go: (to) => env.go(to) }),
      login: h(SignInDemo, { key: `${signInAnswer} ${round}`, answer: signInAnswer,
        onSignedIn: (without) => {
          setRoleless(without === true);
          setAskZone(without !== true);
          env.go(href("inbox"));
        } }),
      setup: h(SetupDemo, { key: `${setupAnswer} ${round}`, answer: setupAnswer,
        next: { onProject: () => env.go(`${href("queue")}/${NEW_PATH}`), onSettings: () => env.go(href("settings")),
          onColors: () => env.go(href("colors")), onSkip: () => env.go(href("inbox")) } }),
      account: h(AccountDemo, { key: `${accountAnswer} ${data.role} ${noRole}`, answer: accountAnswer,
        role: noRole ? null : data.role,
        now: data.now, timeZone: data.timeZone, onTimeZone: setZone, onSignOut: () => env.go(href("login")) }),
      projects: h(Projects, {
        key: projects.state,
        data: { ...projects.data, projects: (projectsSeen(colors, projects.data.projects) as typeof projects.data.projects)
          .map((project) => ({ ...project, highlighted: marks.has(project.id) })) },
        open: openProject,
        link: (to) => linkTo(to === null ? href("queue") : `${href("queue")}/${to}`),
        page: (name, at) => linkTo(at === undefined ? href(name) : `${href(name)}/${at}`),
        onCreated: (id) => {
          env.go(`${href("queue")}/${id}`);
          // the shared colour it starts with: the furthest from the others (D-496)
          projects.recolor(id, suggest(projects.data.projects, colors.checks, statusColors(colors.shared)));
          if (mayCreate(projects.data) && (mayEditShared(projects.data.role) || colors.onlyMe)) setAsked(id);
        },
        actions: projects.actions,
      }),
      priority: h(PriorityDemo, { key: priorityState, state: priorityState, marked: marks, onMarks: setMarks,
        colors: (list) => projectsSeen(colors, list) as typeof list,
        link: (to) => linkTo(to === null ? href("queue") : `${href("queue")}/${to}`) }),
      settings: h(GeneralDemo, { key: generalState, state: generalState, mayEdit: viewAs === "owner",
          paused: data.paused !== null, hours: linkTo(href("window")) }),
      board: noRole ? {} : boardData(seen, projects.data.projects.length),
      colors: h(ColoursPage, {
        projects: data.projects.map((project) => ({ ...project, highlighted: marks.has(project.id) })), colors, onColors: setColors, defaults, role: viewAs,
        onColor: (project, color) => change({ kind: "color", project, color }) }),
    }),
    // Start leads to the project, where "Claude is reading" shows
    h(TidyOfferPopup, { key: `offer ${decisions.round}`, data: decisions.data,
      ready: !fileTest && view !== "login" && view !== "setup" && !askZone && due === null
        && data.load === "ok",
      onAnswer: (project: string, start: boolean) => {
        decisions.actions.offerAnswer(project, start);
        if (start) env.go(`${href("decisions")}/${project}`);
      } }),
    askedProject === undefined ? null : h(NewProjectColor, {
      key: askedProject.id,
      project: askedProject,
      projects: made === undefined ? data.projects : projects.data.projects,
      colors,
      role: made === undefined ? viewAs : projects.data.role,
      mineOnly: asked === null,
      onShared: (color) => made === undefined ? change({ kind: "color", project: askedProject.id, color })
        : projects.recolor(askedProject.id, color),
      onChecks: (checks, own) => setColors((current) => ({
        ...withChecks({ ...current, onlyMe: own }, checks), onlyMe: current.onlyMe })),
      onDone: (color) => {
        if (color !== undefined) {
          setColors((current) => ({ ...current,
            own: { ...current.own, projects: { ...current.own.projects, [askedProject.id]: color } } }));
        }
        know([askedProject]);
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
