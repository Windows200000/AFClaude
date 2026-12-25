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
import { Tooltip, VerboseToggle } from "./components/tooltip.ts";
import { recolor } from "./motion.ts";
import { ROUTES, Router, type NavigationEnv, type RouteEntry, type ViewName } from "./router.ts";
import { chooseTheme, storedTheme, type Theme } from "./theme.ts";
import { around, note, tip, type Tip } from "./views/explain.ts";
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
  window: "Hours",
  status: "Health",
  driven: "Sessions",
  decisions: "Decisions",
  prompts: "Prompts",
  docs: "Notes",
  settings: "Settings",
  account: "Account",
  audit: "History",
  host: "Server",
  login: "Sign in",
  setup: "Set up",
};

const VIEW_TIPS: Readonly<Record<KnownView, string>> = {
  inbox: "What needs you, usage and your projects",
  stalled: "Chats that stopped at a usage limit",
  queue: "Projects and their tasks, in order",
  window: "The hours AFClaude may work",
  status: "Whether everything is running",
  driven: "Every session AFClaude has started",
  decisions: "What you have decided",
  prompts: "The instructions AFClaude gives Claude",
  docs: "Goals, progress and alerts",
  settings: "Settings and people",
  account: "Your sign-in",
  audit: "Who changed what",
  host: "Checks of the server it runs on",
  login: "Sign in",
  setup: "Set up",
};

/** What the "?" switch shows instead. */
const VIEW_MORE: Readonly<Record<KnownView, string>> = {
  inbox: "The start page: open questions first, then usage, plans, and a message box per project.",
  stalled: "Chats that hit a usage limit and wait. They can be picked up again once there is usage.",
  queue: "The projects ranked by you, each with its tasks. AFClaude works them from the top.",
  window: "Set the hours of each day in which AFClaude may start work.",
  status: "Shows whether the parts that start and watch the work are all running.",
  driven: "A list of the Claude sessions AFClaude started, with what each was for.",
  decisions: "Your decisions, kept in your own words. AFClaude follows them and asks before changing one.",
  prompts: "The texts AFClaude sends to Claude when it starts work. You can change them.",
  docs: "The notes of each project: what it aims for, how far it is, and what went wrong.",
  settings: "Settings for the whole install and for each project, and who may get in.",
  account: "Your password, passkeys, second step and the devices signed in.",
  audit: "Every change made here, with who made it and when.",
  host: "Disk, memory and services of the server, checked every hour.",
  login: "Sign in to use the dashboard.",
  setup: "The first steps after installing.",
};

/** The main menu, and the phone's tab bar. */
const MAIN_PAGES = ["inbox", "queue", "stalled", "decisions", "docs", "settings"] as const;

/** The pages under Settings, most used first (D-075). Their routes stay their own. */
export const SETTINGS_PAGES: readonly KnownView[] = [
  "settings", "window", "status", "account", "prompts", "driven", "host", "audit",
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
  host: ["owner"],
  settings: ["owner", "manager"],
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
function automationShort(state: ShellState, canPause: boolean): string {
  if (state.runner === "problem") {
    if (state.paused) {
      return `Something is wrong, and AFClaude is paused.${canPause ? " Press to let it work again." : ""}`;
    }
    return `Something is wrong.${canPause ? " Press to pause AFClaude." : ""}`;
  }
  if (state.paused) return canPause ? "Paused. Press to let AFClaude work again." : "AFClaude is paused.";
  const doing = state.runner === "working" ? "Working right now." : "AFClaude may work; it isn't right now.";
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
    ? { level: "error" as const, word: "Problem", pill: "pill pill--problem" }
    : state.paused
      ? { level: "warn" as const, word: "Paused", pill: "pill pill--paused" }
      : { level: "ok" as const, word: "On", pill: "pill" };
  return h(Tooltip, {
    short: automationShort(state, canPause),
    verbose: "Green: AFClaude starts work by itself inside its hours, as long as usage allows it. Amber: paused, so "
      + "nothing new starts; a session already running finishes its current step. Red: a problem needs a look.",
    control: canPause,
    className: "automation",
    children: canPause
      ? h("button", {
        type: "button",
        className: `${look.pill} sw`,
        "aria-label": `${problem ? "Problem. " : ""}${state.paused ? "Resume" : "Pause"} AFClaude`,
        onClick: () => props.onTogglePause?.(),
      }, h(SlideTrack, { level: look.level, knob: state.paused ? "left" : "right", word: look.word,
        icon: state.paused ? "play" : "pause" }))
      : h("span", { className: `${look.pill} pill--static` }, h("span", { className: "automation-label" }, look.word)),
  });
}

const NOT_READY = tip("This part of the dashboard is still being built.", "It will appear here once it is done.");
const PAGE_HEAD = tip("The page you are on.", "The menu takes you to the others.");

function empty(text: Tip, words: string) {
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
      short: "AFClaude: Claude works on your projects while you are away.",
      verbose: "It starts Claude sessions on your projects when your usage allows it, and this page is where you "
        + "watch and steer them.",
      children: h("span", { className: "brand" }, [
        h("span", { className: "brand-mark" }, h(AppIcon, {})),
        h("span", { className: "brand-name" }, "AFClaude"),
      ]),
    }),
    state.ready || state.runner === "problem" ? h(Automation, { state, onTogglePause: props.onTogglePause }) : null,
    h("span", { className: "spacer" }),
    h(Tooltip, {
      short: !state.ready ? "Not loaded yet."
        : state.inboxCount === 0 ? "Nothing is waiting for you." : `${state.inboxCount} waiting for you.`,
      verbose: "Questions, decisions to confirm and replies that need your answer. Notices are not counted.",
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
    short: dark ? "Dark mode is on. Press for light." : "Light mode is on. Press for dark.",
    verbose: "Switches the look of the dashboard. This browser remembers the choice.",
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
    short: VIEW_TIPS[name === "settings" ? settings : name],
    verbose: VIEW_MORE[name === "settings" ? settings : name],
    control: true,
    className: "nav-item",
    children: h("a", {
      className: "nav-link",
      // Settings stays marked while one of its pages is open
      "aria-current": nav.view === name ? "page" : name === "settings" && inSettings ? "true" : undefined,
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
    short: VIEW_TIPS[name],
    verbose: VIEW_MORE[name],
    control: true,
    children: h("a", { className: "subnav-link", "aria-current": nav.view === name ? "page" : undefined,
      ...nav.link(name) }, name === "settings" ? "General" : VIEW_LABELS[name]),
  })));
}

function ViewOutlet(props: { readonly nav: LinkContext; readonly home: ComponentChildren;
  readonly account: ComponentChildren; readonly settings: ComponentChildren }) {
  const { view } = props.nav;
  const page = view === "account" ? props.account
    : view === "settings" && mayOpen(props.nav.role, view) ? props.settings : undefined;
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
  // a page the reader may not open reads like one that doesn't exist; no role yet: neither is said
  const allowed = mayOpen(props.nav.role, view);
  if (view === "not_found" || !allowed) {
    const unknown = !allowed && props.nav.role === null;
    return h("main", { className: "view", "data-view": unknown ? undefined : "not_found" },
      unknown ? empty(tip("The page is fetching its data.", "It shows nothing until that is here."), "Not loaded yet.")
        : empty(tip("There is nothing at this address.", "Use the menu to get to a page."), "No such page."));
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
  /** Settings, General. */
  readonly settings?: ComponentChildren;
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
      : note("div", tip("A warning about the daily safety copy.", "It stays until a copy works again."),
        { className: "banner banner--backup", role: "alert" }, [
        h(Tooltip, {
          short: "No new safety copy.",
          verbose: "A copy of AFClaude's data is normally made every day. The server checks show why it stopped.",
          children: h("strong", null, "Backup is failing"),
        }),
        h("span", null, `No new safety copy for ${state.backupFailing}. Your data is only on this server until it works `
          + "again."),
      ]),
    h(TopBar, { state, nav, onTogglePause: props.onTogglePause }),
    h("div", { className: "frame" }, [h(Nav, { nav }),
      h(ViewOutlet, { nav, home: props.home, account: props.account, settings: props.settings })]),
  ]);
}
