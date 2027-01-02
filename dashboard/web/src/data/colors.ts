// The colours and what is kept per person in the real app (docs/phase7_plan.md §3.4b): those for everyone and the
// reader's own, read once after the sign-in and kept while it lasts, every change written. The projects' colours on
// the pages are the server's (it gives each reader theirs); the meaning colours are put on the page from here.
import { useEffect, useState } from "preact/hooks";
import type { ConfirmStepUp } from "../accountPage.ts";
import type { ApiResult, Client } from "../api/client.ts";
import type { ColorsResponse, ShareRequest } from "../api/types.gen.ts";
import { DEFAULT_CHECKS, type CheckId } from "../colorMath.ts";
import { mayEditShared, type Colors, type RoleChoices } from "../palette.ts";
import type { Project, Role } from "../views/types.ts";
import { readAgain } from "./load.ts";
import { write } from "./write.ts";

export const NOT_SAVED = "This couldn't be saved. It is still on your screen; choose it again to save it.";
export const NOT_READ = "The colours";

export function colorsOf(read: ColorsResponse): Colors {
  const painted = (list: ColorsResponse["meanings"]): RoleChoices =>
    Object.fromEntries(list.map((one) => [one.id, one.color]));
  return {
    onlyMe: read.mine.own_colors,
    shared: painted(read.meanings),
    checks: (read.checks as readonly CheckId[] | null) ?? DEFAULT_CHECKS,
    own: {
      roles: painted(read.mine.meanings),
      projects: Object.fromEntries(read.mine.projects.map((one) => [String(one.id), one.color])),
      ...(read.mine.checks === null ? {} : { checks: read.mine.checks as readonly CheckId[] }),
    },
  };
}

/** The projects with their colours for everyone. */
export const sharedProjects = (read: ColorsResponse): readonly Project[] => read.projects.map((project) => ({
  id: String(project.id), name: project.name, color: project.color, highlighted: project.highlighted,
  canWrite: project.can_write, current: false, threads: [] }));

/** What of a change is one's own (a preference each) and what everyone sees (one write). */
export function changesOf(before: Colors, next: Colors): { readonly own: readonly (readonly [string, boolean | string
    | readonly string[] | null])[]; readonly meanings: ShareRequest["meanings"];
    readonly checks: readonly string[] | null } {
  const changed = (one: object, other: object): string[] => [...new Set([...Object.keys(one), ...Object.keys(other)])]
    .filter((key) => (one as Record<string, string>)[key] !== (other as Record<string, string>)[key]);
  const own: [string, boolean | string | readonly string[] | null][] = [];
  if (next.onlyMe !== before.onlyMe) own.push(["own_colors", next.onlyMe]);
  for (const id of changed(before.own.roles, next.own.roles)) {
    own.push([`color:role:${id}`, (next.own.roles as Record<string, string>)[id] ?? null]);
  }
  for (const id of changed(before.own.projects, next.own.projects)) {
    own.push([`color:project:${id}`, next.own.projects[id] ?? "shared"]);
  }
  if (next.own.checks !== before.own.checks) own.push(["checks", next.own.checks ?? null]);
  return { own,
    meanings: changed(before.shared, next.shared)
      .map((id) => ({ id, color: (next.shared as Record<string, string>)[id] ?? null })),
    checks: next.checks === before.checks ? null : next.checks };
}

export interface ColorsState {
  readonly read: ColorsResponse;
  readonly colors: Colors;
  /** With the colours for everyone. */
  readonly projects: readonly Project[];
  readonly said: string | null;
  /** Projects still to be asked about at this visit (D-557): those new when it began. */
  readonly ask: readonly string[];
}

export class ColorsStore {
  state: ColorsState | null = null;
  /** The set-up's guide was never finished, as this visit began (D-526, D-624). */
  welcome = false;
  private readonly listeners = new Set<() => void>();
  private tail: Promise<void> = Promise.resolve();
  private waiting = 0;
  private version = 0;
  /** Counts the writes: a read that one overtook is not taken on. */
  private written = 0;
  private readonly client: Client;
  private readonly onSignedOut: () => void;
  private readonly confirm: ConfirmStepUp | undefined;

  constructor(client: Client, onSignedOut: () => void, confirm?: ConfirmStepUp) {
    this.client = client;
    this.onSignedOut = onSignedOut;
    this.confirm = confirm;
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private set(state: ColorsState): void {
    this.state = state;
    for (const listener of this.listeners) listener();
  }

  /** Reads them anew; kept as they are while a change of the reader's is still on its way. */
  async load(): Promise<ApiResult<ColorsResponse>> {
    const before = this.written;
    const result = await this.client.api.colors(null);
    if (result.ok && this.waiting === 0 && before === this.written) {
      const read = result.value;
      const first = this.state === null;
      if (first) this.welcome = !read.mine.guide_done;
      this.version = read.version;
      this.set({ read, colors: colorsOf(read), projects: sharedProjects(read), said: null,
        ask: first ? read.mine.ask.map(String) : this.state!.ask });
    } else if (!result.ok && result.code === "unauthenticated") this.onSignedOut();
    return result;
  }

  /** Takes a change of the colours on at once and writes what of it changed. */
  change(next: Colors, role: Role): Promise<void> {
    const state = this.state!;
    const diff = changesOf(state.colors, next);
    this.set({ ...state, colors: next, said: null });
    const writes = diff.own.map(([key, value]) => this.preference(key, value));
    // what everyone sees only for who may set it; anyone else's stays on their screen alone
    if (mayEditShared(role) && (diff.meanings.length > 0 || diff.checks !== null)) {
      writes.push(this.share([], diff.meanings, diff.checks));
    }
    return Promise.all(writes).then(() => undefined);
  }

  /** A project's colour for everyone. */
  shareProject(id: string, color: string | null): Promise<void> {
    const state = this.state!;
    this.set({ ...state, said: null, projects: state.projects.map((project) => project.id !== id ? project
      : { ...project, color: color ?? this.defaultOf(id) ?? project.color }) });
    return this.share([{ id: Number(id), color: color === this.defaultOf(id) ? null : color }], [], null);
  }

  defaultOf(id: string): string | undefined {
    return this.state?.read.projects.find((project) => String(project.id) === id)?.default_color;
  }

  preference(key: string, value: boolean | string | readonly string[] | null): Promise<void> {
    return this.queue(() => this.client.api.preference({ key, value }));
  }

  /** The popup for this project is over for this visit. */
  asked(id: string): void {
    const state = this.state!;
    this.set({ ...state, ask: state.ask.filter((other) => other !== id) });
  }

  private share(projects: ShareRequest["projects"], meanings: ShareRequest["meanings"],
      checks: readonly string[] | null): Promise<void> {
    return this.queue(async () => {
      const result = await this.client.api.colors_share({ version: this.version, projects, meanings, checks });
      if (result.ok) this.version = result.value.version;
      return result;
    }, async () => {
      // the next press is made against what is there now; what was chosen stays on the screen
      const now = await this.client.api.colors(null);
      if (now.ok) this.version = now.value.version;
    });
  }

  /** One write after the other: each names the version the one before left. */
  private queue(send: () => Promise<ApiResult<unknown>>, refused?: () => Promise<void>): Promise<void> {
    this.waiting += 1;
    this.written += 1;
    const run = async (): Promise<void> => {
      try {
        let conflict = false;
        await write({ send, otherwise: NOT_SAVED, onSignedOut: this.onSignedOut, confirm: this.confirm,
          done: () => readAgain(),
          failed: (line, code) => {
            conflict = code === "conflict";
            if (line !== null) this.set({ ...this.state!, said: line });
          } });
        if (conflict) await refused?.();
      } finally {
        this.waiting -= 1;
      }
    };
    this.tail = this.tail.then(run, run);
    return this.tail;
  }
}

/** The store's colours, read already, and every change of them. */
export function useColors(store: ColorsStore): ColorsState {
  const [state, setState] = useState(store.state!);
  useEffect(() => {
    const stop = store.subscribe(() => setState(store.state!));
    setState(store.state!);
    return stop;
  }, [store]);
  return state;
}
