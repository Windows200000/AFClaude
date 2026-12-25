// The app shell: the frame around every view (docs/phase6a_plan.md §3.8, design §3/§3.1): top bar
// (automation with its state, inbox badge, "?"), navigation (a side list on a wide screen, a bottom tab
// bar on a phone; the less used pages sit under Settings, D-075; only the pages the reader's role may
// open, D-298/D-299) and the failed-backup banner above everything (D-350). A function of its props;
// real data is 6c's. Built with Preact's `h()` directly (no JSX/.tsx).
import { h, type ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { AppIcon } from "./components/appIcon.ts";
import { Icon, type IconName } from "./components/icons.ts";
import { SlideTrack } from "./components/slideSwitch.ts";
import { StateButton } from "./components/stateButton.ts";
import { kw, say, type Text } from "./glossary.ts";
import { Tooltip, VerboseToggle } from "./components/tooltip.ts";
import { recolor } from "./motion.ts";
import { ROUTES, Router, type NavigationEnv, type RouteEntry, type ViewName } from "./router.ts";
import { chooseTheme, storedTheme, type Theme } from "./theme.ts";
import { around, note } from "./views/explain.ts";
import type { Role } from "./views/types.ts";

export interface ShellState {
  /** The data is there. Until then the bar shows no values, so none can be mistaken for current ones. */
  readonly ready: boolean;
  /** The reader's highest role, known from the sign-in, before any page data; null = not known yet. */
  readonly role: Role | null;
  readonly paused: boolean;
  readonly runner: "working" | "idle" | "problem";
  readonly inboxCount: number;
  /** The reader may pause and resume everything, which is what this switch does. A project's manager
   * pauses only that project (D-335), with a switch of its own there. */
  readonly canPause: boolean;
  /** How long ago the backup started failing ("2d"), or null. Shown to owners only (D-436). */
  readonly backupFailing: string | null;
}

/** What the real build shows until 6c wires real data in (design §3.1). */
export const PLACEHOLDER_STATE: ShellState = {
  ready: false,
  role: null,
  paused: false,
  runner: "idle",
  inboxCount: 0,
  canPause: false,
  backupFailing: null,
};

type KnownView = RouteEntry["name"];

/** The name each view goes by on screen. */
export const VIEW_LABELS: Readonly<Record<KnownView, string>> = {
  inbox: "Home",
  stalled: "Stopped",
  queue: "Projects",
  priority: "Priority",
  window: "Hours",
  status: "Health",
  driven: "Sessions",
  decisions: "Decisions",
  prompts: "Prompts",
  docs: "Notes",
  settings: "Settings",
  colors: "Colours",
  account: "Account",
  people: "People",
  audit: "History",
  host: "Server",
  login: "Sign in",
  setup: "Set up",
};

const VIEW_TIPS: Readonly<Record<KnownView, Text>> = {
  inbox: "Your start page: what needs you first, then usage, plans and a message box per project.",
  stalled: say`So your own chats don't sit idle: each ${kw("stalled", "stalled chat")} that waits for usage.`,
  queue: say`Shows what comes when: your ${kw("project", "projects")} ranked by you, worked from the top.`,
  priority: "So the right thing comes first: the order your projects are worked in, and what to do now.",
  window: "Keeps your day yours: set the hours in which AFClaude may start work.",
  status: "So you can rely on it: whether AFClaude itself is all right, and what to do if not.",
  driven: "So nothing happens unseen: every Claude chat AFClaude started, and what for.",
  decisions: say`So you are not asked twice: your ${kw("decision", "decisions")}, kept in your own words.`,
  prompts: "Lets you shape how Claude works: the texts AFClaude sends when it starts, which you can change.",
  docs: "To catch up: each project's goals, progress and what went wrong.",
  settings: "Makes it yours: settings for the whole install and each project, and who may get in.",
  colors: "So you know things at a glance: the colour of every project and meaning, and whose eyes they are checked for.",
  account: say`Keeps your sign-in safe: password, ${kw("passkey", "passkeys")}, ${kw("secondStep", "second step")} and signed-in devices.`,
  people: "So the right ones get in: who may use AFClaude, and what each may do.",
  audit: "So changes can be traced: every one made here, with who and when.",
  host: say`So your work survives this server: its ${kw("backup", "safety copies")}, and moving to another one.`,
  login: "Sign in to use the dashboard.",
  setup: "The first steps after installing.",
};

/** The main menu, and the phone's tab bar. */
const MAIN_PAGES = ["inbox", "queue", "stalled", "decisions", "docs", "settings"] as const;

/** The pages under Settings, most used first (D-075). Their routes stay their own. */
export const SETTINGS_PAGES: readonly KnownView[] = [
  "settings", "colors", "window", "status", "account", "people", "prompts", "driven", "host", "audit",
];

/** The pages about the whole install are the owner's: stopped chats (D-299), the hours, the budget and the
 * server (D-149, D-298). A manager also needs General, to let people into a project (D-192). The other
 * pages show each reader their own projects. This only keeps the menu honest: what a page holds is
 * decided by the server, per request (dashboard/routes.py: every endpoint declares its role, the default
 * is owner). */
const RESTRICTED: Partial<Record<ViewName, readonly Role[]>> = {
  stalled: ["owner"],
  window: ["owner"],
  status: ["owner"],
  prompts: ["owner"],
  host: ["owner"],
  settings: ["owner", "manager"],
  people: ["owner", "manager"],
};

/** Shown without the app's frame, so no menu leads to them. */
export const BARE_PAGES: readonly ViewName[] = ["login", "setup"];

export function mayOpen(role: Role | null, name: ViewName): boolean {
  const roles = RESTRICTED[name];
  return roles === undefined || (role !== null && roles.includes(role));
}

const PAGE_ICONS: Readonly<Record<(typeof MAIN_PAGES)[number], IconName>> = {
  inbox: "home",
  queue: "queue",
  stalled: "stuck",
  decisions: "rules",
  docs: "docs",
  settings: "settings",
};

/** What the pill's tooltip says, for its three looks and for who can press it. */
function automationNow(state: ShellState, canPause: boolean): string {
  if (state.runner === "problem") {
    if (state.paused) {
      return `Something is wrong, and AFClaude is paused.${canPause ? " Press to let it work again." : ""}`;
    }
    return `Something is wrong.${canPause ? " Press to pause AFClaude." : ""}`;
  }
  if (state.paused) return canPause ? "Paused. Press to let AFClaude work again." : "AFClaude is paused.";
  const doing = state.runner === "working" ? "Working right now." : "It may work, but isn't right now.";
  return canPause ? `${doing} Press to pause it.` : doing;
}

/** The bar's one state mark (D-454): a sliding switch for on and paused, red for a problem, which goes before
 * paused. Where it can't be pressed it has no knob. */
function Automation(props: { readonly state: ShellState; readonly onTogglePause: (() => void) | undefined }) {
  const { state } = props;
  const problem = state.runner === "problem";
  // without data whether it is paused isn't known, so there is nothing to press
  const canPause = state.ready && state.canPause;
  const look = problem
    ? { level: "error" as const, word: "Problem" as const, pill: "pill pill--problem" }
    : state.paused
      ? { level: "warn" as const, word: "Paused" as const, pill: "pill pill--paused" }
      : { level: "ok" as const, word: "On" as const, pill: "pill" };
  return h(Tooltip, {
    text: say`Your switch for AFClaude: on, it starts a ${kw("run", "run")} inside its hours when usage allows; paused, nothing new starts. ${
      automationNow(state, canPause)}`,
    control: canPause,
    className: "automation",
    children: canPause
      ? h(StateButton, { tone: look.level, word: look.word, paused: state.paused, className: look.pill,
        label: `${problem ? "Problem. " : ""}${state.paused ? "Resume" : "Pause"} AFClaude`,
        onClick: () => props.onTogglePause?.() })
      : h("span", { className: `${look.pill} pill--static` }, h("span", { className: "automation-label" }, look.word)),
  });
}

const NOT_READY = "This part of the dashboard is still being built. It will appear here once it is done.";
const PAGE_HEAD = "The page you are on. The menu takes you to the others.";

function empty(text: Text, words: string) {
  return note("p", text, { className: "empty" }, words);
}

interface LinkContext {
  readonly role: Role | null;
  readonly view: ViewName;
  readonly link: (name: KnownView) => { href: string; onClick: (event: MouseEvent) => void };
}

function TopBar(props: { readonly state: ShellState; readonly nav: LinkContext;
  readonly onTogglePause: (() => void) | undefined }) {
  const { state, nav } = props;
  return h("header", { className: "topbar" }, [
    h(Tooltip, {
      text: say`Uses the Claude usage you would leave unused: ${kw("afclaude", "AFClaude")} works on your projects while you are away. Here you watch and steer it.`,
      children: h("span", { className: "brand" }, [
        h("span", { className: "brand-mark" }, h(AppIcon, {})),
        h("span", { className: "brand-name" }, "AFClaude"),
      ]),
    }),
    state.ready || state.runner === "problem" ? h(Automation, { state, onTogglePause: props.onTogglePause }) : null,
    h("span", { className: "spacer" }),
    h(Tooltip, {
      text: `So you don't miss what needs you: questions, changes to confirm and replies. ${!state.ready ? "Not loaded yet."
        : state.inboxCount === 0 ? "Nothing is waiting." : `${state.inboxCount} waiting.`}`,
      control: true,
      className: "inbox-link",
      children: h("a", { className: "icon-button", "aria-label": `Inbox: ${state.inboxCount}`, ...nav.link("inbox") }, [
        h(Icon, { name: "inbox" }),
        state.inboxCount > 0 ? h("span", { className: "badge" }, String(state.inboxCount)) : null,
      ]),
    }),
    h(VerboseToggle, {}),
  ]);
}

/** Dark or light (D-443). themeBoot.ts has already shown the kept choice before this renders. */
function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(storedTheme);
  const dark = theme === "dark";
  return h(Tooltip, {
    text: `${dark ? "Dark mode is on. Press for light." : "Light mode is on. Press for dark."} This browser remembers it.`,
    control: true,
    className: "nav-item nav-item--theme",
    children: h("button", {
      type: "button",
      role: "switch",
      "aria-checked": dark ? "true" : "false",
      "aria-label": "Dark mode",
      className: "nav-link sw",
      onClick: () => {
        const next: Theme = dark ? "light" : "dark";
        recolor();
        chooseTheme(next);
        setTheme(next);
      },
    }, [
      h(SlideTrack, { level: theme, knob: dark ? "right" : "left" }),
      h("span", null, ["Dark", h("span", { className: "theme-more" }, " mode")]),
    ]),
  });
}

function Nav(props: { readonly nav: LinkContext }) {
  const { nav } = props;
  const inSettings = SETTINGS_PAGES.some((name) => name === nav.view);
  // Settings opens the first of its pages the reader may see
  const settings = SETTINGS_PAGES.find((name) => mayOpen(nav.role, name)) ?? "account";
  const pages = MAIN_PAGES.filter((name) => name === "settings" || mayOpen(nav.role, name));
  return h("nav", { className: "nav", "aria-label": "Pages" }, [...pages.map((name) => h(Tooltip, {
    key: name,
    text: VIEW_TIPS[name === "settings" ? settings : name],
    control: true,
    className: "nav-item",
    children: h("a", {
      className: "nav-link",
      // Settings stays marked while one of its pages is open
      "aria-current": nav.view === name ? "page"
        : (name === "settings" && inSettings) || (name === "queue" && nav.view === "priority") ? "true" : undefined,
      ...nav.link(name === "settings" ? settings : name),
    }, [h(Icon, { name: PAGE_ICONS[name] }), h("span", null, VIEW_LABELS[name])]),
  })), h(ThemeSwitch, { key: "theme" })]);
}

/** The pages under Settings, as a row of links on each of them. */
function SettingsNav(props: { readonly nav: LinkContext }) {
  const { nav } = props;
  const pages = SETTINGS_PAGES.filter((name) => mayOpen(nav.role, name));
  return h("nav", { className: "subnav", "aria-label": "Settings pages" }, pages.map((name) => h(Tooltip, {
    key: name,
    text: VIEW_TIPS[name],
    control: true,
    children: h("a", { className: "subnav-link", "aria-current": nav.view === name ? "page" : undefined,
      ...nav.link(name) }, name === "settings" ? "General" : VIEW_LABELS[name]),
  })));
}

function ViewOutlet(props: { readonly nav: LinkContext; readonly home: ComponentChildren;
  readonly account: ComponentChildren; readonly settings: ComponentChildren;
  readonly colors: ComponentChildren; readonly decisions: ComponentChildren; readonly notes: ComponentChildren;
  readonly projects: ComponentChildren; readonly hours: ComponentChildren; readonly stalled: ComponentChildren; readonly health: ComponentChildren;
  readonly prompts: ComponentChildren; readonly driven: ComponentChildren;
  readonly audit: ComponentChildren; readonly server: ComponentChildren;
  readonly people: ComponentChildren; readonly priority: ComponentChildren }) {
  const { view } = props.nav;
  const page = view === "account" ? props.account
    : !mayOpen(props.nav.role, view) ? undefined
    : view === "settings" ? props.settings : view === "colors" ? props.colors : view === "window" ? props.hours
    : view === "status" ? props.health
    : view === "prompts" ? props.prompts : view === "driven" ? props.driven
    : view === "audit" ? props.audit : view === "people" ? props.people : view === "host" ? props.server : undefined;
  if (page !== undefined) {
    return h("main", { className: "view", "data-view": view }, [
      around(PAGE_HEAD, h("h1", null, VIEW_LABELS.settings)),
      h(SettingsNav, { nav: props.nav }),
      page,
    ]);
  }
  if (view === "inbox" && props.home !== undefined) {
    return h("main", { className: "view view--home", "data-view": view }, props.home);
  }
  const records = view === "decisions" ? props.decisions : view === "docs" ? props.notes
    : view === "stalled" && mayOpen(props.nav.role, view) ? props.stalled : undefined;
  if (records !== undefined) {
    return h("main", { className: "view", "data-view": view }, [
      around(PAGE_HEAD, h("h1", null, VIEW_LABELS[view as KnownView])),
      records,
    ]);
  }
  if (view === "priority" && props.priority !== undefined) {
    return h("main", { className: "view", "data-view": view }, props.priority);
  }
  // Projects draws its own headings: each project's page is named after it
  if (view === "queue" && props.projects !== undefined) {
    return h("main", { className: "view view--projects", "data-view": view }, props.projects);
  }
  // a page the reader may not open reads like one that doesn't exist; no role yet: neither is said
  const allowed = mayOpen(props.nav.role, view);
  if (view === "not_found" || !allowed) {
    const unknown = !allowed && props.nav.role === null;
    return h("main", { className: "view", "data-view": unknown ? undefined : "not_found" },
      unknown ? empty("The page is fetching its data and shows nothing until that is here.", "Not loaded yet.")
        : empty("There is nothing at this address. Use the menu to get to a page.", "No such page."));
  }
  const inSettings = SETTINGS_PAGES.includes(view);
  // every other view is a placeholder route until 6c and phase 7 build it
  return h("main", { className: "view", "data-view": view }, [
    around(PAGE_HEAD, h("h1", null, VIEW_LABELS[inSettings ? "settings" : view])),
    inSettings ? h(SettingsNav, { nav: props.nav }) : null,
    empty(NOT_READY, "This page isn't ready yet."),
  ]);
}

export interface ShellProps {
  readonly env: NavigationEnv;
  readonly state?: ShellState;
  /** The Home view; without it Home is a placeholder too. */
  readonly home?: ComponentChildren;
  readonly account?: ComponentChildren;
  /** Projects: the list and each project's page. */
  readonly projects?: ComponentChildren;
  /** The order of the projects; it draws its own heading. */
  readonly priority?: ComponentChildren;
  /** Settings, General. */
  readonly settings?: ComponentChildren;
  /** Settings, Colours. */
  readonly colors?: ComponentChildren;
  readonly decisions?: ComponentChildren;
  readonly notes?: ComponentChildren;
  readonly hours?: ComponentChildren;
  readonly stalled?: ComponentChildren;
  readonly health?: ComponentChildren;
  readonly prompts?: ComponentChildren;
  readonly driven?: ComponentChildren;
  readonly audit?: ComponentChildren;
  /** Settings, People. */
  readonly people?: ComponentChildren;
  /** Settings, Server. */
  readonly server?: ComponentChildren;
  /** The pages shown without the app's frame: nobody is signed in on them. */
  readonly login?: ComponentChildren;
  readonly setup?: ComponentChildren;
  readonly onTogglePause?: () => void;
}

export function Shell(props: ShellProps) {
  const [router] = useState(() => new Router(props.env));
  const [view, setView] = useState<ViewName>(() => router.current());
  useEffect(() => router.subscribe(setView), [router]);
  const state = props.state ?? PLACEHOLDER_STATE;
  const nav: LinkContext = {
    role: state.role,
    view,
    link: (name) => {
      const route = ROUTES.find((entry) => entry.name === name);
      const path = route === undefined ? "/" : route.path;
      return {
        href: props.env.href === undefined ? path : props.env.href(path),
        onClick: (event: MouseEvent) => {
          // a modified or middle click opens the link the browser's way (new tab)
          if (event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          router.navigate(name);
        },
      };
    },
  };
  // BARE_PAGES: nobody is signed in there, so no menu and nothing of the install
  if (view === "login" || view === "setup") {
    return h("main", { className: "bare", "data-view": view }, [h("div", { className: "bare-help" }, h(VerboseToggle, {})),
      props[view] ?? empty(NOT_READY, "This page isn't ready yet.")]);
  }
  return h("div", { className: "shell" }, [
    state.backupFailing === null || state.role !== "owner" ? null
      : note("div", "A warning about your data. It stays until a copy works again.",
        { className: "banner banner--backup", role: "alert" }, [
        h(Tooltip, {
          text: say`Without a ${kw("backup", "safety copy")} a mistake can't be undone. The ${kw("hostChecks", "server checks")} show why it stopped.`,
          children: h("strong", null, "Backup is failing"),
        }),
        h("span", null, `No new safety copy for ${state.backupFailing}. Your data is only on this server until it works `
          + "again."),
      ]),
    h(TopBar, { state, nav, onTogglePause: props.onTogglePause }),
    h("div", { className: "frame" }, [h(Nav, { nav }),
      h(ViewOutlet, { nav, home: props.home, account: props.account, settings: props.settings, colors: props.colors,
        decisions: props.decisions, notes: props.notes, priority: props.priority, projects: props.projects,
        hours: props.hours, stalled: props.stalled, health: props.health,
        prompts: props.prompts, driven: props.driven, audit: props.audit, server: props.server, people: props.people })]),
  ]);
}
