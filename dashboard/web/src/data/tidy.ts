// The tidy-up part of the Decisions page (views/tidy.ts) over `tidy` and `tidy_decide` (D-706 to D-728). Starting a
// tidy-up and its offer have no server yet.
import type { ApiResult } from "../api/client.ts";
import type { TidyItem, TidyResponse } from "../api/types.gen.ts";
import { FOR_ALL } from "../views/decisionModel.ts";
import type { Suggestion, Tidy } from "../views/tidyModel.ts";

export const NOT_DECIDED = "That didn't work. Try again.";

/** The section's name on the page, and its number in the address of a press (0: for all projects). */
const keyOf = (project: number | null): string => project === null ? FOR_ALL : String(project);
export const projectNumber = (key: string): number => key === FOR_ALL ? 0 : Number(key);

function suggestion(item: TidyItem): Suggestion {
  const { replaced_by, global_note, stale_why, decided_at, by_code, project: _, ...card } = item;
  return { ...card, replacedBy: replaced_by, globalNote: global_note, staleWhy: stale_why, decidedAt: decided_at,
    byCode: by_code };
}

export function tidyOf(value: TidyResponse): Record<string, Tidy> {
  return Object.fromEntries(value.sections.map((section) => [keyOf(section.project), { run: null,
    suggestions: value.items.filter((item) => item.project === section.project).map(suggestion),
    done: section.done, total: section.total, saved: section.saved, last: section.last }]));
}

type Read = (params: { readonly after?: number }) => Promise<ApiResult<TidyResponse>>;

/** Every page of the suggestions, one after the other; the first refusal is the answer. */
export async function readTidy(read: Read): Promise<ApiResult<TidyResponse>> {
  let result = await read({});
  while (result.ok && result.value.next_after !== null) {
    const next = await read({ after: result.value.next_after });
    if (!next.ok) return next;
    result = { ok: true, value: { ...next.value, items: [...result.value.items, ...next.value.items] } };
  }
  return result;
}
