// Prompts (docs/phase6c_plan.md §4.12, §5 S14): views/prompts.ts over the pages of `prompts`. Reading only:
// saving and going back say that they aren't built (phase 7). The server decides who gets which texts and whose
// project values (D-197).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { PromptOut, PromptProjectOut, PromptsResponse, VariableOut } from "../api/types.gen.ts";
import { PromptsPage, type PromptsActions, type PromptsData } from "../views/prompts.ts";
import type { Moment, Prompt, PromptProject, Variable } from "../views/promptsModel.ts";
import { useLoaded } from "./load.ts";
import { UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export interface Read {
  readonly first: PromptsResponse;
  readonly projects: readonly PromptProjectOut[];
}

/** Every page of the projects' values; the texts come with the first. The first refusal is the answer. */
export async function readPrompts(api: Client["api"]): Promise<ApiResult<Read>> {
  let first: PromptsResponse | null = null;
  const projects: PromptProjectOut[] = [];
  let before: number | null = null;
  for (;;) {
    const result: ApiResult<PromptsResponse> = await api.prompts(null, { before });
    if (!result.ok) return result;
    first ??= result.value;
    projects.push(...result.value.projects);
    if (result.value.next_before === null) return { ok: true, value: { first, projects } };
    before = result.value.next_before;
  }
}

function variables(read: readonly VariableOut[]): Record<string, Variable> {
  const of = (item: VariableOut): Variable => ({ what: item.what, sample: item.sample,
    ...(item.example === null ? {} : { example: item.example }) });
  const found: Record<string, Variable> = {};
  for (const item of read) if (item.prompt === null) found[item.name] = of(item);
  for (const item of read) {
    const base = found[item.name];
    if (item.prompt !== null && base !== undefined) found[item.name] = { ...base, in: { ...base.in, [item.prompt]: of(item) } };
  }
  return found;
}

function prompt(item: PromptOut): Prompt {
  return { key: item.key, moment: item.moment as Moment, name: item.name, what: item.what, system: item.system,
    project: item.project, usedBy: item.used_by, text: item.text, replaced: item.replaced,
    override: item.override === null ? null : { body: item.override.body, fits: item.override.fits,
      defaultChanged: item.override.default_changed, updatedAt: item.override.updated_at } };
}

const project = (item: PromptProjectOut): PromptProject => ({ id: String(item.id), name: item.name, color: item.color,
  highlighted: item.highlighted, values: Object.fromEntries(item.values.map((value) => [value.name, value.value])) });

export function promptsData(read: Read, problem: Extract<PromptsData, { load: "ok" }>["problem"]): PromptsData {
  return { load: "ok", readOnly: read.first.read_only, prompts: read.first.prompts.map(prompt),
    variables: variables(read.first.variables),
    projects: [...read.projects].sort((a, b) => a.rank - b.rank).map(project), problem, done: null };
}

function View(props: { readonly read: Read; readonly reload: () => void }) {
  const [problem, setProblem] = useState<Extract<PromptsData, { load: "ok" }>["problem"]>(null);
  const no = (key: string): Promise<boolean> => {
    setProblem({ key, text: UNBUILT });
    return Promise.resolve(false);
  };
  const actions: PromptsActions = { save: no, reset: no, undo: () => undefined, dismiss: () => setProblem(null),
    reload: props.reload };
  return h(PromptsPage, { data: promptsData(props.read, problem), actions });
}

function PromptsScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => readPrompts(ctx.client.api),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { read: loaded.value, reload }));
  // the page draws its own loading and failed states
  const nothing = (): Promise<boolean> => Promise.resolve(false);
  return h(Fragment, null, h(PromptsPage, { data: { load: loaded.load },
    actions: { save: nothing, reset: nothing, undo: () => undefined, dismiss: () => undefined, reload } }));
}

export const screen: Screen | null = PromptsScreen;
