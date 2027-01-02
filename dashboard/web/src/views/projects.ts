// The Projects page (16_pages.md "Projects"): every project as a block in its own colour, in the order of
// Priority (highlighted ones on top, D-503), the repeating ones two abreast below (D-506), New beside the
// heading (D-507); and the way to one project's page.
import { h } from "preact";
import { join, kw, say } from "../glossary.ts";
import { forYou, nextText, standing, steps, workingLine } from "./projectParts.ts";
import { NewProjectForm } from "./projectNew.ts";
import { ProjectPage } from "./projectPage.ts";
import { mayCreate, mayManage, progress, type ProjectInfo, type ProjectsActions, type ProjectsData }
  from "./projectTypes.ts";
import { WhenText } from "./parts.ts";
import { Block, BlockButton, Blocks, Chip, PageHead } from "./shapes.ts";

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
  /** A link to another page of the app; `at` opens one project there (D-555). */
  readonly page: (name: "colors" | "decisions" | "people", at?: string) => LinkProps;
  /** Goes to the new project's page. */
  readonly onCreated: (id: string) => void;
  readonly actions: ProjectsActions;
}

interface ItemProps {
  readonly project: ProjectInfo;
  readonly data: ProjectsData;
  readonly link: LinkProps;
  readonly actions: ProjectsActions;
}

/** "1 for you", else nothing; "Paused" as a word, since the drained block already shows it. */
function status(project: ProjectInfo, rest: string | null) {
  const asked = forYou(project);
  const word = project.paused ? "Paused" : rest;
  if (asked === 0 && word === null) return undefined;
  return [
    asked === 0 ? null : h(Chip, { key: "asked", tone: "wait", children: `${asked} for you` }),
    word === null ? null : h("span", { key: "word", className: "pl-word" }, word),
  ];
}

function ProjectBlock(props: ItemProps) {
  const { project } = props;
  const { done, total } = progress(project.phases);
  const working = project.activity === "working" && !project.paused;
  const next = nextText(project.phases, props.data);
  return h(Block, {
    project,
    name: project.name,
    tip: join([`Opens ${project.name}.`, standing(project)]),
    link: props.link,
    look: project.paused ? "drained" : "full",
    size: working ? "large" : "plain",
    marked: project.highlighted === true,
    status: status(project, project.activity === "idle" && total === 0 ? "Nothing to do" : null),
    line: working ? workingLine(project) : undefined,
    steps: steps(project.phases, working),
    stepsAfter: [h("b", { key: "count" }, `${done}/${total}`),
      next === null ? null : h("span", { key: "next" }, next)],
  });
}

/** When it runs next, or what stands in the way of saying so. */
function nextRun(project: ProjectInfo, data: ProjectsData) {
  const background = project.background!;
  if (project.paused) return "Paused";
  if (project.activity === "working") return "Running…";
  if (background.last?.ok === false) return h(Chip, { tone: "error", children: "Failed" });
  if (background.schedule === null || background.nextAt === null) return "On press";
  return h(WhenText, { at: background.nextAt, clock: { now: data.now, timeZone: data.timeZone } });
}

function RepeatingBlock(props: ItemProps) {
  const { project, data, actions } = props;
  const running = project.activity === "working" && !project.paused;
  return h(Block, {
    project,
    name: project.name,
    tip: join([`Opens ${project.name}, which repeats the same steps.`, standing(project)]),
    link: props.link,
    look: project.paused ? "drained" : "full",
    marked: project.highlighted === true,
    status: forYou(project) === 0 ? undefined : h(Chip, { tone: "wait", children: `${forYou(project)} for you` }),
    foot: nextRun(project, data),
    buttons: mayManage(data, project) ? h(BlockButton, {
      label: running ? "Running" : "Run",
      spot: "run",
      lasting: running,
      tip: project.paused ? "It is paused: switch it on in its page first."
        : running ? "It is running already."
          : "Starts it straight away, outside the set hours. It uses your Claude usage.",
      disabled: project.paused || running,
      onPress: () => actions.runNow(project.id),
    }) : undefined,
  });
}

/** Highlighted ones first, the others in the order they are worked (D-503). */
const ordered = (projects: readonly ProjectInfo[]): readonly ProjectInfo[] =>
  [...projects.filter((project) => project.highlighted === true),
    ...projects.filter((project) => project.highlighted !== true)];

function List(props: ProjectsProps) {
  const { data, actions } = props;
  const all = ordered(data.projects);
  const own = all.filter((project) => project.background === null);
  const repeating = all.filter((project) => project.background !== null);
  const first = data.projects.every((project) => project.builtIn);
  const item = (project: ProjectInfo) => ({ key: project.id, project, data, actions, link: props.link(project.id) });
  return h("div", { className: "pl" }, [
    h(PageHead, {
      title: "Projects",
      tip: say`Your projects, in the order they are worked on. What you ${kw("highlight", "highlighted")} is on top.`,
      ...(mayCreate(data) ? { action: { label: "New",
        tip: "Gives AFClaude something new to work on: a name, what it is for, and a colour.",
        link: props.link(NEW_PATH) } } : {}),
    }),
    first && mayCreate(data) ? h(Blocks, { kind: "column" }, h(Block, {
      project: null,
      name: "Your first project",
      tip: "Name something you want done, and AFClaude works on it while you are away.",
      link: props.link(NEW_PATH),
      look: "drained",
      size: "large",
    })) : null,
    own.length === 0 ? null : h(Blocks, { kind: "stack" }, own.map((project) => h(ProjectBlock, item(project)))),
    repeating.length === 0 ? null : h("h2", { key: "repeating", className: "pl-group" }, "Repeating"),
    repeating.length === 0 ? null
      : h(Blocks, { kind: "pairs" }, repeating.map((project) => h(RepeatingBlock, item(project)))),
  ]);
}

export function Projects(props: ProjectsProps) {
  const project = props.open === null ? undefined : props.data.projects.find((item) => item.id === props.open);
  const content = props.open === NEW_PATH && mayCreate(props.data)
    ? h(NewProjectForm, { link: props.link(null),
      places: props.data.role === "owner" ? props.data.places : undefined, onCreate: (made) => {
        const result = props.actions.create(made);
        if (typeof result !== "string") return result;
        props.onCreated(result);
        return undefined;
      } })
    : project !== undefined
      ? h(ProjectPage, { key: project.id, project, data: props.data, back: props.link(null), page: props.page,
        actions: props.actions })
      : h(List, props);
  return h("div", { className: "pj" }, content);
}
