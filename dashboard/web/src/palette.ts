// Every colour of the dashboard can be changed: the projects' and the ones that carry a meaning. Today's
// values are the defaults. A reader sees the shared colours, or, after switching on "Personal colours", their own
// on top of them: only what they changed themselves is kept as theirs, the rest follows the shared ones.
// A changed meaning colour is put on the page's root element over the style sheet's variable, adjusted for
// the look the page has, so that everything that uses the variable follows.
import { useLayoutEffect } from "preact/hooks";
import { DEFAULT_CHECKS, STATUS_COLORS, type CheckId, type FixedColor, type Mode } from "./colorMath.ts";
import { underWhite } from "./colorPicker.ts";
import { colorName, projectVars } from "./projectColor.ts";
import { mayDo, type Project, type Role } from "./views/types.ts";

export type RoleId = "done" | "finishing" | "warnings" | "errors" | "waiting" | "app";

export interface RoleColor extends Readonly<Record<Mode, string>> {
  readonly id: RoleId;
  readonly label: string;
  /** What it says, in the tooltip. */
  readonly about: string;
}

/** The defaults are styles.css' own (`:root`). */
export const ROLE_COLORS: readonly RoleColor[] = [
  { id: "done", label: "done", about: "What is finished, and that all is well.", dark: "#22c55e", light: "#15803d" },
  { id: "finishing", label: "finishing", about: "What is being wrapped up, and plain information.",
    dark: "#38bdf8", light: "#0369a1" },
  { id: "warnings", label: "warnings", about: "What needs a look, and work in progress.", dark: "#f59e0b",
    light: "#b45309" },
  { id: "errors", label: "errors", about: "What failed or is stuck.", dark: "#ef4444", light: "#d32020" },
  { id: "waiting", label: "waiting", about: "What still waits to be read.", dark: "#facc15", light: "#8a6400" },
  { id: "app", label: "AFClaude itself", about: "AFClaude's own colour: its buttons, links and logo.",
    dark: "#7654ff", light: "#6a45ef" },
];

export type RoleChoices = Readonly<Partial<Record<RoleId, string>>>;

export interface Colors {
  /** "Personal colours". */
  readonly onlyMe: boolean;
  /** The meaning colours that are no longer the default, for everyone. */
  readonly shared: RoleChoices;
  /** The picker's checks for everyone: they belong to the shared colours, and whoever may change those may
   * change them (D-496). */
  readonly checks: readonly CheckId[];
  /** What this reader chose for themselves; kept while "Personal colours" is off. Without checks of their own,
   * those for everyone count. */
  readonly own: { readonly roles: RoleChoices; readonly projects: Readonly<Record<string, string>>;
    readonly checks?: readonly CheckId[] };
}

export const DEFAULT_PALETTE: Colors = { onlyMe: false, shared: {}, checks: DEFAULT_CHECKS,
  own: { roles: {}, projects: {} } };

/** Shared colours are changed only by roles with that permission (D-473). Everyone may have their own. */
export const mayEditShared = (role: Role): boolean => mayDo(role, "sharedColors");

/** The checks that go with the colours this reader sees. */
export function checksSeen(colors: Colors): readonly CheckId[] {
  return colors.onlyMe ? colors.own.checks ?? colors.checks : colors.checks;
}

/** Changes the checks of the colours this reader sees: their own with "Personal colours", else everyone's. */
export function withChecks(colors: Colors, checks: readonly CheckId[]): Colors {
  return colors.onlyMe ? { ...colors, own: { ...colors.own, checks } } : { ...colors, checks };
}

/** The meaning colours this reader sees that are not the default. */
export function rolesSeen(colors: Colors): RoleChoices {
  return colors.onlyMe ? { ...colors.shared, ...colors.own.roles } : colors.shared;
}

/** The projects as this reader sees them. */
export function projectsSeen(colors: Colors, projects: readonly Project[]): readonly Project[] {
  if (!colors.onlyMe) return projects;
  return projects.map((project) => {
    const own = colors.own.projects[project.id];
    return own === undefined ? project : { ...project, color: own };
  });
}

/** The meaning colours a project must not be mistaken for, as the reader sees them. */
export function statusColors(seen: RoleChoices): readonly FixedColor[] {
  return STATUS_COLORS.map((fixed) => {
    const role = ROLE_COLORS.find((one) => one.label === fixed.label);
    return role === undefined || seen[role.id] === undefined ? fixed : fixedColor(role, seen[role.id]);
  });
}

/** One meaning colour as the checks compare it. */
export function fixedColor(role: RoleColor, chosen: string | undefined): FixedColor {
  if (chosen === undefined) {
    return STATUS_COLORS.find((one) => one.label === role.label)
      ?? { name: `the ${colorName(role.dark)} for ${role.label}`, label: role.label, dark: role.dark,
        light: role.light };
  }
  const vars = projectVars(chosen);
  return { name: `the ${colorName(chosen)} for ${role.label}`, label: role.label, dark: vars["--p-dark"]!,
    light: vars["--p-light"]! };
}

/** The style sheet's variables a chosen meaning colour takes over, in one look. */
export function roleVariables(id: RoleId, chosen: string, mode: Mode): Readonly<Record<string, string>> {
  const vars = projectVars(chosen);
  const ink = vars[`--p-ink-${mode}`]!;
  // the colour as paint (Home's tiles) is its bright tone in both looks
  const paint = vars["--p-dark"]!;
  switch (id) {
    case "done": return { "--status-ok": ink, "--status-ok-paint": paint };
    case "finishing": return { "--status-info": ink, "--status-info-paint": paint };
    case "warnings": return { "--status-warn": ink, "--status-warn-paint": paint };
    case "errors": return { "--status-error": ink, "--status-error-paint": paint,
      "--blocked": underWhite(vars[`--p-fill-${mode}`]!) };
    case "waiting": return { "--waiting": ink, "--waiting-soft": `color-mix(in srgb, ${ink} 20%, transparent)` };
    case "app": return { "--accent": vars[`--p-fill-${mode}`]!, "--accent-text": ink,
      "--accent-soft": `color-mix(in srgb, ${vars[`--p-${mode}`]!} 16%, transparent)`,
      "--on-accent": vars[`--p-on-${mode}`]! };
  }
}

const ALL_VARIABLES = ROLE_COLORS.flatMap((role) => Object.keys(roleVariables(role.id, role.dark, "dark")));

/** Puts the reader's meaning colours on the page. Through the CSSOM: the CSP refuses style attributes. */
export function useRoleColors(seen: RoleChoices, mode: Mode): void {
  useLayoutEffect(() => {
    const style = (globalThis.document?.documentElement as unknown as ElementCSSInlineStyle | undefined)?.style;
    if (style === undefined) return;
    for (const name of ALL_VARIABLES) style.removeProperty?.(name);
    for (const role of ROLE_COLORS) {
      const chosen = seen[role.id];
      if (chosen === undefined) continue;
      for (const [name, value] of Object.entries(roleVariables(role.id, chosen, mode))) style.setProperty(name, value);
    }
  }, [JSON.stringify(seen), mode]);
}
