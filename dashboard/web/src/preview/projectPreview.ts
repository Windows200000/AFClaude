// What the preview does on the Projects pages: it changes its own made-up projects in memory. Messages go
// through the same stand-in as Home's.
import { useEffect, useState } from "preact/hooks";
import { DAYS } from "../views/hoursModel.ts";
import type { ProjectInfo, ProjectsActions, ProjectsData, Schedule } from "../views/projectTypes.ts";
import { applyAction, isSorting, sentFiles, type PreviewAction } from "./previewActions.ts";
import { projectSample, type ProjectsState } from "./projectSamples.ts";
import { sample } from "./samples.ts";

const SORT_MS = 1500;
/** How long a run started here lasts. */
const RUN_MS = 6000;

const asHome = (data: ProjectsData) => ({ ...sample("typical"), projects: data.projects });

export function applyMessage(data: ProjectsData, action: PreviewAction): ProjectsData {
  return { ...data, projects: applyAction(asHome(data), action).projects as readonly ProjectInfo[] };
}

export function change(data: ProjectsData, id: string, to: (project: ProjectInfo) => ProjectInfo): ProjectsData {
  return { ...data, projects: data.projects.map((project) => project.id === id ? to(project) : project) };
}

/** The next of the chosen nights, at 23:00 by the clock `now` is written in. */
export function nextNight(now: string, schedule: Schedule | null): string | null {
  if (schedule === null) return null;
  const day = new Date(`${now.slice(0, 10)}T12:00:00Z`);
  for (let ahead = 0; ahead < 8; ahead++) {
    const then = new Date(day.getTime() + ahead * 86_400_000);
    if (schedule.days.includes(DAYS[(then.getUTCDay() + 6) % 7]!)) {
      return `${then.toISOString().slice(0, 10)}T23:00:00${now.slice(19)}`;
    }
  }
  return null;
}

export function useProjectsPreview() {
  const [state, setState] = useState<ProjectsState>("typical");
  const [data, setData] = useState<ProjectsData>(() => projectSample("typical"));
  const message = (action: PreviewAction): void => setData((now) => applyMessage(now, action));
  useEffect(() => {
    if (!isSorting(asHome(data))) return undefined;
    const timer = setTimeout(() => message({ kind: "sorted" }), SORT_MS);
    return () => clearTimeout(timer);
  }, [data]);
  const set = (id: string, to: (project: ProjectInfo) => ProjectInfo): void => setData((now) => change(now, id, to));
  const actions: ProjectsActions = {
    send: (project, text, files) => message({ kind: "send", project, text, files: sentFiles(files) }),
    followUp: (project, thread, text, files) =>
      message({ kind: "followUp", project, thread, text, files: sentFiles(files) }),
    dismissThread: (project, thread) => message({ kind: "dismissThread", project, thread }),
    retry: (project, thread) => message({ kind: "retry", project, thread }),
    rename: (id, name) => set(id, (project) => ({ ...project, name })),
    describe: (id, about) => set(id, (project) => ({ ...project, about })),
    setPaused: (id, paused) => set(id, (project) => ({ ...project, paused })),
    runNow: (id) => {
      const before = data.projects.find((project) => project.id === id)?.activity ?? "turn";
      set(id, (project) => ({ ...project, activity: "working" }));
      setTimeout(() => set(id, (project) => ({ ...project, activity: before,
        background: project.background === null ? null : { ...project.background,
          last: { at: data.now, ok: true, text: "Ran at your press: all steps done." } } })), RUN_MS);
    },
    setPlace: (id, place) => set(id, (project) => ({ ...project, place })),
    setSchedule: (id, schedule) => set(id, (project) => ({ ...project, background: project.background === null
      ? null : { ...project.background, schedule, nextAt: nextNight(data.now, schedule) } })),
    setSteps: (id, steps) => set(id, (project) => ({ ...project,
      background: project.background === null ? null : { ...project.background, steps } })),
    decideSuggestion: (id, suggestion) => set(id, (project) => ({ ...project,
      suggestions: project.suggestions.filter((other) => other.id !== suggestion) })),
    create: (made) => {
      const id = `new-${data.projects.length}`;
      const project: ProjectInfo = {
        id, name: made.name, about: made.about, color: "#7c8894", current: false, threads: [], canWrite: true,
        ...(made.place === undefined ? {} : { place: made.place }),
        activity: "idle", paused: false, builtIn: false, phases: [], decisions: 0, highlighted: false, lately: [], goals: [], reports: [], suggestions: [],
        background: made.background ? { steps: made.steps?.length ? made.steps : ["Planned after your first message"],
          schedule: made.schedule ?? null, last: null, nextAt: nextNight(data.now, made.schedule ?? null),
          latestAfterDays: null } : null,
      };
      // before AFClaude's own project, which stays last
      setData((now) => ({ ...now, projects: [...now.projects.filter((other) => !other.builtIn), project,
        ...now.projects.filter((other) => other.builtIn)] }));
      return id;
    },
  };
  return {
    state,
    data,
    actions,
    show: (next: ProjectsState): void => {
      setState(next);
      setData(projectSample(next));
    },
    recolor: (id: string, color: string): void => set(id, (project) => ({ ...project, color })),
  };
}
