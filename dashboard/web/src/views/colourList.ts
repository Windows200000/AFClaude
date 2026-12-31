// The colours one is compared with, as chips in their own colours: the projects' and the meanings', each
// with an eye that hides it from the picker's comparison. The Personalisation tab picks the one to edit from them;
// the popup for a new project's colour shows the same list (D-554).
import { Fragment, h, render, type RefObject } from "preact";
import { useRef } from "preact/hooks";
import { colorName, projectVars } from "../projectColor.ts";
import { useOwnLook } from "../components/pageCopy.ts";
import { litClass, litMark } from "../components/marked.ts";
import { Tooltip } from "../components/tooltip.ts";
import type { FixedColor, Mode } from "../colorMath.ts";
import { fixedColor, ROLE_COLORS, type RoleChoices } from "../palette.ts";
import { PROJECT_MORE } from "./parts.ts";
import type { Project } from "./types.ts";

/** What a colour belongs to: a project or a meaning. */
export interface Item {
  readonly kind: "project" | "role";
  readonly id: string;
}

export interface ColourEntry extends Item {
  readonly key: string;
  readonly name: string;
  /** As the reader sees it, "#rrggbb". */
  readonly color: string;
  /** It is the default (or, with "Personal colours", the shared colour). */
  readonly untouched?: boolean;
  /** A highlighted project's (D-503). */
  readonly highlighted?: boolean;
}

export const projectEntry = (project: Project): ColourEntry => ({ kind: "project", id: project.id,
  key: `project:${project.id}`, name: project.name, color: project.color,
  highlighted: project.highlighted === true });

export const meaningEntries = (seen: RoleChoices, mode: Mode): readonly ColourEntry[] => ROLE_COLORS.map((role) => ({
  kind: "role", id: role.id, key: `role:${role.id}`, name: role.label, color: seen[role.id] ?? role[mode] }));

/** What the picker compares `edited` with: all but itself and the hidden ones. `status` are the meanings as
 * the checks compare them, taken for a project; `edited` null: a project that is not in the list. */
export function comparedWith(projects: readonly ColourEntry[], status: readonly FixedColor[],
    hidden: readonly string[], edited: ColourEntry | null, seen: RoleChoices = {}, mode: Mode = "dark") {
  const others = projects.filter((other) => other.key !== edited?.key && !hidden.includes(other.key))
    .map((other) => ({ name: other.name, color: other.color }));
  const shown = (label: string): boolean => !hidden.includes(`role:${ROLE_COLORS.find((role) =>
    role.label === label)?.id}`);
  const fixed = edited === null || edited.kind === "project" ? status.filter((spot) => shown(spot.label))
    : ROLE_COLORS.filter((role) => role.id !== edited.id && !hidden.includes(`role:${role.id}`))
      .map((role) => fixedColor(role, seen[role.id]));
  return { others, status: fixed };
}

/** The custom properties of an entry's button (styles.css `.themed`). */
export const themed = (key: string, color: string) => ({ key, className: "themed", style: projectVars(color),
  "data-color": color });

/** An eye, struck through while the colour is hidden. */
function Eye({ hidden }: { readonly hidden: boolean }) {
  return h("svg", { viewBox: "0 0 24 24", width: "20", height: "20", "aria-hidden": "true", fill: "none",
    stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" },
    h("path", { d: "M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z" }),
    h("circle", { cx: "12", cy: "12", r: "3" }),
    hidden ? h("path", { d: "M4 20L20 4" }) : null);
}

export function ColourList(props: {
  readonly projects: readonly ColourEntry[];
  /** The meanings' colours as a look has them, and the look the page has now. */
  readonly meaningsIn: (mode: Mode) => readonly ColourEntry[];
  readonly mode: Mode;
  /** The list is its own double in the other look's copy of the page. */
  readonly inCopy?: boolean;
  /** These are the reader's own colours. */
  readonly own: boolean;
  /** "pick": one is chosen to be edited; "compare": they are only shown and hidden; "read": nothing is done
   * with them, their codes are written out. */
  readonly use: "pick" | "compare" | "read";
  readonly hidden: readonly string[];
  readonly onHidden: (hidden: string[]) => void;
  /** The one being edited ("pick"). */
  readonly selected?: string | undefined;
  readonly onPick?: (entry: ColourEntry) => void;
  readonly box?: RefObject<HTMLDivElement | null> | undefined;
}) {
  const { use, hidden } = props;
  const root = useRef<HTMLDivElement | null>(null);
  useOwnLook(root, (double, look) => {
    double.replaceChildren();
    render(h(ColourList, { ...props, mode: look, box: undefined, inCopy: true }), double);
    return () => render(null, double);
  });
  const chip = (entry: ColourEntry) => {
    const on = use === "pick" && entry.key === props.selected;
    const off = !on && hidden.includes(entry.key);
    const short = `${entry.kind === "project" ? entry.name : `The colour for ${entry.name}`}: `
      + `${colorName(entry.color)}.`;
    const more = entry.kind === "project" ? PROJECT_MORE
      : ROLE_COLORS.find((role) => role.id === entry.id)!.about;
    const attributes = themed(entry.key, entry.color);
    const state = `${on ? " cp-project--on" : ""}${off ? " cp-project--hidden" : ""}`;
    const tip = `${short} Its code is ${entry.color}. ${
      use !== "pick" ? "" : on ? "Being edited. " : "Press to change it. "}${more}`;
    return h("span", { ...attributes, className: `${attributes.className} cp-project flow${state}${litClass(entry)}`,
      "data-spot": entry.key,
      "data-on": on ? "true" : "false" },
      use === "compare" ? h(Tooltip, { text: tip, children: h("span", { className: "cp-name" }, entry.name) })
        : h(Tooltip, { control: true, text: tip,
          children: h("button", {
            type: "button",
            className: "cp-name",
            "aria-pressed": on ? "true" : "false",
            disabled: use === "read",
            onClick: () => props.onPick?.(entry),
          }, use === "pick" ? entry.name : [entry.name, h("code", { className: "cp-code" }, entry.color)]) }),
      use === "read" ? null : h(Tooltip, { control: true,
        text: on ? "The colour being edited is always shown."
          : `${off ? `Show ${entry.name} again.` : `Hide ${entry.name}, to compare without it.`} Nothing about it changes.`,
        children: h("button", {
          type: "button",
          className: "cp-eye",
          disabled: on,
          "aria-pressed": off ? "true" : "false",
          "aria-label": `Hide ${entry.name}`,
          onClick: () => props.onHidden(off ? hidden.filter((key) => key !== entry.key) : [...hidden, entry.key]),
        }, h(Eye, { hidden: off })) }),
      litMark(entry));
  };
  const group = (label: string, list: readonly ColourEntry[]) => [
    h("h3", { key: `${label} head`, className: "cp-group" }, h(Tooltip, {
      text: `${label === "Projects" ? PROJECT_MORE : "Each of these colours tells something wherever it appears."} ${
        props.own ? "These are your own, only you see them." : "These are shared, everyone sees them."}`,
      children: label })),
    h("div", { key: label, className: "cp-projects" }, list.map(chip)),
  ];
  // one choice over both lists, so the colour flows from the chip left to the one chosen (D-500)
  const groups = [
    ...group("Projects", props.projects),
    props.projects.length === 0 ? h("p", { key: "none", className: "empty" }, "No projects yet.") : null,
    ...group("Meanings", props.meaningsIn(props.mode)),
  ];
  if (props.inCopy) return h(Fragment, null, groups);
  const hold = (element: HTMLDivElement | null): void => {
    root.current = element;
    if (props.box) props.box.current = element;
  };
  return h("div", { className: "cp-choice", role: "group", ref: hold,
    "aria-label": use === "compare" ? "The colours compared with" : "The colour to edit" }, groups);
}
