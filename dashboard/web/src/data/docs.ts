// A project's documents (docs/phase6c_plan.md §4.4, §5 S7b): read when one is opened and shown within the
// project's page (data/projects.ts), no address of their own. The server sends a long one in pages, its end
// first; all of them are read.
import { h, type ComponentChildren } from "preact";
import type { ApiResult, Client } from "../api/client.ts";
import type { DocResponse } from "../api/types.gen.ts";
import { documentParts } from "../views/document.ts";
import { LoadState } from "../views/loadState.ts";
import { useLoaded } from "./load.ts";
import type { ScreenContext } from "./screen.ts";

export const LEFT_OUT: Readonly<Record<NonNullable<DocResponse["left_out"]>, string>> = {
  large: "This file is left out: it is larger than 512 KiB.",
  text: "This file is left out: it is not text.",
  unreadable: "This file is left out: it could not be read.",
  cap: "This file is left out: a project keeps at most 400 files.",
};

export interface Read {
  readonly leftOut: DocResponse["left_out"];
  readonly nodes: DocResponse["nodes"];
}

/** Every page of a document, in its order; the first refusal is the answer. */
export async function readDocument(api: Client["api"], project: number, name: string): Promise<ApiResult<Read>> {
  const pages: DocResponse["nodes"][] = [];
  let before: number | null = null;
  let leftOut: DocResponse["left_out"] = null;
  do {
    const result: ApiResult<DocResponse> = await api.project_doc(null, { project, name, before });
    if (!result.ok) return result;
    pages.unshift(result.value.nodes);
    leftOut = result.value.left_out;
    before = result.value.next_before;
  } while (before !== null);
  return { ok: true, value: { leftOut, nodes: pages.flat() } };
}

export function documentBody(read: Read): ComponentChildren {
  return h("div", { className: "pp-article" },
    read.leftOut === null ? documentParts(read.nodes) : h("p", null, LEFT_OUT[read.leftOut]));
}

export function DocumentBody(props: { readonly ctx: ScreenContext; readonly project: number; readonly name: string }) {
  const { ctx, project, name } = props;
  const [loaded, reload] = useLoaded(() => readDocument(ctx.client.api, project, name),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  return loaded.load === "ok" ? h("div", null, documentBody(loaded.value))
    : h(LoadState, { load: loaded.load, what: "The document", onRetry: reload });
}
