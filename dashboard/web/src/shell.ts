// The app shell: the frame around every view (docs/phase6a_plan.md §3.8, design §3/§3.1): top bar
// (automation with its state, the postbox, "?"), navigation (a side list on a wide screen, a bottom tab
// bar on a phone; the less used pages are tiles on the Settings board, D-075/D-512; only the pages the
// reader's role may open, D-298/D-299) and the failed-backup banner above everything (D-350). A function of its props;
// real data is 6c's. Built with Preact's `h()` directly (no JSX/.tsx).
import { Fragment, h, type ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { AppIcon } from "./components/appIcon.ts";
import { Icon, type IconName } from "./components/icons.ts";
import { Postbox, type PostboxProps } from "./views/postbox.ts";
import { ThemeBulb } from "./components/themeBulb.ts";
import { StateButton } from "./components/stateButton.ts";
import { kw, say, type Text } from "./glossary.ts";
import { Tooltip, VerboseToggle } from "./components/tooltip.ts";
import { turnTheme } from "./themeTurn.ts";
import { ROUTES, Router, type NavigationEnv, type RouteEntry, type ViewName } from "./router.ts";
import { storedTheme, type Theme } from "./theme.ts";
import { around, note } from "./views/explain.ts";
import { SettingsBoard, type BoardData, type BoardPage, type TileName } from "./views/settingsBoard.ts";
import { PageHead, SettingsBack } from "./views/shapes.ts";
import type { Role } from "./views/types.ts";

export interface ShellState {
  /** The data is there. Until then the bar shows no values, so none can be mistaken for current ones. */
  readonly ready: boolean;
  /** The reader's highest role, known from the sign-in, before any page data; null = not known yet. */
  readonly role: Role | null;
  readonly paused: boolean;
  readonly runner: "working" | "idle" | "problem";
  /** The reader may pause and resume everything, which is what this switch does. A project's manager
   * pauses only that project (D-335), with a switch of its own there. */
  readonly canPause: boolean;
  /** How long ago the backup started failing ("2d"), or null. Shown to owners only (D-436). */
  readonly backupFailing: string | null;
  /** Why it says "Problem", or why the bar shows no values, in words for the switch's hint; left out: nothing
   * to add. */
  readonly why?: string;
}

/** What the real build shows until 6c wires real data in (design §3.1). */
export const PLACEHOLDER_STATE: ShellState = {
  ready: false,
  role: null,
  paused: false,
  runner: "idle",
  canPause: false,
  backupFailing: null,
};

type KnownView = RouteEntry["name"];

/** The name each view goes by on screen. */
export const VIEW_LABELS: Readonly<Record<KnownView, string>> = {
  inbox: "Home",
  queue: "Projects",
  priority: "Priority",
  chats: "Chats",
  decisions: "Decisions",
  settings: "Settings",
  general: "Config",
  window: "Hours",
  colors: "Personalisation",
  people: "People",
  signin: "Sign-in",
  account: "Account",
  prompts: "Prompts",
  host: "Server",
  audit: "History",
  login: "Sign in",
  setup: "Set up",
};

const VIEW_TIPS: Readonly<Record<KnownView, Text>> = {
  inbox: "Your start page: what needs you first, then usage, plans and a message box per project.",
  queue: "So you see how your projects stand: all of them at a glance, and into one.",
  priority: "So the right thing comes first: the order your projects are worked in, and what to do now.",
  chats: "So nothing is left lying: chats stopped at a limit to go on with, and the ones Claude is in.",
  decisions: say`To see and change what holds: each ${kw("decision", "decision")}, in your own words.`,
  settings: "Makes it yours: every setting of the install, and who may get in.",
  general: "So AFClaude works your way: how much it uses, when it works, your chats, sign-in and safety copies.",
  window: "Keeps your day yours: set the hours in which AFClaude may start work.",
  colors: "So you know things at a glance: the colour of every project and meaning, and whose eyes they are checked for.",
  people: "So the right ones get in: who may use AFClaude, and what each may do.",
  signin: "So only the right ones sign in: which ways are open, your provider, and what its groups get.",
  account: say`Keeps your sign-in safe: password, ${kw("passkey", "passkeys")}, second sign-in step and signed-in devices.`,
  prompts: "Lets you shape how Claude works: the texts AFClaude sends when it starts, which you can change.",
  host: "So your work survives: whether AFClaude is all right, its safety copies, and moving to another server.",
  audit: "So changes can be traced and taken back: every one made here, with who and when.",
  login: "Sign in to use the dashboard.",
  setup: "So AFClaude can start: the first steps after installing.",
};

/** A page's hint for this reader: managers and editors can't change the texts of Prompts, only what their own
 * projects fill into them (D-197). */
export const viewTip = (name: KnownView, role: Role | null): Text => name === "prompts"
  && (role === "manager" || role === "editor")
  ? "Lets you shape how Claude works: the texts AFClaude sends when it starts, with your projects' values."
  : VIEW_TIPS[name];

/** The main menu, and the phone's tab bar. */
const MAIN_PAGES = ["inbox", "queue", "priority", "chats", "decisions", "settings"] as const;

/** The pages behind the Settings board, in the order of their line on a wide screen. */
export const SETTINGS_PAGES: readonly KnownView[] = [
  "general", "window", "colors", "people", "account", "signin", "prompts", "host", "audit",
];

/** The board's tiles: what one looks at most first (D-075). */
const TILES: readonly TileName[] = ["window", "colors", "host", "people", "account", "signin", "audit", "prompts", "general"];

/** The pages about the whole install are the owner's: the hours, the budget and the server (D-149, D-298).
 * Config is among them; a manager lets people into a project on People (D-192). The other pages show each
 * reader their own projects, Prompts included (D-197). This only keeps the menu honest: what a page holds is decided by the server, per request
 * (dashboard/routes.py: every endpoint declares its role, the default is owner). */
const RESTRICTED: Partial<Record<ViewName, readonly Role[]>> = {
  window: ["owner"],
  // managers and editors see their own projects' values in the texts (D-197)
  prompts: ["owner", "manager", "editor"],
  host: ["owner"],
  general: ["owner"],
  people: ["owner", "manager"],
  signin: ["owner"],
};

/** Shown without the app's frame, so no menu leads to them. */
export const BARE_PAGES: readonly ViewName[] = ["login", "setup"];

export function mayOpen(role: Role | null, name: ViewName): boolean {
  const roles = RESTRICTED[name];
  return roles === undefined || (role !== null && roles.includes(role));
}

/** What someone signed in without a role has of the app (D-622): an empty Home, and the way to their own account,
 * which the server gives every signed-in person (routes.py: the "signed_in" endpoints). */
const NO_ROLE_PAGES: readonly ViewName[] = ["inbox", "settings", "account"];
export const NO_ROLE = "You're signed in. An owner has to give you access.";
const NO_ROLE_TIP = "So you know why this is empty: your account works, but it has no role yet, so it shows no project "
  + "and can't create anything. Once an owner has given you access, load this page again.";

/** The menu's and the page's rule: what the role allows, and without one only the pages above. */
const offered = (nav: { readonly role: Role | null; readonly noRole: boolean }, name: ViewName): boolean =>
  mayOpen(nav.role, name) && (!nav.noRole || NO_ROLE_PAGES.includes(name));

/** The stopped part of Chats is the owner's alone (D-299); everyone has the running chats of their projects. */
export const mayStopped = (role: Role | null): boolean => role === "owner";

const PAGE_ICONS: Readonly<Record<(typeof MAIN_PAGES)[number], IconName>> = {
  inbox: "home",
  queue: "queue",
  priority: "order",
  chats: "chat",
  decisions: "rules",
  settings: "settings",
};

/** What the pill's tooltip says, for its three looks and for who can press it. */
function automationNow(state: ShellState, canPause: boolean): string {
  if (state.why !== undefined) {
    const press = !canPause ? "" : state.paused ? " Press to let it work again." : " Press to pause AFClaude.";
    return `${state.why}${state.paused ? " AFClaude is paused." : ""}${press}`;
  }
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
      ? h(StateButton, { tone: look.level, word: look.word, className: look.pill,
        label: `${problem ? "Problem. " : ""}${state.paused ? "Resume" : "Pause"} AFClaude`,
        onClick: () => props.onTogglePause?.() })
      : h("span", { className: `${look.pill} pill--static` }, h("span", { className: "automation-label" }, look.word)),
  });
}

const NOT_READY = "This part of the dashboard is still being built. It will appear here once it is done.";

function empty(text: Text, words: string) {
  return note("p", text, { className: "empty" }, words);
}

interface LinkContext {
  readonly role: Role | null;
  /** Signed in, and no role (D-622): not the same as a role that isn't read yet. */
  readonly noRole: boolean;
  readonly view: ViewName;
  readonly link: (name: KnownView) => { href: string; onClick: (event: MouseEvent) => void };
}

const UNBUILT = "Pausing and resuming from here isn't built yet. Nothing was changed.";

function TopBar(props: { readonly state: ShellState; readonly nav: LinkContext;
  readonly onTogglePause: (() => void) | undefined; readonly postbox: PostboxProps | undefined }) {
  const { state, nav } = props;
  // until phase 7 writes the pause, a press says so (docs/phase6c_plan.md §0); pressed again, the words go
  const [unbuilt, setUnbuilt] = useState(false);
  const toggle = props.onTogglePause ?? (() => setUnbuilt((shown) => !shown));
  const bar = h("header", { className: "topbar" }, [
    h(Tooltip, {
      text: say`So you can watch and steer what ${kw("afclaude", "AFClaude")} does for you.`,
      children: h("span", { className: "brand" }, [
        h("span", { className: "brand-mark" }, h(AppIcon, {})),
        h("span", { className: "brand-name" }, "AFClaude"),
      ]),
    }),
    state.ready || state.runner === "problem" ? h(Automation, { state, onTogglePause: toggle }) : null,
    h("span", { className: "spacer" }),
    nav.noRole ? null : h(Postbox, { postbox: props.postbox }),
    h(VerboseToggle, {}),
  ]);
  return h(Fragment, null, [bar, unbuilt ? around("So you don't take the press for done: AFClaude goes on as before.",
    h("p", { className: "unbuilt", role: "status" }, UNBUILT)) : null]);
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
        turnTheme(next);
        setTheme(next);
      },
    }, [
      h(ThemeBulb, { theme }),
      h("span", null, ["Dark", h("span", { className: "theme-more" }, " mode")]),
    ]),
  });
}

function Nav(props: { readonly nav: LinkContext }) {
  const { nav } = props;
  const inSettings = SETTINGS_PAGES.some((name) => name === nav.view);
  const pages = MAIN_PAGES.filter((name) => offered(nav, name));
  return h("nav", { className: "nav", "aria-label": "Pages" }, [...pages.map((name) => h(Tooltip, {
    key: name,
    text: viewTip(name, nav.role),
    control: true,
    className: "nav-item",
    children: h("a", {
      className: "nav-link",
      // Settings stays marked while one of its pages is open
      "aria-current": nav.view === name ? "page" : name === "settings" && inSettings ? "true" : undefined,
      ...nav.link(name),
    }, [h(Icon, { name: PAGE_ICONS[name] }), h("span", null, VIEW_LABELS[name])]),
  })), h(ThemeSwitch, { key: "theme" })]);
}

/** The names of the pages behind the board, in one line above the open one (wide screens; a phone has
 * "‹ Settings" beside the heading instead). */
function SettingsNav(props: { readonly nav: LinkContext }) {
  const { nav } = props;
  const pages = SETTINGS_PAGES.filter((name) => offered(nav, name));
  return h("nav", { className: "subnav", "aria-label": "Settings pages", "data-one": "true" }, pages.map((name) => h(Tooltip, {
    key: name,
    text: viewTip(name, nav.role),
    control: true,
    children: h("a", { className: "subnav-link flow", "aria-current": nav.view === name ? "page" : undefined,
      ...nav.link(name) }, VIEW_LABELS[name]),
  })));
}

/** What the views of the frame show; absent ones are placeholders. */
type Views = Omit<ShellProps, "env" | "state" | "login" | "setup" | "onTogglePause" | "postbox">;

function pageOf(view: ViewName, role: Role | null, views: Views): ComponentChildren {
  switch (view) {
    case "general": return views.settings;
    case "window": return views.hours;
    case "colors": return views.colors;
    case "people": return views.people;
    case "signin": return views.signin;
    case "account": return views.account;
    case "prompts": return views.prompts;
    case "audit": return views.audit;
    case "decisions": return views.decisions;
    case "host": return views.server;
    // until one page does both: stopped over running
    case "chats": {
      const stopped = mayStopped(role) ? views.stalled : undefined;
      return views.chats ?? (stopped === undefined ? views.driven
        : [h("div", { key: "stopped" }, stopped), h("div", { key: "running" }, views.driven)]);
    }
    default: return undefined;
  }
}

function ViewOutlet(props: { readonly nav: LinkContext; readonly views: Views }) {
  const { nav, views } = props;
  const { view } = nav;
  // a page the reader may not open reads like one that doesn't exist; no role yet: neither is said
  const allowed = offered(nav, view);
  if (view === "not_found" || !allowed) {
    const unknown = !allowed && nav.role === null && !nav.noRole;
    return h("main", { className: "view", "data-view": unknown ? undefined : "not_found" },
      unknown ? empty("", "Not loaded yet.")
        : empty("", "No such page."));
  }
  const placeholder = () => empty(NOT_READY, "This page isn't ready yet.");
  if (view === "inbox" && nav.noRole) {
    return h("main", { className: "view", "data-view": view }, [
      h(PageHead, { title: VIEW_LABELS.inbox, fallback: true }), empty(NO_ROLE_TIP, NO_ROLE)]);
  }
  if (view === "inbox") {
    return views.home === undefined ? h("main", { className: "view", "data-view": view }, [
      h(PageHead, { title: VIEW_LABELS.inbox, fallback: true }), placeholder()])
      : h("main", { className: "view view--home", "data-view": view }, views.home);
  }
  // Projects and Priority draw their own headings
  if (view === "priority" && views.priority !== undefined) {
    return h("main", { className: "view", "data-view": view }, views.priority);
  }
  if (view === "queue" && views.projects !== undefined) {
    return h("main", { className: "view view--projects", "data-view": view }, views.projects);
  }
  if (view === "settings") {
    const tiles = TILES.filter((name) => offered(nav, name)).map((name) => ({ name, label: VIEW_LABELS[name],
      tip: viewTip(name, nav.role), link: nav.link(name) }));
    return h("main", { className: "view", "data-view": view },
      views.boardPage?.(tiles) ?? h(SettingsBoard, { pages: tiles, data: views.board ?? {} }));
  }
  // every other view shows what it was given, under a plain heading until it draws its own (PageHead);
  // without it, a placeholder until 6c and phase 7 build it
  const under = SETTINGS_PAGES.some((name) => name === view);
  const known = view as KnownView;
  return h("main", { className: under ? "view view--setting" : "view", "data-view": view }, [
    under ? h(SettingsNav, { nav }) : null,
    h(SettingsBack.Provider, { value: under ? nav.link("settings") : null, children: [
      h(PageHead, { title: VIEW_LABELS[known], fallback: true }),
      pageOf(view, nav.role, views) ?? placeholder(),
    ] }),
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
  /** Settings, Personalisation. */
  readonly colors?: ComponentChildren;
  /** What the tiles of the Settings board show. */
  readonly board?: BoardData;
  /** Instead of it: the board drawn by what reads its data (data/settings.ts). */
  readonly boardPage?: (pages: readonly BoardPage[]) => ComponentChildren;
  /** Chats in one; without it the stopped and the running ones below each other. */
  readonly chats?: ComponentChildren;
  readonly decisions?: ComponentChildren;
  readonly hours?: ComponentChildren;
  readonly stalled?: ComponentChildren;
  readonly prompts?: ComponentChildren;
  readonly driven?: ComponentChildren;
  readonly audit?: ComponentChildren;
  /** Settings, People. */
  readonly people?: ComponentChildren;
  readonly signin?: ComponentChildren;
  /** Settings, Server. */
  readonly server?: ComponentChildren;
  /** The pages shown without the app's frame: nobody is signed in on them. */
  readonly login?: ComponentChildren;
  readonly setup?: ComponentChildren;
  readonly onTogglePause?: () => void;
  /** What the postbox holds; without it, it says it isn't built yet. */
  readonly postbox?: PostboxProps;
  /** Signed in without a role (D-622): an empty Home, the own account, and no postbox. */
  readonly noRole?: boolean;
}

export function Shell(props: ShellProps) {
  const [router] = useState(() => new Router(props.env));
  const [view, setView] = useState<ViewName>(() => router.current());
  useEffect(() => router.subscribe(setView), [router]);
  const state = props.state ?? PLACEHOLDER_STATE;
  const nav: LinkContext = {
    role: state.role,
    noRole: props.noRole === true,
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
          text: "Without a safety copy a mistake can't be undone. The server checks show why it stopped.",
          children: h("strong", null, "Safety copy is failing"),
        }),
        h("span", null, `No new safety copy for ${state.backupFailing}. Your data is only on this server until it works `
          + "again."),
      ]),
    h(TopBar, { state, nav, onTogglePause: props.onTogglePause, postbox: props.postbox }),
    h("div", { className: "frame" }, [h(Nav, { nav }),
      h(ViewOutlet, { nav, views: props })]),
  ]);
}
