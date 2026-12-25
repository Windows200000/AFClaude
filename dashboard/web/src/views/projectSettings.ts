// Settings of the projects themselves: for now their colours (D-457), all in one place, so that they can be
// fitted to each other. Every project is a button in its own colour; the pressed one is edited in the colour
// picker, the others are what it is compared with, unless hidden.
import { h } from "preact";
import { useRef, useState } from "preact/hooks";
import { STATUS_COLORS, type CheckId } from "../colorMath.ts";
import { ColorPicker, useMode } from "../colorPicker.ts";
import { Tooltip } from "../components/tooltip.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { Heading, PROJECT_MORE, themed } from "./parts.ts";
import type { Project } from "./types.ts";

interface Change {
  readonly id: string;
  readonly color: string;
}

/** An eye, struck through while the colour is hidden. */
function Eye({ hidden }: { readonly hidden: boolean }) {
  return h("svg", { viewBox: "0 0 24 24", width: "20", height: "20", "aria-hidden": "true", fill: "none",
    stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" },
    h("path", { d: "M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z" }),
    h("circle", { cx: "12", cy: "12", r: "3" }),
    hidden ? h("path", { d: "M4 20L20 4" }) : null);
}

export function ProjectSettings(props: { readonly projects: readonly Project[];
  readonly onColor: (projectId: string, color: string) => void;
  /** The picker's checks that are on, kept by the caller so that they stay. */
  readonly checks: readonly CheckId[]; readonly onChecks: (checks: CheckId[]) => void }) {
  const mode = useMode();
  const [picked, setPicked] = useState<string | null>(null);
  const [hidden, setHidden] = useState<readonly string[]>([]);
  const [past, setPast] = useState<readonly Change[]>([]);
  const [opened] = useState(() => new Map(props.projects.map((project) => [project.id, project.color])));
  // whether the next change starts a new step for undo
  const fresh = useRef(true);
  const editing = useRef<HTMLDivElement>(null);
  const names = useRef<HTMLDivElement>(null);
  const selected = props.projects.find((project) => project.id === picked) ?? props.projects[0];
  const changed = props.projects.filter((project) => (opened.get(project.id) ?? project.color) !== project.color);

  const edit = (project: Project, color: string): void => {
    if (fresh.current) {
      setPast((steps) => [...steps, { id: project.id, color: project.color }]);
      fresh.current = false;
    }
    props.onColor(project.id, color);
  };
  /** While a colour is dragged, only the picker and the edited project's button take it on; the rest of the
   * page follows when it is let go, so that no step of a drag redraws the page. */
  const preview = (color: string): void => {
    const button = names.current?.querySelector?.(".cp-project--on");
    for (const element of [editing.current, button]) {
      const style = (element as unknown as ElementCSSInlineStyle | null | undefined)?.style;
      for (const [name, value] of Object.entries(projectVars(color))) style?.setProperty(name, value);
    }
  };
  const undo = (): void => {
    const last = past.at(-1);
    if (last === undefined) return;
    setPast(past.slice(0, -1));
    fresh.current = true;
    setPicked(last.id);
    props.onColor(last.id, last.color);
  };
  const restore = (): void => {
    for (const project of changed) props.onColor(project.id, opened.get(project.id)!);
    setPast([]);
    fresh.current = true;
  };
  const step = (text: string, short: string, off: boolean, press: () => void) => h(Tooltip, { control: true, short,
    verbose: `${short} Only colours are undone, not which checks are on.`,
    children: h("button", { type: "button", className: "link-button", disabled: off, onClick: press }, text) });

  return h("section", { className: "project-settings" }, [
    h(Heading, {
      text: "Project colours",
      tip: "Every project's colour, in one place.",
      verbose: "Each project has its own colour, so you recognise it everywhere on the dashboard. Press a project to "
        + "move its colour; the others stay as what it must not look like.",
    }),
    selected === undefined ? h("p", { className: "empty" }, "No projects yet.") : null,
    h("div", { ref: names, className: "cp-projects", role: "group", "aria-label": "Project to edit" },
      props.projects.map((project) => {
        const on = project === selected;
        const off = !on && hidden.includes(project.id);
        const short = `${project.name}: ${colorName(project.color)}.`;
        return h("span", { key: project.id, ...themed(`cp-project${on ? " cp-project--on" : ""}${off ? " cp-project--hidden" : ""}`, project) },
          h(Tooltip, { control: true, short: on ? `${short} Being edited.` : `${short} Press to move this one.`,
            verbose: `${short} ${project.color}. ${PROJECT_MORE}`, children: h("button", {
              type: "button",
              className: "cp-name",
              "aria-pressed": on ? "true" : "false",
              onClick: () => {
                fresh.current = true;
                setPicked(project.id);
              },
            }, project.name) }),
          h(Tooltip, { control: true,
            short: on ? "The colour being edited is always shown." : off ? `Show ${project.name} again.`
              : `Hide ${project.name} from the area and the checks.`,
            verbose: "A hidden colour is left out of the area, the marks and the clash checks while you edit another. "
              + "Nothing about the project changes.",
            children: h("button", {
              type: "button",
              className: "cp-eye",
              disabled: on,
              "aria-pressed": off ? "true" : "false",
              "aria-label": `Hide ${project.name}`,
              onClick: () => setHidden(off ? hidden.filter((id) => id !== project.id) : [...hidden, project.id]),
            }, h(Eye, { hidden: off })) }));
      }),
      h("span", { className: "cp-history" },
        step("Undo", "Takes back the last change.", past.length === 0, undo),
        step("As it was", "Every colour as when you opened this page.", changed.length === 0, restore))),
    h("div", { className: "cp-fixed" },
      h(Tooltip, { short: "These carry a meaning, so they cannot be changed.",
        verbose: "Green, amber and red always tell a state, purple is AFClaude itself. A project should not look like "
          + "one of them.", children: h("span", { className: "cp-fixed-name" }, "Fixed:") }),
      STATUS_COLORS.map((color) => h(Tooltip, { key: color.label, short: `The colour of ${color.label}: fixed.`,
        verbose: `This is ${color.name}. It carries a meaning, so it cannot be changed.`, children: [
          h("svg", { width: "12", height: "12", "aria-hidden": "true" },
            h("rect", { width: "12", height: "12", rx: "3", fill: color[mode] })),
          h("span", null, color.label)] }))),
    selected === undefined ? null : h("div", { ref: editing, ...themed("cp-edit", selected) },
      h(ColorPicker, {
        key: selected.id,
        value: selected.color,
        others: props.projects.filter((other) => other !== selected && !hidden.includes(other.id))
          .map((other) => ({ name: other.name, color: other.color })),
        onChange: (color) => edit(selected, color),
        onPreview: preview,
        onGesture: () => { fresh.current = true; },
        checks: props.checks,
        onChecksChange: props.onChecks,
      })),
  ]);
}
