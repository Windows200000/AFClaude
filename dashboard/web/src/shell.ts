// The app shell: the frame around every view (docs/phase6a_plan.md §3.8, design §3/§3.1): top bar
// (automation, runner dot, tonight's window, expected week end, inbox badge, "?"), navigation
// (a side list on a wide screen, a bottom tab bar on a phone) and the failed-backup banner above
// everything (D-350). A function of its props; real data is 6c's. Built with Preact's `h()`
// directly (no JSX/.tsx).
import { h, type ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import { Icon, type IconName } from "./components/icons.ts";
import { Tooltip, VerboseToggle } from "./components/tooltip.ts";
import { ROUTES, Router, type NavigationEnv, type RouteEntry, type ViewName } from "./router.ts";
import { statusClass, type StatusLevel } from "./theme.ts";
import type { TopBarData } from "./views/types.ts";

export interface ShellState extends TopBarData {
  /** The data is there. Until then the bar shows no values, so none can be mistaken for current ones. */
  readonly ready: boolean;
  readonly paused: boolean;
  readonly runner: "working" | "idle" | "problem";
  readonly inboxCount: number;
  /** The reader may pause and resume (D-335: not a viewer). */
  readonly canPause: boolean;
  /** How long ago the backup started failing ("2d"), or null. */
  readonly backupFailing: string | null;
}

/** What the real build shows until 6c wires real data in (design §3.1). */
export const PLACEHOLDER_STATE: ShellState = {
  ready: false,
  paused: false,
  runner: "idle",
  window: null,
  weekEnd: null,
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
};

const VIEW_ICONS: Readonly<Record<KnownView, IconName>> = {
  inbox: "home",
  stalled: "stuck",
  queue: "queue",
  window: "schedule",
  status: "status",
  driven: "sessions",
  decisions: "rules",
  prompts: "prompts",
  docs: "docs",
  settings: "settings",
  account: "account",
  audit: "history",
  host: "server",
};

/** The phone's tab bar; every other view sits behind "More". */
const TABS: ReadonlySet<KnownView> = new Set<KnownView>(["inbox", "queue", "window", "status"]);

const RUNNER: Readonly<Record<ShellState["runner"], { level: StatusLevel; label: string; short: string }>> = {
  working: { level: "ok", label: "working", short: "Working right now." },
  idle: { level: "info", label: "idle", short: "Not working right now." },
  problem: { level: "error", label: "problem", short: "Something is wrong." },
};

function Stat(props: { readonly caption: string; readonly value: ComponentChildren; readonly short: string;
  readonly verbose: string; readonly className: string }) {
  return h(Tooltip, {
    short: props.short,
    verbose: props.verbose,
    className: `stat ${props.className}`,
    children: [
      h("span", { className: "stat-caption" }, props.caption),
      h("span", { className: "stat-value" }, props.value),
    ],
  });
}

function Automation(props: { readonly state: ShellState; readonly onTogglePause: (() => void) | undefined }) {
  const { state } = props;
  const inner = [
    h("span", { className: `dot ${statusClass(state.paused ? "warn" : "ok")}` }),
    h("span", { className: "automation-label" }, state.paused ? "Paused" : "On"),
    state.canPause ? h(Icon, { name: state.paused ? "play" : "pause" }) : null,
  ];
  const short = state.paused
    ? (state.canPause ? "Paused. Press to let AFClaude work again." : "AFClaude is paused.")
    : (state.canPause ? "AFClaude may work. Press to pause it." : "AFClaude is allowed to work.");
  const verbose = state.paused
    ? "Nothing new starts while paused. A session that is already running finishes its current step."
    : "AFClaude starts work by itself inside its hours, as long as usage allows it. Pausing stops new starts.";
  return h(Tooltip, {
    short,
    verbose,
    control: state.canPause,
    className: "automation",
    children: state.canPause
      ? h("button", {
        type: "button",
        className: state.paused ? "pill pill--paused" : "pill",
        "aria-label": state.paused ? "Resume AFClaude" : "Pause AFClaude",
        onClick: () => props.onTogglePause?.(),
      }, inner)
      : h("span", { className: state.paused ? "pill pill--paused pill--static" : "pill pill--static" }, inner),
  });
}

interface LinkContext {
  readonly view: ViewName;
  readonly link: (name: KnownView) => { href: string; onClick: (event: MouseEvent) => void };
}

function TopBar(props: { readonly state: ShellState; readonly nav: LinkContext;
  readonly onTogglePause: (() => void) | undefined }) {
  const { state, nav } = props;
  const runner = RUNNER[state.runner];
  const hours = state.window;
  return h("header", { className: "topbar" }, [
    h(Tooltip, {
      short: runner.short,
      verbose: "Green: a session is working. Blue: nothing is running, the next start comes by itself. "
        + "Red: a problem needs a look.",
      className: "brand",
      children: [
        h("span", { className: "brand-mark" }, "AF"),
        state.ready || state.runner === "problem"
          ? h("span", { className: `dot dot--runner ${statusClass(runner.level)}`, "aria-label": runner.label }) : null,
        h("span", { className: "brand-name" }, "AFClaude"),
      ],
    }),
    state.ready ? h(Automation, { state, onTogglePause: props.onTogglePause }) : null,
    h("div", { className: "topbar-stats" }, !state.ready ? [] : [
      h(Stat, {
        caption: "Tonight",
        value: hours === null ? "off" : [
          `${hours.from}–${hours.to}`,
          h("span", { className: "stat-extra" }, ` · ${hours.runs}×5h`),
        ],
        short: hours === null ? "No work tonight."
          : `AFClaude works from ${hours.from}:00 to ${hours.to}:00 tonight: ${hours.runs} sessions of 5 hours.`,
        verbose: "Claude's usage comes in 5-hour sessions. These are the ones AFClaude may use tonight; you set the "
          + "hours for each weekday.",
        className: "stat--hours",
      }),
      h(Stat, {
        caption: "Week end",
        value: state.weekEnd === null ? "–" : `~${state.weekEnd}%`,
        short: "Expected weekly usage when the week resets.",
        verbose: "An estimate from your use so far this week and earlier weeks, including AFClaude's own work. "
          + "AFClaude holds back so that you don't run out.",
        className: "stat--week",
      }),
    ]),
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

function Nav(props: { readonly nav: LinkContext }) {
  const { nav } = props;
  const [more, setMore] = useState(false);
  useEffect(() => setMore(false), [nav.view]);
  const entry = (route: RouteEntry) => h(Tooltip, {
    key: route.name,
    short: VIEW_TIPS[route.name],
    control: true,
    className: TABS.has(route.name) ? "nav-item" : "nav-item nav-item--more",
    children: h("a", {
      className: "nav-link",
      "aria-current": nav.view === route.name ? "page" : undefined,
      ...nav.link(route.name),
    }, [h(Icon, { name: VIEW_ICONS[route.name] }), h("span", null, VIEW_LABELS[route.name])]),
  });
  const moreActive = nav.view !== "not_found" && !TABS.has(nav.view);
  return h("nav", { className: more ? "nav nav--open" : "nav", "aria-label": "Pages" }, [
    ...ROUTES.map(entry),
    h(Tooltip, {
      short: "All other pages",
      control: true,
      className: "nav-item nav-more-button",
      children: h("button", {
        type: "button",
        className: "nav-link",
        "aria-expanded": more ? "true" : "false",
        "data-active": moreActive ? "true" : undefined,
        onClick: () => setMore((value) => !value),
      }, [h(Icon, { name: "more" }), h("span", null, "More")]),
    }),
  ]);
}

function ViewOutlet(props: { readonly view: ViewName; readonly home: ComponentChildren }) {
  const { view } = props;
  if (view === "inbox" && props.home !== undefined) {
    return h("main", { className: "view view--home", "data-view": view }, props.home);
  }
  if (view === "not_found") {
    return h("main", { className: "view", "data-view": view }, h("p", { className: "empty" }, "No such page."));
  }
  // every other view is a placeholder route until 6c and phase 7 build it
  return h("main", { className: "view", "data-view": view }, [
    h("h1", null, VIEW_LABELS[view]),
    h("p", { className: "empty" }, "This page isn't ready yet."),
  ]);
}

export interface ShellProps {
  readonly env: NavigationEnv;
  readonly state?: ShellState;
  /** The Home view; without it Home is a placeholder too. */
  readonly home?: ComponentChildren;
  readonly onTogglePause?: () => void;
}

export function Shell(props: ShellProps) {
  const [router] = useState(() => new Router(props.env));
  const [view, setView] = useState<ViewName>(() => router.current());
  useEffect(() => router.subscribe(setView), [router]);
  const state = props.state ?? PLACEHOLDER_STATE;
  const nav: LinkContext = {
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
  return h("div", { className: "shell" }, [
    state.backupFailing === null ? null : h("div", { className: "banner banner--backup", role: "alert" }, [
      h("strong", null, "Backup is failing"),
      h("span", null, `No new safety copy for ${state.backupFailing}. Your data is only on this server until it works `
        + "again."),
    ]),
    h(TopBar, { state, nav, onTogglePause: props.onTogglePause }),
    h("div", { className: "frame" }, [h(Nav, { nav }), h(ViewOutlet, { view, home: props.home })]),
  ]);
}
