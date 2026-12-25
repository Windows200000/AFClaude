// The colours (D-457, D-460), all in one place, so that they can be fitted to each other: the projects' and
// the ones that carry a meaning. Every one is a button in its own colour; the pressed one is edited in the
// colour picker, the others are what it is compared with, unless hidden. "Only for me" switches between the
// shared colours, which only roles with that permission change (D-473), and the reader's own (D-495). Each of the two sets has
// its own checks (D-496).
import { Fragment, h } from "preact";
import { chooseMotion, motionLevel } from "../motion.ts";
import { useRef, useState } from "preact/hooks";
import { ColorPicker, useMode } from "../colorPicker.ts";
import { Icon } from "../components/icons.ts";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark } from "../components/marked.ts";
import { checksSeen, fixedColor, mayEditShared, projectsSeen, ROLE_COLORS, rolesSeen, statusColors, withChecks,
  type Colors, type RoleId } from "../palette.ts";
import { colorName, projectVars } from "../projectColor.ts";
import { note } from "./explain.ts";
import { MotionSettingChoice } from "./motionSetting.ts";
import { Heading, PROJECT_MORE } from "./parts.ts";
import type { Project, Role } from "./types.ts";

/** What is being edited: a project's colour or a meaning's. */
interface Item {
  readonly kind: "project" | "role";
  readonly id: string;
}

interface Entry extends Item {
  readonly key: string;
  readonly name: string;
  /** As the reader sees it, "#rrggbb". */
  readonly color: string;
  /** It is the default (or, with "Only for me", the shared colour). */
  readonly untouched: boolean;
  /** A highlighted project's (D-503). */
  readonly highlighted?: boolean;
}

interface Change extends Item {
  /** What was set before in the layer edited; undefined: nothing was. */
  readonly before: string | undefined;
}

/** An eye, struck through while the colour is hidden. */
function Eye({ hidden }: { readonly hidden: boolean }) {
  return h("svg", { viewBox: "0 0 24 24", width: "20", height: "20", "aria-hidden": "true", fill: "none",
    stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" },
    h("path", { d: "M2 12s3.5-6.5 10-6.5S22 12 22 12s-3.5 6.5-10 6.5S2 12 2 12z" }),
    h("circle", { cx: "12", cy: "12", r: "3" }),
    hidden ? h("path", { d: "M4 20L20 4" }) : null);
}

/** The custom properties of an entry's button (styles.css `.themed`). */
const themed = (key: string, color: string) => ({ key, className: "themed", style: projectVars(color),
  "data-color": color });

/** The Colours page: what gets which colour, and last how much the dashboard moves. */
export function ColoursPage(props: Parameters<typeof ProjectSettings>[0]) {
  const [motion, setMotion] = useState(motionLevel);
  return h(Fragment, null, [
    h(ProjectSettings, props),
    h(MotionSettingChoice, { value: motion, onChange: (next) => {
      // at once, before the redraw: the knob's own movement is already the chosen kind
      chooseMotion(next);
      setMotion(next);
    } }),
  ]);
}

export function ProjectSettings(props: {
  /** With the shared colours. */
  readonly projects: readonly Project[];
  readonly colors: Colors;
  readonly onColors: (next: Colors) => void;
  /** A project's shared colour. */
  readonly onColor: (projectId: string, color: string) => void;
  /** The projects' colours as they were given to them. */
  readonly defaults: Readonly<Record<string, string>>;
  readonly role: Role }) {
  const { colors } = props;
  const mode = useMode();
  const [picked, setPicked] = useState<string | null>(null);
  const [hidden, setHidden] = useState<readonly string[]>([]);
  const [past, setPast] = useState<readonly Change[]>([]);
  const [opened] = useState(() => new Map<string, Change>());
  // whether the next change starts a new step for undo
  const fresh = useRef(true);
  const editing = useRef<HTMLDivElement>(null);
  const names = useRef<HTMLDivElement>(null);
  const own = colors.onlyMe;
  const mayEdit = own || mayEditShared(props.role);
  const seen = rolesSeen(colors);
  const status = statusColors(seen);
  const projects: readonly Entry[] = projectsSeen(colors, props.projects).map((project) => ({
    kind: "project", id: project.id, key: `project:${project.id}`, name: project.name, color: project.color,
    highlighted: project.highlighted === true,
    untouched: own ? colors.own.projects[project.id] === undefined
      : project.color === (props.defaults[project.id] ?? project.color),
  }));
  const roles: readonly Entry[] = ROLE_COLORS.map((role) => ({
    kind: "role", id: role.id, key: `role:${role.id}`, name: role.label, color: seen[role.id] ?? role[mode],
    untouched: (own ? colors.own.roles : colors.shared)[role.id as RoleId] === undefined,
  }));
  const entries = [...projects, ...roles];
  const selected = entries.find((entry) => entry.key === picked) ?? entries[0];

  /** What this layer holds for an item: with "Only for me" the reader's own, else the shared colour. */
  const held = (item: Item): string | undefined => {
    if (item.kind === "role") return (own ? colors.own.roles : colors.shared)[item.id as RoleId];
    return own ? colors.own.projects[item.id] : props.projects.find((project) => project.id === item.id)?.color;
  };
  /** Sets this layer's colour of an item; undefined takes it away. `from` collects several at once. */
  const put = (from: Colors, item: Item, color: string | undefined): Colors => {
    if (item.kind === "project" && !own) {
      const chosen = color ?? props.defaults[item.id];
      if (chosen !== undefined) props.onColor(item.id, chosen);
      return from;
    }
    const layer = item.kind === "role" ? (own ? from.own.roles : from.shared) : from.own.projects;
    const next: Record<string, string> = { ...layer };
    if (color === undefined) delete next[item.id];
    else next[item.id] = color;
    if (item.kind === "project") return { ...from, own: { ...from.own, projects: next } };
    return own ? { ...from, own: { ...from.own, roles: next } } : { ...from, shared: next };
  };
  const set = (item: Item, color: string | undefined): void => {
    const next = put(colors, item, color);
    if (next !== colors) props.onColors(next);
  };
  const remember = (item: Item): void => {
    const change = { kind: item.kind, id: item.id, before: held(item) };
    const key = `${own}:${item.kind}:${item.id}`;
    if (!opened.has(key)) opened.set(key, change);
    setPast((steps) => [...steps, change]);
  };
  const edit = (item: Item, color: string): void => {
    if (fresh.current) {
      remember(item);
      fresh.current = false;
    }
    set(item, color);
  };
  /** While a colour is dragged, only the picker and the edited button take it on; the rest of the page
   * follows when it is let go, so that no step of a drag redraws the page. */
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
    setPicked(`${last.kind}:${last.id}`);
    set(last, last.before);
  };
  const changed = [...opened.entries()].filter(([key, change]) => key.startsWith(`${own}:`)
    && held(change) !== change.before).map(([, change]) => change);
  const restore = (): void => {
    const next = changed.reduce((from, change) => put(from, change, change.before), colors);
    if (next !== colors) props.onColors(next);
    setPast([]);
    fresh.current = true;
  };
  const toggle = (): void => {
    setPast([]);
    opened.clear();
    fresh.current = true;
    props.onColors({ ...colors, onlyMe: !own });
  };
  const step = (text: string, short: string, off: boolean, press: () => void) => h(Tooltip, { control: true,
    text: `${short} Only colours are undone, not which checks are on.`,
    children: h("button", { type: "button", className: "link-button", disabled: off, onClick: press }, text) });

  const chip = (entry: Entry) => {
    const on = mayEdit && entry === selected;
    const off = !on && hidden.includes(entry.key);
    const short = `${entry.kind === "project" ? entry.name : `The colour for ${entry.name}`}: `
      + `${colorName(entry.color)}.`;
    const more = entry.kind === "project" ? PROJECT_MORE
      : ROLE_COLORS.find((role) => role.id === entry.id)!.about;
    const attributes = themed(entry.key, entry.color);
    const state = `${on ? " cp-project--on" : ""}${off ? " cp-project--hidden" : ""}`;
    return h("span", { ...attributes, className: `${attributes.className} cp-project flow${state}${litClass(entry)}`,
      "data-on": on ? "true" : "false" },
      h(Tooltip, { control: true, text: `${short} Its code is ${entry.color}. ${
        !mayEdit ? "" : on ? "Being edited. " : "Press to change it. "}${more}`,
        children: h("button", {
          type: "button",
          className: "cp-name",
          "aria-pressed": on ? "true" : "false",
          disabled: !mayEdit,
          onClick: () => {
            fresh.current = true;
            setPicked(entry.key);
          },
        }, mayEdit ? entry.name : [entry.name, h("code", { className: "cp-code" }, entry.color)]) }),
      !mayEdit ? null : h(Tooltip, { control: true,
        text: on ? "The colour being edited is always shown."
          : `${off ? `Show ${entry.name} again.` : `Hide ${entry.name}, to compare without it.`} Nothing about it changes.`,
        children: h("button", {
          type: "button",
          className: "cp-eye",
          disabled: on,
          "aria-pressed": off ? "true" : "false",
          "aria-label": `Hide ${entry.name}`,
          onClick: () => setHidden(off ? hidden.filter((key) => key !== entry.key) : [...hidden, entry.key]),
        }, h(Eye, { hidden: off })) }),
      litMark(entry));
  };
  const group = (label: string, list: readonly Entry[]) => [
    h("h3", { key: `${label} head`, className: "cp-group" }, h(Tooltip, {
      text: `${label === "Projects" ? PROJECT_MORE : "Each of these colours tells something wherever it appears."} ${
        own ? "These are your own, only you see them." : "These are shared, everyone sees them."}`,
      children: label })),
    h("div", { key: label, className: "cp-projects" }, list.map(chip)),
  ];

  const others = (entry: Entry) => projects.filter((other) => other.key !== entry.key && !hidden.includes(other.key))
    .map((other) => ({ name: other.name, color: other.color }));
  const fixed = (entry: Entry) => entry.kind === "project"
    ? status.filter((spot) => !hidden.some((key) => key === `role:${ROLE_COLORS.find((role) =>
      role.label === spot.label)?.id}`))
    : ROLE_COLORS.filter((role) => role.id !== entry.id && !hidden.includes(`role:${role.id}`))
      .map((role) => fixedColor(role, seen[role.id]));

  const whose = own ? "Your own colours. Only you see them."
    : mayEdit ? "Shared colours. Everyone sees what you change."
      : "Shared colours. Your role may not change them.";

  return h("section", { className: `project-settings${own ? " project-settings--own" : ""}` }, [
    h(Heading, {
      text: "Colours",
      tip: "So you recognise things at a glance: every project and meaning has its colour. Press one to change it.",
    }),
    h("div", { className: "cp-whose" },
      h(Tooltip, { control: true,
        text: own ? "Back to the shared colours; yours are kept for next time."
          : "Makes it yours: you start from the shared colours, and what you change only you see.",
        children: h("button", { type: "button", className: "cp-only flow", "aria-pressed": own ? "true" : "false",
          onClick: toggle }, "Only for me") }),
      note("p", "So you know what you take on: nobody else looks after your own colours.",
        { className: "cp-upkeep" }, [h(Icon, { name: "warn" }), h("span", null, h("strong", null, "More upkeep: "),
          own ? "new projects need your colour too, and clashes in yours are yours to settle."
            : "you choose every new project's colour a second time, and settle clashes in your own yourself.")]),
      h("p", { className: "cp-whose-text", "aria-live": "polite" },
        own || mayEdit ? whose
          : h(Tooltip, { text: `"Only for me" gives you your own.`, children: whose }))),
    // one choice over both lists, so the colour flows from the chip left to the one chosen (D-500)
    h("div", { className: "cp-choice", role: "group", "aria-label": "The colour to edit" }, [
      ...group("Projects", projects),
      projects.length === 0 ? h("p", { key: "none", className: "empty" }, "No projects yet.") : null,
      ...group("Meanings", roles),
    ]),
    !mayEdit || selected === undefined ? null : h("p", { className: "cp-history" },
      h(Tooltip, { control: true,
        text: `${selected.name}: ${own ? "takes the shared colour again." : "takes the colour it started with again."}`,
        children: h("button", { type: "button", className: "link-button", disabled: selected.untouched,
          onClick: () => {
            remember(selected);
            fresh.current = true;
            set(selected, undefined);
          } }, own ? "Back to shared" : "Back to default") }),
      step("Undo", "Takes back the last change.", past.length === 0, undo),
      step("As it was", "Every colour as when you opened this page.", changed.length === 0, restore)),
    !mayEdit || selected === undefined ? null
      : h("div", { ref: editing, ...themed(`edit ${own} ${selected.key}`, selected.color),
        className: "themed cp-edit" },
      h(ColorPicker, {
        value: selected.color,
        others: others(selected),
        status: fixed(selected),
        onChange: (color) => edit(selected, color),
        onPreview: preview,
        onGesture: () => { fresh.current = true; },
        checks: checksSeen(colors),
        onChecksChange: (next) => props.onColors(withChecks(colors, next)),
        checksTitle: own ? "Your own checks" : "Checks for everyone",
        checksTip: own ? "These are yours: switching one changes nothing for others."
          : "These belong to the shared colours: switching one changes it for everyone.",
      })),
  ]);
}
