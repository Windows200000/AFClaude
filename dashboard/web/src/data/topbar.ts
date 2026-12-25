// The top bar's state (docs/phase6c_plan.md §3.7, S3): `topbar`, read when the app opens and again every
// minute while the tab is visible. A read that fails shows as a problem, never what an earlier one brought.
import type { TopBarResponse } from "../api/types.gen.ts";
import { formatAge } from "../format.ts";
import { PLACEHOLDER_STATE, type ShellState } from "../shell.ts";
import type { Role } from "../views/types.ts";
import { REFRESH_MS, useLoaded, type Loaded } from "./load.ts";
import type { ScreenContext, ShellHook } from "./screen.ts";

const WHY: Readonly<Record<NonNullable<TopBarResponse["why"]>, string>> = {
  signed_out: "Claude is signed out, so nothing runs.",
  stopped_on_error: "AFClaude stopped itself after an error.",
  runner_silent: "AFClaude's background service has stopped reporting.",
  state_unread: "What AFClaude is doing right now could not be read.",
};

export const UNREAD = "The state of AFClaude could not be loaded. It is tried again within a minute.";

export function topBarState(loaded: Loaded<TopBarResponse>, role: Role, now: string): ShellState {
  if (loaded.load === "loading") return { ...PLACEHOLDER_STATE, role };
  if (loaded.load === "failed") return { ...PLACEHOLDER_STATE, role, runner: "problem", why: UNREAD };
  const bar = loaded.value;
  return {
    ready: true,
    role,
    paused: bar.paused,
    runner: bar.runner,
    inboxCount: bar.for_you,
    canPause: bar.can_pause,
    backupFailing: bar.backup_failing_since === null ? null : formatAge(bar.backup_failing_since, now),
    ...(bar.why === null ? {} : { why: WHY[bar.why] }),
  };
}

function useTopBar(ctx: ScreenContext): ShellState {
  const [loaded] = useLoaded(() => ctx.client.api.topbar(null),
    { env: ctx.live, every: REFRESH_MS, onSignedOut: ctx.onSignedOut });
  return topBarState(loaded, ctx.role, new Date(ctx.live.now()).toISOString());
}

export const useShellState: ShellHook = useTopBar;
