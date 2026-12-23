// The preview's navigation (docs/phase6a_plan.md §3.1): the route lives in the fragment
// ("#/queue"), because the preview is a static page served from a sub-folder behind a proxy, so
// the real path says nothing about the view and a reload of any other path would find no file.
import type { NavigationEnv } from "../router.ts";

/** The parts of `window` it needs, injected so tests need no DOM. */
export interface HashWindow {
  readonly location: { readonly hash: string };
  readonly history: {
    pushState(data: unknown, unused: string, url: string): void;
    replaceState(data: unknown, unused: string, url: string): void;
  };
  addEventListener(type: "popstate", listener: () => void): void;
  removeEventListener(type: "popstate", listener: () => void): void;
}

export function hashEnv(win: HashWindow): NavigationEnv {
  return {
    pathname: () => win.location.hash.slice(1) || "/",
    pushState: (path) => win.history.pushState(null, "", `#${path}`),
    replaceState: (path) => win.history.replaceState(null, "", `#${path}`),
    onPopState: (listener) => {
      win.addEventListener("popstate", listener);
      return () => win.removeEventListener("popstate", listener);
    },
    href: (path) => `#${path}`,
  };
}
