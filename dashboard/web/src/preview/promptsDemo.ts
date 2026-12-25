// The Prompts page over made-up data: the texts are invented and short, saving is kept in the page.
import { h } from "preact";
import { useState } from "preact/hooks";
import { PromptsPage, type PromptsActions, type PromptsData } from "../views/prompts.ts";
import type { Moment, Prompt, PromptProject, Variable } from "../views/promptsModel.ts";
import type { Role } from "../views/types.ts";

export const PROMPT_STATES = [
  { id: "changed", label: "two texts changed" },
  { id: "normal", label: "nothing changed" },
  { id: "save", label: "saving fails" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
  { id: "editor", label: "as an editor" },
  { id: "viewer", label: "as a viewer" },
] as const;
export type PromptState = typeof PROMPT_STATES[number]["id"];

export function promptsRole(state: PromptState): Role {
  return state === "editor" || state === "viewer" ? state : "owner";
}

export const VARIABLES: Readonly<Record<string, Variable>> = {
  reason: { what: "Why AFClaude started or went on", sample: "there is room left in this session" },
  progress: { what: "Where the last run stopped", sample: "The sign-in page is built, its tests are not." },
  reset: { what: "When the session's usage starts again", sample: "14:00" },
  remaining: { what: "How much of the session is left", sample: "35%" },
  handoff: { what: "The notes saved before the chat was cleared", sample: "Done: the form. Next: the tests." },
  tasks: { what: "The tasks of this session", sample: "Build the sign-in page" },
  message: { what: "What you wrote", sample: "Please start with the phone layout." },
  days: { what: "The number of days the review looks back", sample: "7" },
  notes_place: { what: "Where this project's progress notes are", sample: "the progress notes" },
  goals_place: { what: "Where this project's goals are", sample: "the goal list" },
  project_note: { what: "A line of your own for this project; empty leaves no line", sample: "" },
};

const make = (key: string, moment: Moment, name: string, what: string, usedBy: readonly string[],
  system: readonly string[], project: readonly string[], text: string): Prompt =>
  ({ key, moment, name, what, usedBy, system, project, text, override: null });

const RUN = "A task-manager going on";
const START = "A new task";
const STALL = "A chat that had stopped";
const SAVE = "Saving at the end of a session";
const AFTER = "After a chat was cleared";

export const PROMPTS: readonly Prompt[] = [
  make("project_start", "start", "First start of a project", "Gets Claude going on a project it has not seen.",
    [START], [], ["goals_place"], "Read {goals_place} first.\nThen make a short plan and begin with the first step."),
  make("nightly_task", "start", "A task due tonight", "Starts one task that was set for the night.",
    [START], ["tasks"], [], "These tasks are due tonight:\n{tasks}\nTake them one at a time."),
  make("continue", "go_on", "Carry on", "Sends Claude back to work when there is room again.",
    [RUN, STALL], ["reason", "progress"], [],
    "Carry on with your work: {reason}.\nLast time you got this far:\n{progress}\nCheck it still holds before you build on it."),
  make("fillup", "go_on", "One more go before the session end reset", "Asks for small work when a session still has room.",
    [RUN], ["reason", "progress", "remaining", "reset"], [],
    "You go on because {reason}.\n{remaining} of this session is left, until {reset}.\nPick small work that can be finished by then.\n{progress}"),
  make("compact_resume", "go_on", "After a cleared chat", "Hands the notes back to a fresh chat.",
    [AFTER], ["handoff"], [], "The chat was cleared. These are your notes:\n{handoff}\nGo on from there."),
  make("session_end_save", "end", "Save your notes", "Asks for notes before a session ends.",
    [SAVE], ["tasks"], ["notes_place"],
    "This session ends soon.\nWrite down what is done and what is left for: {tasks}.\nPut it in {notes_place}."),
  make("session_end_save_retry", "end", "Ask for the notes again", "Used when the first answer held no notes.",
    [SAVE], ["tasks"], [], "No notes arrived yet. Save them now for: {tasks}."),
  make("inbox_now", "messages", "A message to read at once", "Delivers what you wrote that can't wait.",
    [RUN], ["message"], [], "A message for you, answer it now:\n{message}"),
  make("inbox_notes", "messages", "Messages for the next run", "Delivers what you wrote that could wait.",
    [RUN, START], ["message"], [], "While you were away, this was written:\n{message}"),
  make("usage_review", "reviews", "Weekly look back", "Asks how the usage could have been spent better.",
    ["Usage review"], ["days"], [], "Look at the last {days} days.\nSay where time and usage were lost, and what to do about it."),
  make("manager", "rules", "Rules of a task-manager", "How the Claude that runs a project has to work.",
    [RUN, START, AFTER], [], ["goals_place", "notes_place", "project_note"],
    "You run this project and hand the work out.\nThe goals are in {goals_place}.\nKeep {notes_place} up to date.\n{project_note}\nAsk before you delete anything."),
  make("guard_respect", "rules", "Respect the safety checks", "Keeps Claude from working around a refusal.",
    [RUN, START, STALL, AFTER], [], [], "If a safety check refuses something, do not work around it.\nSay so and go on with the rest."),
];

const VALUES: readonly Readonly<Record<string, string>>[] = [
  { goals_place: "GOALS.md", notes_place: "PROGRESS.md", project_note: "Keep the pages fast on a phone." },
  { goals_place: "the wiki page “Plan”", notes_place: "the wiki page “Log”" },
];

export function promptProjects(projects: readonly { id: string; name: string; color: string;
  highlighted?: boolean }[]): PromptProject[] {
  return projects.map((project, at) => ({ id: project.id, name: project.name, color: project.color,
    highlighted: project.highlighted === true,
    values: VALUES[at % VALUES.length]! }));
}

/** Two edits: one still on today's default, one whose default changed since. */
function edited(at: string): Prompt[] {
  return PROMPTS.map((prompt) => {
    if (prompt.key === "continue") {
      return { ...prompt, override: { defaultChanged: false, updatedAt: at,
        body: "Carry on with your work: {reason}.\nLast time you got this far:\n{progress}\nRun the tests before you build on it.\nKeep your answers short." } };
    }
    if (prompt.key === "session_end_save") {
      return { ...prompt, override: { defaultChanged: true, updatedAt: at,
        body: "This session ends soon.\nWrite down what is done and what is left for: {tasks}.\nName the files you changed.\nPut it in {notes_place}." } };
    }
    return prompt;
  });
}

export function promptsSample(state: PromptState, now: string, projects: readonly PromptProject[]): PromptsData {
  if (state === "loading" || state === "failed") return { load: state };
  return { load: "ok", variables: VARIABLES, projects, problem: null, done: null,
    prompts: state === "normal" ? PROMPTS : edited(new Date(Date.parse(now) - 3 * 86_400_000).toISOString()) };
}

export function PromptsDemo(props: { readonly state: PromptState; readonly now: string;
  readonly projects: readonly PromptProject[] }) {
  const [data, setData] = useState(() => promptsSample(props.state, props.now, props.projects));
  /** The prompt as it was before the last change, for Undo. */
  const [before, setBefore] = useState<Prompt | null>(null);
  const put = (next: Prompt, what: string, previous: Prompt | null): void => {
    setBefore(previous);
    setData((current) => current.load !== "ok" ? current : { ...current, problem: null,
      done: { key: next.key, what },
      prompts: current.prompts.map((prompt) => prompt.key === next.key ? next : prompt) });
  };
  const change = (key: string, body: string | null, what: string): boolean => {
    const prompt = data.load === "ok" ? data.prompts.find((item) => item.key === key) : undefined;
    if (prompt === undefined) return false;
    if (props.state === "save") {
      setData((current) => current.load !== "ok" ? current : { ...current, done: null, problem: { key,
        text: "Not saved: the server did not answer. Your text is still here, try again." } });
      return false;
    }
    put({ ...prompt, override: body === null || body === prompt.text ? null
      : { body, defaultChanged: false, updatedAt: props.now } }, what, prompt);
    return true;
  };
  const actions: PromptsActions = {
    save: (key, body) => Promise.resolve(change(key, body, "Saved")),
    reset: (key) => Promise.resolve(change(key, null, "Back to the default")),
    undo: () => {
      if (before !== null) put(before, "Undone", null);
    },
    dismiss: () => setData((current) => current.load !== "ok" ? current
      : { ...current, problem: null, done: null }),
    reload: () => setData(promptsSample("changed", props.now, props.projects)),
  };
  return h(PromptsPage, { data, actions });
}
