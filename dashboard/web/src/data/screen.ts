// What the real app gives a page's adapter (data/<page>.ts, docs/phase6c_plan.md §3.4, §3.7). An adapter reads
// its endpoints over `client` (data/load.ts), maps them to its view's props and answers the view's actions, so
// that a page is built in its own file alone.
import type { VNode } from "preact";
import type { ConfirmStepUp } from "../accountPage.ts";
import type { Client } from "../api/client.ts";
import { FILES } from "../api/types.gen.ts";
import type { ShellState } from "../shell.ts";
import type { BoardPage } from "../views/settingsBoard.ts";
import type { LinkProps } from "../views/projects.ts";
import type { Role } from "../views/types.ts";
import type { ColorsStore } from "./colors.ts";
import type { LiveEnv } from "./load.ts";

export interface ScreenContext {
  readonly client: Client;
  readonly user: { readonly id: number; readonly name: string };
  /** The reader's highest role; what a page may hold is the server's to decide. */
  readonly role: Role;
  readonly timeZone: string;
  readonly live: LiveEnv;
  /** The address's path, e.g. "/queue/3": which project or entry is open. */
  readonly path: string;
  readonly link: (to: string) => LinkProps;
  readonly go: (path: string) => void;
  /** A read or a change was answered "nobody is signed in". */
  readonly onSignedOut: () => void;
  /** A write was refused with `step_up_required`: asks that it is you. True: send it again. */
  readonly confirm?: ConfirmStepUp;
  /** The colours and what is kept per person, read before any page is drawn. */
  readonly colors: ColorsStore;
}

/** A page: mounted when it is opened, so it reads then. Null in a data module: the page isn't connected yet and
 * the shell says so. */
export type Screen = (props: { readonly ctx: ScreenContext }) => VNode | null;
/** The Settings board is given the tiles the reader may open and draws them with what they show. */
export type BoardScreen = (props: { readonly ctx: ScreenContext; readonly pages: readonly BoardPage[] }) => VNode | null;
/** The top bar's state, a hook: it reads again every minute. */
export type ShellHook = (ctx: ScreenContext) => ShellState;

/** Where a stored picture is read from (the server checks who may, per picture). */
export const pictureSrc = (id: number): string => FILES.picture.path.replace("{id}", String(id));
