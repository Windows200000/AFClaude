// History (docs/phase6c_plan.md §4.13, §5 S13): views/history.ts over `history`. Reading only: undoing comes
// later (phase 7b), so no change has the button. The server words each change, decides who sees it (D-620) and
// searches; the page asks it again as the words are typed.
import { Fragment, h, type VNode } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { HistoryItem, HistoryResponse } from "../api/types.gen.ts";
import { HistoryPage, type HistoryActions, type HistoryData } from "../views/history.ts";
import type { Change } from "../views/historyModel.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const NOT_YET = "Undoing comes later.";
export const PAGE = 50;
/** How long the typing has to rest before the server is asked. */
export const SEARCH_MS = 300;

export function change(item: HistoryItem): Change {
  return { id: String(item.id), at: item.at, actor: item.actor, say: item.say,
    project: item.project === null ? null : { id: String(item.project.id), name: item.project.name,
      color: item.project.color, highlighted: item.project.highlighted },
    detail: item.secret ? { kind: "secret" }
      : item.before === null || item.after === null ? { kind: "none" }
        : { kind: "values", before: item.before, after: item.after },
    undo: { can: false, why: NOT_YET }, undone: null, since: null };
}

/** Runs `run` after a while; returns how to call it off. */
export type Later = (ms: number, run: () => void) => () => void;

const browserLater: Later = (ms, run) => {
  const timer = setTimeout(run, ms);
  return () => clearTimeout(timer);
};

interface Deps {
  readonly api: Client["api"];
  readonly onSignedOut: () => void;
  readonly later?: Later;
}

/** The changes loaded so far, for one search. A read that fails shows the page as failed (D-235). */
export class HistoryList {
  data: HistoryData = { load: "loading" };
  private readonly deps: Deps;
  private readonly listeners = new Set<(data: HistoryData) => void>();
  private query = "";
  private next: number | null = null;
  private items: readonly HistoryItem[] = [];
  /** The latest read; an older one that answers late is dropped. */
  private latest = 0;
  private callOff: (() => void) | null = null;

  constructor(deps: Deps) {
    this.deps = deps;
  }

  subscribe(listener: (data: HistoryData) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  close(): void {
    this.latest += 1;
    this.callOff?.();
    this.listeners.clear();
  }

  reload(): Promise<void> {
    this.set({ load: "loading" });
    return this.read(null);
  }

  /** What is typed now; the server is asked once the typing rests. */
  search(text: string): void {
    this.callOff?.();
    this.callOff = (this.deps.later ?? browserLater)(SEARCH_MS, () => {
      if (text.trim() === this.query) return;
      this.query = text.trim();
      void this.read(null);
    });
  }

  older(): Promise<void> {
    if (this.next === null || this.data.load !== "ok" || this.data.fetching) return Promise.resolve();
    this.set({ ...this.data, fetching: true });
    return this.read(this.next);
  }

  private async read(before: number | null): Promise<void> {
    const turn = ++this.latest;
    const query = this.query;
    let result: ApiResult<HistoryResponse>;
    try {
      result = await this.deps.api.history(null, { limit: PAGE, before, q: query === "" ? null : query });
    } catch (error) {
      if (turn === this.latest) this.set({ load: "failed" });
      throw error;                          // a bug: said as failed, and left to the console
    }
    if (turn !== this.latest) return;
    if (!result.ok) {
      this.set({ load: "failed" });
      if (result.code === "unauthenticated") this.deps.onSignedOut();
      return;
    }
    this.items = before === null ? result.value.items : [...this.items, ...result.value.items];
    this.next = result.value.next_before;
    this.set({ load: "ok", changes: this.items.map(change), older: this.next !== null, fetching: false,
      query, stopped: result.value.stopped, undoing: {} });
  }

  private set(data: HistoryData): void {
    this.data = data;
    for (const listener of this.listeners) listener(data);
  }
}

function HistoryScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [list] = useState(() => new HistoryList({ api: ctx.client.api, onSignedOut: ctx.onSignedOut }));
  const [data, setData] = useState(list.data);
  useEffect(() => {
    const stop = list.subscribe(setData);
    void list.reload();
    return () => {
      stop();
      list.close();
    };
  }, [list]);
  const actions: HistoryActions = { reload: () => void list.reload(), older: () => void list.older(),
    search: (text) => list.search(text), undo: () => undefined };
  return h(Fragment, null, h(HistoryPage, { data, actions,
    clock: { now: new Date(ctx.live.now()).toISOString(), timeZone: ctx.timeZone } }));
}

export const screen: Screen | null = HistoryScreen;
