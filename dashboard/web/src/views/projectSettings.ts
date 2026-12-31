// The colours (D-457, D-460), all in one place, so that they can be fitted to each other: the projects' and
// the ones that carry a meaning. Every one is a button in its own colour; the pressed one is edited in the
// colour picker, the others are what it is compared with, unless hidden. "Personal colours" switches between the
// shared colours, which only roles with that permission change (D-473), and the reader's own (D-495). Each of the two sets has
// its own checks (D-496).
import { Fragment, h } from "preact";
import { chooseMotion, motionLevel } from "../motion.ts";
import { useRef, useState } from "preact/hooks";
import { ColorPicker, useMode } from "../colorPicker.ts";
import { Dialog } from "../components/dialog.ts";
import { Icon } from "../components/icons.ts";
import { useOwnLook } from "../components/pageCopy.ts";
import { Tooltip } from "../components/tooltip.ts";
import { checksSeen, mayEditShared, projectsSeen, rolesSeen, statusColors, withChecks,
  type Colors, type RoleId } from "../palette.ts";
import { projectVars } from "../projectColor.ts";
import { ColourList, comparedWith, meaningEntries, projectEntry, themed, type ColourEntry,
  type Item } from "./colourList.ts";
import { note } from "./explain.ts";
import { MotionSettingChoice } from "./motionSetting.ts";
import { Heading } from "./parts.ts";
import type { Mode } from "../colorMath.ts";
import type { Project, Role } from "./types.ts";

interface Change extends Item {
  /** What was set before in the layer edited; undefined: nothing was. */
  readonly before: string | undefined;
}

/** The Personalisation page: what gets which colour, and last how much the dashboard moves. */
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
  // the warning of more upkeep, asked before one's own colours are switched on (D-610)
  const [warning, setWarning] = useState(false);
  // whether the next change starts a new step for undo
  const fresh = useRef(true);
  const editing = useRef<HTMLDivElement>(null);
  const names = useRef<HTMLDivElement>(null);
  const own = colors.onlyMe;
  const mayEdit = own || mayEditShared(props.role);
  const seen = rolesSeen(colors);
  const status = statusColors(seen);
  const projects: readonly ColourEntry[] = projectsSeen(colors, props.projects).map((project) => ({
    ...projectEntry(project),
    untouched: own ? colors.own.projects[project.id] === undefined
      : project.color === (props.defaults[project.id] ?? project.color),
  }));
  const rolesIn = (look: Mode): readonly ColourEntry[] => meaningEntries(seen, look).map((entry) => ({ ...entry,
    untouched: (own ? colors.own.roles : colors.shared)[entry.id as RoleId] === undefined }));
  const roles = rolesIn(mode);
  const entries = [...projects, ...roles];
  const selected = entries.find((entry) => entry.key === picked) ?? entries[0];
  /** The edited colour as a look has it: a meaning's default is another one in each. */
  const selectedIn = (look: Mode): string =>
    rolesIn(look).find((entry) => entry.key === selected!.key)?.color ?? selected!.color;
  // the picker's frame takes its accent from it, in a light/dark change's copy too
  useOwnLook(editing, (double, look) => {
    for (const [name, value] of Object.entries(projectVars(selectedIn(look)))) double.style.setProperty(name, value);
  });

  /** What this layer holds for an item: with "Personal colours" the reader's own, else the shared colour. */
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

  const whose = own ? "Your own colours. Only you see them."
    : mayEdit ? "Shared colours. Everyone sees what you change."
      : "Shared colours. Your role may not change them.";

  return h("section", { className: `project-settings${own ? " project-settings--own" : ""}` }, [
    h(Heading, {
      text: "Personalisation",
      tip: "So you recognise things at a glance: every project and meaning has its colour. Press one to change it.",
    }),
    h("div", { className: "cp-whose" },
      h(Tooltip, { control: true,
        text: own ? "Back to the shared colours; yours are kept for next time."
          : "Makes it yours: you start from the shared colours, and what you change only you see.",
        children: h("button", { type: "button", className: "cp-only flow", "aria-pressed": own ? "true" : "false",
          onClick: () => { if (own) toggle(); else setWarning(true); } }, "Personal colours") }),
      h("p", { className: "cp-whose-text", "aria-live": "polite" },
        own || mayEdit ? whose
          : h(Tooltip, { text: `"Personal colours" gives you your own.`, children: whose }))),
    !warning ? null : h(Dialog, { title: "Personal colours", onClose: () => setWarning(false), children: [
      h("p", { className: "cp-upkeep" }, [h(Icon, { name: "warn" }), h("span", null, h("strong", null, "More upkeep: "),
        "you choose every new project's colour a second time, and settle clashes in your own yourself.")]),
      h("div", { className: "cp-ask" }, [
        h(Tooltip, { control: true, text: "Closes this; you go on seeing the shared colours.",
          children: h("button", { type: "button", className: "button button--quiet",
            onClick: () => setWarning(false) }, "Keep shared colours") }),
        h(Tooltip, { control: true, text: "Starts your own colours from the shared ones. Only you see what you change.",
          children: h("button", { type: "button", className: "button", onClick: () => {
            setWarning(false);
            toggle();
          } }, "Use personal colours") }),
      ]),
    ] }),
    h(ColourList, { projects, meaningsIn: rolesIn, mode, own, use: mayEdit ? "pick" : "read", hidden, onHidden: setHidden,
      selected: selected?.key, box: names, onPick: (entry) => {
        fresh.current = true;
        setPicked(entry.key);
      } }),
    !mayEdit || selected === undefined ? null : h("p", { className: "cp-history" },
      h(Tooltip, { control: true,
        text: `${selected.name}: ${own ? "takes the shared colour again." : "takes the colour it started with again."}`,
        children: h("button", { type: "button", className: "link-button", "data-spot": "back", disabled: selected.untouched,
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
        valueIn: selectedIn,
        ...comparedWith(projects, status, hidden, selected),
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
