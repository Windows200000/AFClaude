// The postbox (D-634): views/postbox.ts over `postbox`, read every REFRESH_MS; swiping an entry away writes
// `postbox_put_away`, for this reader alone. What the reader may see is the server's matter.
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { PostboxResponse, PostEntryOut } from "../api/types.gen.ts";
import type { PostboxProps } from "../views/postbox.ts";
import type { PostEntry } from "../views/types.ts";
import { REFRESH_MS, useLoaded, type Loaded } from "./load.ts";
import { readAll } from "./projects.ts";
import type { ScreenContext } from "./screen.ts";
import { write } from "./write.ts";

export const READING = "Reading what others did.";
export const UNREAD = "What others did could not be read. It is tried again within a minute.";
export const NOT_PUT_AWAY = "That could not be put away. Nothing was changed.";

export type PostboxHook = (ctx: ScreenContext) => PostboxProps;

export interface Post {
  readonly items: readonly PostEntryOut[];
  readonly projects: PostboxResponse["projects"];
}

export async function readPostbox(api: Client["api"]): Promise<ApiResult<Post>> {
  let projects: PostboxResponse["projects"] = [];
  const found = await readAll<PostboxResponse>((before) => api.postbox(null, { before }), (page) => {
    projects = page.projects;
    return page.items;
  });
  return found.ok ? { ok: true, value: { items: found.value as PostEntryOut[], projects } } : found;
}

export function postEntry(entry: PostEntryOut): PostEntry {
  return { id: String(entry.id), who: entry.who, what: entry.what,
    project: entry.project === null ? null : String(entry.project), at: entry.at, title: entry.title,
    ...(entry.change === null ? {} : { change: entry.change }),
    ...(entry.answer === null ? {} : { answer: entry.answer }) };
}

/** `gone`: swiped away here and not yet left out by a read. */
export function postboxShows(loaded: Loaded<Post>, gone: ReadonlySet<string>, failed: boolean):
    Pick<PostboxProps, "entries" | "projects" | "line"> {
  const post = loaded.load === "ok" ? loaded.value : null;
  const line = loaded.load === "loading" ? READING : loaded.load === "failed" ? UNREAD
    : failed ? NOT_PUT_AWAY : undefined;
  return {
    entries: (post?.items ?? []).map(postEntry).filter((entry) => !gone.has(entry.id)),
    projects: (post?.projects ?? []).map((project) => ({ id: String(project.id), name: project.name,
      color: project.color, highlighted: project.highlighted })),
    ...(line === undefined ? {} : { line }),
  };
}

function usePostbox(ctx: ScreenContext): PostboxProps {
  const [loaded, reload] = useLoaded(() => readPostbox(ctx.client.api),
    { env: ctx.live, every: REFRESH_MS, onSignedOut: ctx.onSignedOut });
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const [failed, setFailed] = useState(false);
  const dismiss = (id: string): void => {
    setFailed(false);
    setGone((old) => new Set([...old, id]));
    void write({ send: () => ctx.client.api.postbox_put_away({ id: Number(id) }), otherwise: NOT_PUT_AWAY,
      onSignedOut: ctx.onSignedOut, failed: () => {
        setFailed(true);
        setGone((old) => new Set([...old].filter((other) => other !== id)));
        reload();
      } });
  };
  return { ...postboxShows(loaded, gone, failed), clock: { now: new Date(ctx.live.now()).toISOString(),
    timeZone: ctx.timeZone }, link: ctx.link, onDismiss: dismiss };
}

export const usePost: PostboxHook = usePostbox;
