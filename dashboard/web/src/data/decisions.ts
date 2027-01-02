// Decisions (docs/phase6c_plan.md §4.3, §5 S6): views/decisions.ts over `decisions` and `decision`. The list comes
// first, without the entries' text; an entry is read when it is opened; the search is the server's. The tidy-up
// suggestions come with it (data/tidy.ts). Of the writes only their yes, no and undo work yet: every other press
// that would write says so, with what was typed, and changes nothing.
import { h, type VNode } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import type { ApiResult } from "../api/client.ts";
import type { DecisionItem, DecisionResponse, DecisionsResponse, TidyResponse } from "../api/types.gen.ts";
import { href } from "../router.ts";
import { BARE, type Decision, type DecisionId, type DecisionsActions, type DecisionsData,
  type Found } from "../views/decisionModel.ts";
import { Decisions } from "../views/decisions.ts";
import type { Role } from "../views/types.ts";
import { useLoaded, type Loaded } from "./load.ts";
import type { Screen } from "./screen.ts";
import { NOT_DECIDED, projectNumber, readTidy, tidyOf } from "./tidy.ts";
import { write } from "./write.ts";

/** How long the typing rests before the search is sent. */
export const SEARCH_AFTER_MS = 200;
export const UNBUILT = "This isn't built yet. Nothing was changed.";

const key = (project: number | null): string | null => project === null ? null : String(project);
const who = (by: string, you: boolean): Decision["by"] => ({ name: by === "you" ? "You" : by, you });

/** A list entry: what the page shows before it is opened. */
export function listed(item: DecisionItem): Decision {
  return { ...BARE, id: item.id, title: item.title, words: "", by: who(item.by, item.you), project: key(item.project),
    at: item.at, topics: item.topics, keywords: item.keywords, proposed: item.proposed,
    ...(item.replaced === null ? {} : { replaced: item.replaced }) };
}

/** An entry in full; `item`: what the list already says of it. */
export function full(entry: DecisionResponse, item: Decision | undefined): Decision {
  return { ...BARE, ...(item?.replaced === undefined ? {} : { replaced: item.replaced }), id: entry.id,
    title: entry.title, words: entry.words, also: entry.also.map((quote) => ({ ...quote, at: null })),
    rule: entry.rule, reading: entry.reading, scope: entry.scope, by: who(entry.by, entry.you),
    project: key(entry.project), keywords: entry.keywords, topics: entry.topics, source: entry.source,
    status: entry.status, supersedes: entry.supersedes, proposed: entry.proposed, confirmed: entry.confirmed,
    before: entry.before, changed: entry.changed, at: entry.at,
    lines: entry.lines.map((line) => ({ ...line, project: key(line.project) })) };
}

/** What is known of an opened entry. */
export type Opened = Decision | "loading" | "failed";

export interface PageState {
  readonly list: Loaded<DecisionsResponse>;
  readonly entries: Readonly<Record<DecisionId, Opened>>;
  readonly tidy?: Loaded<TidyResponse>;
  readonly found?: Found;
  readonly notice?: DecisionsData["notice"];
}

export function decisionsData(state: PageState, role: Role, timeZone: string, now: string): DecisionsData {
  const { list, entries, tidy } = state;
  // the page is one: with its suggestions missing it would say that nothing is being tidied
  const load = [list.load, tidy?.load].includes("failed") ? "failed"
    : [list.load, tidy?.load].includes("loading") ? "loading" : "ok";
  const value = list.load === "ok" ? list.value : { projects: [], items: [] };
  const decisions = value.items.map((item) => {
    const base = listed(item);
    const opened = entries[item.id];
    return opened === undefined ? base : typeof opened === "string" ? { ...base, load: opened } : opened;
  });
  return { now, timeZone, role, decisions, changes: [], talks: {}, run: null, fixes: {}, done: null,
    projects: value.projects.map((project) => ({ id: String(project.id), name: project.name, color: project.color,
      highlighted: project.highlighted, canWrite: project.can_write, current: false, threads: [] })),
    ...(load === "ok" ? {} : { load }),
    ...(tidy?.load === "ok" ? { tidy: tidyOf(tidy.value) } : {}),
    ...(state.found === undefined ? {} : { found: state.found }),
    ...(state.notice === undefined ? {} : { notice: state.notice }) };
}

type Read = (params: { readonly before?: string }) => Promise<ApiResult<DecisionsResponse>>;

/** Every page of the list, one after the other; the first refusal is the answer. */
export async function readAll(read: Read): Promise<ApiResult<DecisionsResponse>> {
  let result = await read({});
  while (result.ok && result.value.next_before !== null) {
    const next = await read({ before: result.value.next_before });
    if (!next.ok) return next;
    result = { ok: true, value: { ...next.value, items: [...result.value.items, ...next.value.items] } };
  }
  return result;
}

export function found(text: string, result: ApiResult<DecisionsResponse>): Found {
  if (!result.ok) return { text, state: "failed", ids: [], hits: {}, total: 0 };
  return { text, state: "ok", total: result.value.total, ids: result.value.items.map((item) => item.id),
    hits: Object.fromEntries(result.value.items.map((item) => [item.id, item.hits])) };
}

export const screen: Screen = ({ ctx }) => {
  const [list, reload] = useLoaded(() => readAll((params) => ctx.client.api.decisions(null, params)),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  const [tidy, reloadTidy] = useLoaded(() => readTidy((params) => ctx.client.api.tidy(null, params)),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  const reloadAll = (): void => {
    reload();
    reloadTidy();
  };
  const [entries, setEntries] = useState<PageState["entries"]>({});
  const [answer, setAnswer] = useState<Found>();
  const [notice, setNotice] = useState<PageState["notice"]>();
  const search = useRef<{ turn: number; timer?: ReturnType<typeof setTimeout> }>({ turn: 0 });
  useEffect(() => () => clearTimeout(search.current.timer), []);
  const open = async (id: DecisionId): Promise<void> => {
    const held = entries[id];
    if (held !== undefined && held !== "failed") return;
    setEntries((all) => ({ ...all, [id]: "loading" }));
    const result = await ctx.client.api.decision(null, { id });
    const item = list.load === "ok" ? list.value.items.find((one) => one.id === id) : undefined;
    setEntries((all) => ({ ...all, [id]: result.ok ? full(result.value, item && listed(item)) : "failed" }));
    if (!result.ok && result.code === "unauthenticated") ctx.onSignedOut();
  };
  const look = (text: string): void => {
    const turn = ++search.current.turn;
    clearTimeout(search.current.timer);
    if (text.trim() === "") {
      setAnswer(undefined);
      return;
    }
    setAnswer({ text, state: "loading", ids: [], hits: {}, total: 0 });
    search.current.timer = setTimeout(async () => {
      const result = await ctx.client.api.decisions(null, { q: text });
      // an older search that answers late is dropped
      if (turn !== search.current.turn) return;
      setAnswer(found(text, result));
      if (!result.ok && result.code === "unauthenticated") ctx.onSignedOut();
    }, SEARCH_AFTER_MS);
  };
  /** A press that would write: said where it was pressed, with what was typed so that it isn't lost. */
  const unbuilt = (id: DecisionId | null, typed?: string): void =>
    setNotice({ id, words: typed === undefined ? UNBUILT : `${UNBUILT} What you wrote: “${typed}”` });
  /** Yes, no or undo on a tidy-up suggestion. Refused, the page reads again too: someone else may have decided,
   * or an entry changed since. */
  const decideTidy = (project: string, id: number, press: "approve" | "reject" | "undo"): void => {
    setNotice(undefined);
    const again = (): void => {
      setEntries({});              // an opened entry may read differently now
      reloadAll();
    };
    void write({ send: () => ctx.client.api.tidy_decide({ press }, { project: projectNumber(project), n: id }),
      otherwise: NOT_DECIDED, onSignedOut: ctx.onSignedOut, confirm: ctx.confirm, done: again,
      failed: (line) => {
        again();
        if (line !== null) setNotice({ id: null, words: line });
      } });
  };
  const actions: DecisionsActions = {
    open: (id) => void open(id),
    search: look,
    reload: reloadAll,
    add: (_project, words) => unbuilt(null, words),
    talk: (id, text) => unbuilt(id, text),
    revert: (id) => unbuilt(id),
    close: () => undefined,           // nothing was written to an entry, so there is nothing to put away
    settle: () => unbuilt(null),
    confirm: (id) => unbuilt(id),
    fix: () => unbuilt(null),
    retry: (id) => unbuilt(id),
    take: (id) => unbuilt(id),
    word: (id) => unbuilt(id),
    keep: (id) => unbuilt(id),
    takeAll: () => unbuilt(null),
    undo: () => unbuilt(null),
    tidyStart: () => unbuilt(null),
    tidyDecide: (project, id, accept) => decideTidy(project, id, accept ? "approve" : "reject"),
    tidyUndo: (project, id) => decideTidy(project, id, "undo"),
    offerAnswer: () => unbuilt(null),
    global: (id) => unbuilt(id),
  };
  const data = decisionsData({ list, tidy, entries, ...(answer === undefined ? {} : { found: answer }),
    ...(notice === undefined ? {} : { notice }) }, ctx.role, ctx.timeZone, new Date(ctx.live.now()).toISOString());
  // which project is open is in the address (D-555); "" is the one for all projects
  const base = href("decisions");
  return h(Decisions, { data, actions,
    open: ctx.path.startsWith(`${base}/`) ? ctx.path.slice(base.length + 1) : null,
    onShow: (project) => {
      setNotice(undefined);
      ctx.go(project === null ? base : `${base}/${project}`);
    } }) as VNode;
};
