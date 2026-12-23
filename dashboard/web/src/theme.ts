// Status colour tokens (D-074: purple main accent, vibrant status colours; D-230 keeps them for
// the final design). The actual colour values live in styles.css as CSS custom properties
// (`--status-*`) so there is one source for them; this module only names the fixed set of
// levels a component may use, as a class name, so a typo can't silently fall back to "no colour".
export type StatusLevel = "ok" | "info" | "warn" | "error";

export function statusClass(level: StatusLevel): string {
  return `status-${level}`;
}

/** Dark unless the reader switched to light (D-443), whatever their system prefers. */
export type Theme = "dark" | "light";

/** The one thing the dashboard keeps in the browser; nothing about the reader or their sign-in. */
export const THEME_KEY = "afclaude-theme";

// Storage is guarded on purpose: a browser that refuses it (private window, blocked site data) shows
// the page dark and keeps a switched look only until the next reload.
export function storedTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

/** styles.css reads this attribute; without it the page is dark. */
export function showTheme(theme: Theme): void {
  document.documentElement.setAttribute("data-theme", theme);
}

export function chooseTheme(theme: Theme): void {
  if (typeof document !== "undefined") showTheme(theme);
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // not kept (see above)
  }
}
