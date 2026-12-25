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

/** With MOTION_KEY the only things the dashboard keeps in the browser; nothing about the reader or their sign-in. */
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

/** The page's background per look (styles.css `--bg`): what a phone colours its own bars with. */
export const THEME_COLORS: Readonly<Record<Theme, string>> = { dark: "#0d0d12", light: "#f4f4f8" };

/** styles.css reads this attribute; without it the page is dark. The two meta tags of the template tell
 * the browser the same. */
export function showTheme(theme: Theme): void {
  document.documentElement.setAttribute("data-theme", theme);
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme);
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", THEME_COLORS[theme]);
}

/** The choice alone, without showing it (themeTurn.ts shows it when its paint allows). */
export function keepTheme(theme: Theme): void {
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // not kept (see above)
  }
}

export function chooseTheme(theme: Theme): void {
  if (typeof document !== "undefined") showTheme(theme);
  keepTheme(theme);
}

/** How much moves (the "Animations" slider). "vivid": everything. "minimal": short plain slides and fades in the
 * thing's colour. "off": nothing moves. */
export type MotionSetting = "vivid" | "minimal" | "off";

export const MOTION_KEY = "afclaude-motion";

export function storedMotion(): MotionSetting | null {
  try {
    const found = localStorage.getItem(MOTION_KEY);
    return found === "vivid" || found === "minimal" || found === "off" ? found : null;
  } catch {
    return null;
  }
}

export function keepMotion(setting: MotionSetting): void {
  try {
    localStorage.setItem(MOTION_KEY, setting);
  } catch {
    // not kept (see above)
  }
}

export const reducedMotion = (): boolean => typeof window !== "undefined" && window.matchMedia !== undefined
  && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** What applies: the reader's choice; without one, the device's setting decides. */
export const motionFor = (chosen: MotionSetting | null): MotionSetting => chosen ?? (reducedMotion() ? "off" : "vivid");

/** styles.css reads this attribute and nothing else to know what may move. */
export function showMotion(level: MotionSetting): void {
  document.documentElement?.setAttribute("data-motion", level);
}
