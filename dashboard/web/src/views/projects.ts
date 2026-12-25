// The Projects page (design F3): every project in its own colour, in today's order, and the page of the one
// tapped. There is no control for the order here: how it is set is not decided yet.
import { h } from "preact";
import { useRef } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatDuration } from "../format.ts";
import { note } from "./explain.ts";
import { themed } from "./parts.ts";
import { carryColor, rectOf, type CarryFrom } from "./projectFlow.ts";
import { NewProjectForm } from "./projectNew.ts";
import { ProjectPage } from "./projectPage.ts";
import { nextText, PhaseStrip, STATE_TIPS, StateMark } from "./projectParts.ts";
import { mayCreate, progress, stateOf, type ProjectInfo, type ProjectsActions, type ProjectsData }
  from "./projectTypes.ts";

export const NEW_PATH = "new";

export interface LinkProps {
  readonly href: string;
  readonly onClick: (event: MouseEvent) => void;
}

export interface ProjectsProps {
  readonly data: ProjectsData;
  /** The project whose page is open, `NEW_PATH` for the form of a new one, null for the list. */
  readonly open: string | null;
  /** A link to a project (by id), to the new form (`NEW_PATH`) or to the list (null). */
  readonly link: (to: string | null) => LinkProps;
  /** A link to another page of the app. */
  readonly page: (name: "settings" | "decisions" | "docs" | "priority") => LinkProps;
  /** Goes to the new project's page. */
  readonly onCreated: (id: string) => void;
  readonly actions: ProjectsActions;
}

const scheduleShort = (project: ProjectInfo, data: ProjectsData): string => {
  const background = project.background!;
  if (background.schedule === null) return "Runs when you press the button";
  if (background.nextAt === null) return background.schedule;
  const left = Date.parse(background.nextAt) - Date.parse(data.now);
  return `${background.schedule} · next in ${formatDuration(left)}`;
};

/** What the row's explanation says: purpose first, then how it stands. */
function rowTip(project: ProjectInfo, data: ProjectsData, position: number | null): string {
  const state = stateOf(project);
  const { done, total } = progress(project.phases);
  const place = position === null ? "" : ` Number ${position} in today's order.`;
  const steps = project.background !== null || total === 0 ? "" : ` ${done} of ${total} steps of its plan done.`;
  return `Opens ${project.name}: its box, plan and settings. ${STATE_TIPS[state]}${steps}${place}`;
}

function Row(props: { readonly project: ProjectInfo; readonly position: number | null; readonly data: ProjectsData;
  readonly link: LinkProps; readonly onCarry: (from: CarryFrom) => void }) {
  const { project, data } = props;
  const { done, total } = progress(project.phases);
  const next = nextText(project.phases, data);
  const last = project.background?.last ?? null;
  return h("li", themed("pj-item", project), h(Tooltip, {
    text: rowTip(project, data, props.position),
    control: true,
    className: "pj-row-wrap tip-project",
    children: h("a", {
      className: "pj-row",
      href: props.link.href,
      onClick: (event: MouseEvent) => {
        const from = rectOf(event.currentTarget as Element);
        props.link.onClick(event);
        if (event.defaultPrevented && from !== null) props.onCarry(from);
      },
    }, [
      h("span", { className: "pj-position", "aria-hidden": props.position === null ? "true" : undefined },
        props.position === null ? "↻" : String(props.position)),
      h("span", { className: "pj-body" }, [
        h("span", { className: "pj-top" }, [
          h("span", { className: "pj-name" }, project.name),
          project.builtIn ? h("span", { className: "tag" }, "Built in") : null,
          h(StateMark, { state: stateOf(project) }),
        ]),
        project.about === "" ? null : h("span", { className: "pj-about" }, project.about),
        project.background !== null
          ? h("span", { className: "pj-meta" }, [
            h("span", null, scheduleShort(project, data)),
            last === null || last.ok ? null : h("span", { className: "status-error" }, "Last run failed"),
          ])
          : total === 0 ? null : h("span", { className: "pj-meta" }, [
            h(PhaseStrip, { phases: project.phases }),
            h("span", { className: "pj-count" }, `${done}/${total}`),
            next === null ? null : h("span", { className: "pj-next" }, next),
          ]),
      ]),
    ]),
  }));
}

function List(props: ProjectsProps & { readonly onCarry: (id: string, from: CarryFrom) => void }) {
  const { data } = props;
  const own = data.projects.filter((project) => !project.builtIn);
  let position = 0;
  const create = mayCreate(data)
    ? h(Tooltip, {
      text: "Gives AFClaude something new to work on: a name, what it is for, and a colour.",
      control: true,
      className: "pj-new-wrap",
      children: h("a", { className: own.length === 0 ? "button pj-new" : "button button--quiet pj-new",
        ...props.link(NEW_PATH) }, own.length === 0 ? "Create your first project" : "New project"),
    })
    : null;
  return h("div", { className: "pj-list-view" }, [
    h("div", { className: "pr-head" }, [
      note("h1", "Every project with what it is doing now. The order is the one they are worked on in today.", {},
        "Projects"),
      h(Tooltip, { text: "Opens the order your projects are worked in: move them, or mark what comes first.",
        control: true, children: h("a", { className: "button button--quiet", ...props.page("priority") },
          "Priority") }),
    ]),
    own.length === 0 ? h("div", { className: "pj-first" }, [
      note("p", "A project is one thing you want done. AFClaude keeps at it over as many nights as it takes.", {},
        "Name something you want done, and AFClaude works on it while you are away."),
      create,
    ]) : null,
    h("ul", { className: "pj-list" }, data.projects.map((project) => h(Row, {
      key: project.id, project, data,
      position: project.background === null ? ++position : null,
      link: props.link(project.id),
      onCarry: (from) => props.onCarry(project.id, from),
    }))),
    own.length === 0 ? null : create,
  ]);
}

export function Projects(props: ProjectsProps) {
  const root = useRef<HTMLDivElement | null>(null);
  const project = props.open === null ? undefined : props.data.projects.find((item) => item.id === props.open);
  const onCarry = (id: string, from: CarryFrom): void => {
    const color = props.data.projects.find((item) => item.id === id)?.color;
    if (color !== undefined) carryColor(from, color, () => root.current?.querySelector(".pj-head") ?? null);
  };
  const content = props.open === NEW_PATH && mayCreate(props.data)
    ? h(NewProjectForm, { link: props.link(null), onCreate: (made) => props.onCreated(props.actions.create(made)) })
    : project !== undefined
      ? h(ProjectPage, { key: project.id, project, data: props.data, back: props.link(null), page: props.page,
        actions: props.actions })
      : h(List, { ...props, onCarry });
  return h("div", { ref: root, className: "pj" }, content);
}
