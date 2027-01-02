// What a page reads (docs/phase6c_plan.md §3.7): fetched when it opens and, where asked for (Home, the top
// bar), again every minute while the tab is visible. Nothing is kept between pages, and a read that fails shows
// as failed: what an earlier one brought is never passed off as current (D-235).
import { useEffect, useState } from "preact/hooks";
import type { ApiResult } from "../api/client.ts";
import type { ErrorCode } from "../api/types.gen.ts";

/** How often Home and the top bar read again. */
export const REFRESH_MS = 60_000;
/** How often while something of the reader's is on its way (D-246). */
export const FAST_MS = 3_000;

/** The tab's visibility and its clock, so that a test can be both. */
export interface LiveEnv {
  visible(): boolean;
  onVisibility(listener: () => void): () => void;
  /** Returns how to stop it. */
  every(ms: number, tick: () => void): () => void;
  now(): number;
}

export const browserLive: LiveEnv = {
  visible: () => document.visibilityState === "visible",
  onVisibility: (listener) => {
    document.addEventListener("visibilitychange", listener);
    return () => document.removeEventListener("visibilitychange", listener);
  },
  every: (ms, tick) => {
    const timer = setInterval(tick, ms);
    return () => clearInterval(timer);
  },
  now: () => Date.now(),
};

export type Loaded<T> =
  | { readonly load: "loading" }
  | { readonly load: "failed"; readonly code: ErrorCode }
  | { readonly load: "ok"; readonly value: T };

export interface LoaderOptions<T = never> {
  readonly env: LiveEnv;
  /** Read again this often while visible; left out: once. */
  readonly every?: number | undefined;
  /** True of what was read: read again every FAST_MS, while visible, until it isn't. */
  readonly fast?: ((value: T) => boolean) | undefined;
  /** The server says nobody is signed in here any more. */
  readonly onSignedOut: () => void;
}

const open = new Set<() => void>();

/** Every page that is open reads again: something it shows was changed from elsewhere. */
export function readAgain(): void {
  for (const reload of open) reload();
}

export class Loader<T> {
  state: Loaded<T> = { load: "loading" };
  private readonly read: () => Promise<ApiResult<T>>;
  private readonly options: LoaderOptions<T>;
  private readonly listeners = new Set<(state: Loaded<T>) => void>();
  private stops: (() => void)[] = [];
  /** The latest read; an older one that answers late is dropped. */
  private latest = 0;
  private reading = false;
  private readAt = 0;

  constructor(read: () => Promise<ApiResult<T>>, options: LoaderOptions<T>) {
    this.read = read;
    this.options = options;
  }

  subscribe(listener: (state: Loaded<T>) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private readonly again = (): void => this.reload();

  start(): void {
    const { env, every, fast } = this.options;
    open.add(this.again);
    if (every !== undefined || fast !== undefined) {
      const due = (): void => {
        const wait = this.state.load === "ok" && fast?.(this.state.value) === true ? FAST_MS : every;
        if (wait !== undefined && env.visible() && !this.reading && env.now() - this.readAt >= wait) void this.fetch();
      };
      // coming back to the tab reads at once when a turn was missed while it was hidden
      this.stops = [env.every(fast === undefined ? every! : FAST_MS, due), env.onVisibility(due)];
    }
    void this.fetch();
  }

  /** Read now: the "try again" of a failed page, and after a change. */
  reload(): void {
    if (this.state.load === "failed") this.set({ load: "loading" });
    void this.fetch();
  }

  close(): void {
    open.delete(this.again);
    this.latest += 1;
    for (const stop of this.stops) stop();
    this.stops = [];
    this.listeners.clear();
  }

  private async fetch(): Promise<void> {
    const turn = ++this.latest;
    this.reading = true;
    this.readAt = this.options.env.now();
    let result: ApiResult<T>;
    try {
      result = await this.read();
    } catch (error) {
      // a bug (the client answers its refusals): said as failed, and left to the console
      if (turn === this.latest) {
        this.reading = false;
        this.set({ load: "failed", code: "internal" });
      }
      throw error;
    }
    if (turn !== this.latest) return;
    this.reading = false;
    if (result.ok) {
      this.set({ load: "ok", value: result.value });
      return;
    }
    this.set({ load: "failed", code: result.code });
    if (result.code === "unauthenticated") this.options.onSignedOut();
  }

  private set(state: Loaded<T>): void {
    this.state = state;
    for (const listener of this.listeners) listener(state);
  }
}

/** The state of one read of a page, and how to read again. `read` is taken when the page opens: a page whose
 * address changes what it reads renders under a key of that address. */
export function useLoaded<T>(read: () => Promise<ApiResult<T>>, options: LoaderOptions<T>):
    readonly [Loaded<T>, () => void] {
  const [loader] = useState(() => new Loader(read, options));
  const [state, setState] = useState(loader.state);
  useEffect(() => {
    const stop = loader.subscribe(setState);
    loader.start();
    return () => {
      stop();
      loader.close();
    };
  }, [loader]);
  return [state, () => loader.reload()];
}
