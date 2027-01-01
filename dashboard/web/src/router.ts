// The typed route table over `history` (docs/phase6a_plan.md §3.8): the F-views (design
// docs/dashboard_design/02_users_roles_and_access.md §2,
// docs/dashboard_design/03_main_flows.md F1-F13; F14 is embedded in F1, not its own route) as a fixed list,
// plus the sign-in and setup pages.
// No router package.

export type ViewName =
  | "inbox"       // F1 (home)
  | "chats"       // F2 and F6: stopped chats and those Claude is in
  | "queue" | "priority"       // F3
  | "window"      // F4
  | "decisions"   // F7
  | "prompts"     // F8
  | "settings"    // F10, the board of its pages
  | "general"     // F10, the settings themselves
  | "colors"      // Settings, Personalisation (D-511, D-611)
  | "signin"      // Settings, Sign-in (D-622)
  | "account"     // F11
  | "people"      // F10, who may get in and do what
  | "audit"       // F12
  | "host"        // F13 and F5: the server and its health
  | "login"       // sign-in, outside the app's frame
  | "setup"       // the page a setup link opens, outside the frame too
  | "not_found";

type KnownView = Exclude<ViewName, "not_found">;

export interface RouteEntry {
  readonly name: KnownView;
  readonly path: string;
}

export const ROUTES: readonly RouteEntry[] = [
  { name: "inbox", path: "/" },
  { name: "chats", path: "/chats" },
  { name: "queue", path: "/queue" },
  { name: "priority", path: "/priority" },
  { name: "window", path: "/window" },
  { name: "decisions", path: "/decisions" },
  { name: "prompts", path: "/prompts" },
  { name: "settings", path: "/settings" },
  { name: "general", path: "/settings/config" },
  { name: "colors", path: "/settings/colours" },
  { name: "signin", path: "/settings/sign-in" },
  { name: "account", path: "/account" },
  { name: "people", path: "/people" },
  { name: "audit", path: "/audit" },
  { name: "host", path: "/host" },
  { name: "login", path: "/login" },
  { name: "setup", path: "/setup" },
];

const BY_PATH: ReadonlyMap<string, KnownView> = new Map(ROUTES.map((route) => [route.path, route.name]));
const BY_NAME: ReadonlyMap<KnownView, string> = new Map(ROUTES.map((route) => [route.name, route.path]));

/** The addresses of pages that became part of another one (16_pages.md): old links and bookmarks lead on. */
export const MOVED: Readonly<Record<string, string>> = {
  "/stalled": "/chats", "/driven": "/chats", "/status": "/host", "/docs": "/", "/colours": "/settings/colours",
  "/settings/general": "/settings/config",
};

/** A project's own page hangs under the projects' address ("/queue/<id>"), its opened decisions under the
 * decisions' ("/decisions/<id>"). */
export function resolve(pathname: string): ViewName {
  if (pathname.startsWith("/queue/")) return "queue";
  if (pathname.startsWith("/decisions/")) return "decisions";
  if (pathname === "/host/computer") return "host";   // the guide under the Server page
  return BY_PATH.get(MOVED[pathname] ?? pathname) ?? "not_found";
}

export function href(name: KnownView): string {
  const path = BY_NAME.get(name);
  if (path === undefined) {
    throw new Error(`no route named ${name}`);
  }
  return path;
}

/** The parts of `window.history`/`window.location` the router needs, injected so tests never
 * touch a real DOM (there isn't one under node:test). */
/** Where the provider sends the browser back after a step-up: a page of its own, outside the app's routes. */
export const STEP_UP_DONE_PATH = "/auth/done";

export interface NavigationEnv {
  pathname(): string;
  pushState(path: string): void;
  replaceState(path: string): void;
  onPopState(listener: () => void): () => void;
  /** What a link to `path` carries in its href; absent: the path itself. */
  href?(path: string): string;
  /** The address's fragment ("" if none), taken off the address bar as it is read. */
  takeFragment?(): string;
  /** Only the fragment changed: a link was put into the open page. */
  onFragment?(listener: () => void): () => void;
  /** The `error` code the address carries ("" if none), taken off the address bar as it is read. */
  takeError?(): string;
  /** Goes to another site (the sign-in provider). */
  leave?(url: string): void;
}

export function browserEnv(): NavigationEnv {
  return {
    pathname: () => window.location.pathname,
    pushState: (path) => window.history.pushState(null, "", path),
    replaceState: (path) => window.history.replaceState(null, "", path),
    onPopState: (listener) => {
      window.addEventListener("popstate", listener);
      return () => window.removeEventListener("popstate", listener);
    },
    takeFragment: () => {
      const fragment = window.location.hash.slice(1);
      if (fragment !== "") window.history.replaceState(null, "", window.location.pathname);
      return fragment;
    },
    onFragment: (listener) => {
      window.addEventListener("hashchange", listener);
      return () => window.removeEventListener("hashchange", listener);
    },
    takeError: () => {
      const code = new URLSearchParams(window.location.search).get("error") ?? "";
      if (code !== "") window.history.replaceState(null, "", window.location.pathname);
      return code;
    },
    leave: (url) => window.location.assign(url),
  };
}

export class Router {
  private readonly env: NavigationEnv;
  private readonly listeners: Set<(view: ViewName) => void>;
  private unsubscribePop: (() => void) | null;

  constructor(env: NavigationEnv) {
    this.env = env;
    this.listeners = new Set();
    this.unsubscribePop = null;
  }

  current(): ViewName {
    // an old address is put right in the address bar too
    const moved = MOVED[this.env.pathname()];
    if (moved !== undefined) this.env.replaceState(moved);
    return resolve(this.env.pathname());
  }

  navigate(name: KnownView, options?: { readonly replace?: boolean }): void {
    const path = href(name);
    if (options?.replace === true) {
      this.env.replaceState(path);
    } else {
      this.env.pushState(path);
    }
    this.emit();
  }

  /** Returns an unsubscribe function. The first subscriber wires up the browser's own
   * back/forward navigation (popstate); the last one unsubscribing never un-wires it, since a
   * second subscriber later would otherwise miss it -- it is removed by GC with the env. */
  subscribe(listener: (view: ViewName) => void): () => void {
    this.listeners.add(listener);
    if (this.unsubscribePop === null) {
      this.unsubscribePop = this.env.onPopState(() => this.emit());
    }
    return () => {
      this.listeners.delete(listener);
    };
  }

  private emit(): void {
    const view = this.current();
    for (const listener of this.listeners) {
      listener(view);
    }
  }
}

/** An env whose moves are heard, also the shell's own, and which can be moved from outside the shell. */
export interface GoingEnv extends NavigationEnv {
  /** Goes to a page from outside the shell, which has its own router. */
  go(path: string): void;
}

export function watchedEnv(env: NavigationEnv, seen: (view: ViewName, path: string) => void): GoingEnv {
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
