// Every page's adapter, once (docs/phase6c_plan.md §3.4): app.ts takes them from here, so a page step changes
// its own data module only.
import { h } from "preact";
import type { ShellProps } from "../shell.ts";
import * as chats from "./chats.ts";
import * as decisions from "./decisions.ts";
import * as history from "./history.ts";
import * as home from "./home.ts";
import * as hours from "./hours.ts";
import * as people from "./people.ts";
import * as postbox from "./postbox.ts";
import * as priority from "./priority.ts";
import * as projects from "./projects.ts";
import * as prompts from "./prompts.ts";
import type { BoardScreen, Screen, ScreenContext, ShellHook } from "./screen.ts";
import * as server from "./server.ts";
import * as settings from "./settings.ts";
import * as signin from "./signin.ts";
import * as topbar from "./topbar.ts";

/** The shell's places a screen fills (ShellProps). */
export type Page = "home" | "projects" | "priority" | "chats" | "decisions" | "settings" | "hours" | "colors"
  | "people" | "prompts" | "audit" | "server" | "signin";

export interface Screens {
  readonly pages: Readonly<Record<Page, Screen | null>>;
  readonly board: BoardScreen | null;
  readonly shell: ShellHook | null;
  readonly postbox: postbox.PostboxHook | null;
}

export const SCREENS: Screens = {
  pages: {
    home: home.screen,
    projects: projects.screen,
    priority: priority.screen,
    chats: chats.screen,
    decisions: decisions.screen,
    settings: settings.screen,
    hours: hours.screen,
    colors: projects.colors,
    people: people.screen,
    prompts: prompts.screen,
    audit: history.screen,
    server: server.screen,
    signin: signin.screen,
  },
  board: settings.board,
  shell: topbar.useShellState,
  postbox: postbox.usePost,
};

/** What the shell is given: a connected page's screen, and nothing for the others. */
export function shellViews(screens: Screens, ctx: ScreenContext):
    Pick<ShellProps, Page | "boardPage"> {
  const { board } = screens;
  return {
    ...Object.fromEntries(Object.entries(screens.pages).flatMap(([page, screen]) =>
      screen === null ? [] : [[page, h(screen, { ctx })]])),
    ...(board === null ? {} : { boardPage: (pages) => h(board, { ctx, pages }) }),
  };
}
