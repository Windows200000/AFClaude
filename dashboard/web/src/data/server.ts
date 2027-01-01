// Server (docs/phase6c_plan.md §4.10, §5 S11): views/server.ts over `server`. Checking again, copying, going back
// and moving say that they aren't built (phase 7b); "Install now" for the part on the server asks for the renewal
// (`server_renew`). What the server couldn't tell comes as `doubts`; each is worded here and stands against
// "All fine" (D-235).
import { Fragment, h, type VNode } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { inServerWords, type Client } from "../api/client.ts";
import type { DoubtOut, OnServerOut, ServerResponse } from "../api/types.gen.ts";
import type { ConfirmStepUp } from "../accountPage.ts";
import { ComputerGuide, GUIDE_PATH } from "../views/computerGuide.ts";
import { ago } from "../views/explain.ts";
import type { HealthFacts, Problem } from "../views/healthModel.ts";
import type { GuardState, HostPart, PartState } from "../views/hostPartModel.ts";
import { ServerPage, type ServerActions, type ServerData } from "../views/server.ts";
import type { ServerState } from "../views/serverModel.ts";
import { useLoaded } from "./load.ts";
import { UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const NOT_KNOWN = "not known";
export const NOT_BUILT = "Not built yet";
export const NOT_ASKED = "That could not be asked for. Nothing was changed.";
/** How often the page reads again while an install is asked for or running. */
export const INSTALL_MS = 10_000;

/** "3 hours ago", or "never". */
const since = (at: string | null, now: string): string => at === null ? "never" : ago(at, now);

export function doubtOf(doubt: DoubtOut, now: string): Problem {
  const when = since(doubt.since, now);
  const warn = (id: string, title: string, means: string, todo: string): Problem =>
    ({ id, level: "warn", title, means, todo });
  const restart = "If it stays so, restart AFClaude on the server.";
  switch (doubt.kind) {
    case "checks_never":
      return warn("checks", "The server checks have not run yet", "Nothing here is known to be fine.",
        `They run every hour. ${restart}`);
    case "checks_old":
      return warn("checks", "The server checks are old", `The oldest is from ${when}.`, restart);
    case "checks_skipped":
      return warn("checks", "Some checks could not run", `Not everything was looked at ${when}.`, restart);
    case "backup_none":
      return warn("backup", "No daily safety copy yet", "A mistake could not be undone.",
        `The first is made at night. ${restart}`);
    case "backup_old":
      return warn("backup", "The last safety copy is old", `It was made ${when}; a newer one should exist.`, restart);
    case "continuous_unchecked":
      return warn("continuous", "The continuous copy is not being checked",
        `It was last found working ${when}. It may have stopped.`, restart);
    case "history_unread":
      return warn("history", "Part of the history can't be read",
        "Some moments may not be there to go back to.", "Look at AFClaude's log on the server.");
    case "history_unknown":
      return warn("history", "The history is not known",
        doubt.since === null ? "It has not been read yet." : `It was last read ${when}.`, restart);
    case "disk_unknown":
      return warn("disk", "Free space is not known",
        doubt.since === null ? "It has not been read yet." : `It was last read ${when}.`, restart);
  }
}

function partState(part: OnServerOut["part"]): PartState {
  const version = part.version ?? 0;
  const installed = part.installed ?? 0;
  const command = part.command === null ? {} : { command: part.command };
  switch (part.state) {
    case "current": return { state: "current", version };
    case "ready": return { state: "ready", version, installed };
    case "available":
      return { state: "available", environment: part.environment ?? "other", version, installed, ...command };
    case "installing": return { state: "installing", since: part.at };
    case "failed":
      return { state: "failed", at: part.at, reason: part.reason ?? NOT_KNOWN, installed, ...command,
        // a repair line with no way to press: the old version is not running either
        lost: part.command?.includes("ln -sfn") ?? false };
    case "old": return { state: "old", ...command };
    case "newer": return { state: "newer", command: part.command ?? "" };
    case "silent": return { state: "silent", reason: part.reason ?? NOT_KNOWN, lastAt: part.at };
    case "cannot": return { state: "cannot", reason: part.reason ?? NOT_KNOWN, command: part.command ?? "" };
    case "broken": return { state: "broken" };
    case "unknown": return { state: "unknown", lastAt: part.at };
    case "unmanaged": return { state: "unmanaged" };
  }
}

function guardState(guard: OnServerOut["guard"]): GuardState {
  switch (guard.state) {
    case "on":
      return { state: "on", lastAt: guard.last_at ?? "", ...(guard.limit_mb === null ? {}
        : { limitGb: Math.round(guard.limit_mb / 102.4) / 10 }) };
    case "down": return { state: "down", reason: guard.reason ?? NOT_KNOWN };
    case "idle": return { state: "idle" };
    case "needsUpdate": return { state: "needsUpdate" };
    case "unmanaged": return { state: "unmanaged" };
    case "unknown": return { state: "unknown" };
  }
}

export function hostPart(host: OnServerOut): HostPart {
  return { platform: host.platform, part: partState(host.part), guard: guardState(host.guard),
    asked: host.asked, ...(host.said === null ? {} : { said: host.said }) };
}

/** Ask for the renewal, confirming who you are when the server wants it. Null: done or called off; else what to say. */
export async function askRenew(client: Client, confirm: ConfirmStepUp | undefined, signal: AbortSignal,
    onSignedOut: () => void): Promise<string | null> {
  let result = await client.api.server_renew(null);
  if (!result.ok && result.code === "step_up_required" && confirm !== undefined) {
    if (!await confirm(result, signal)) return null;
    result = await client.api.server_renew(null);
  }
  if (result.ok) return null;
  if (result.code === "unauthenticated") {
    onSignedOut();
    return null;
  }
  return result.code === "conflict" && inServerWords(result) ? result.message : NOT_ASKED;
}

export function serverState(read: ServerResponse, timeZone: string): ServerState {
  const doubts = read.doubts.map((doubt) => doubtOf(doubt, read.now));
  const note = doubts.find((doubt) => doubt.id === "history");
  const facts: HealthFacts = {
    now: read.now, timeZone, checkedAt: read.checked_at, checks: read.checks,
    disks: read.disks.map((disk) => ({ place: disk.place, freeBytes: disk.free_bytes })),
    diskWarnBytes: read.disk_warn_bytes, diskFailBytes: read.disk_fail_bytes, heartbeatAt: read.heartbeat_at,
    jobs: read.jobs.map((job) => ({ name: job.name, lastAt: job.last_at, nextAt: job.next_at, fails: job.fails })),
    backup: { at: read.backup.at, verifiedAt: read.backup.verified_at, bytes: read.backup.bytes,
      kept: read.backup.kept },
    backupProblem: read.backup_problem === null ? null : { since: read.backup_problem.since,
      failures: read.backup_problem.failures, cause: read.backup_problem.cause },
    walProblem: read.wal_problem === null ? null
      : { since: read.wal_problem.since, failures: read.wal_problem.failures },
    walCheckedAt: read.wal_checked_at, databaseBytes: read.database_bytes, doubts,
    checksOld: read.doubts.some((doubt) => doubt.kind === "checks_old"),
    onServer: { platform: read.host.platform, part: read.host.part.state },
  };
  return {
    facts, checking: false, checkFailed: false, host: hostPart(read.host),
    // no table or setting holds a name for the server
    name: NOT_BUILT,
    version: read.version === null ? NOT_KNOWN : read.version.slice(0, 12),
    projectsFolder: read.projects_folder ?? NOT_KNOWN,
    dataFolder: read.data_folder ?? NOT_BUILT,
    copies: read.copies.map((copy) => ({ id: copy.id, at: copy.at, tier: copy.tier, bytes: copy.bytes })),
    copying: read.copying,
    historyFrom: read.history_from,
    gaps: read.gaps.map((gap) => ({ from: gap.start, to: gap.end ?? read.now })),
    // no move can be started here, and a server that has moved away serves no page
    move: { phase: "none" }, movedAt: null, repositories: [],
    claudeVersion: read.claude_version ?? NOT_KNOWN,
    ...(note === undefined ? {} : { historyNote: `${note.title}. ${note.means}` }),
    computers: read.computers.map((computer) => ({ id: String(computer.id), name: computer.name,
      lastSeen: computer.last_seen_at })),
  };
}

function View(props: { readonly ctx: ScreenContext; readonly read: ServerResponse; readonly reload: () => void }) {
  const { ctx, read, reload } = props;
  const [said, setSaid] = useState<string | null>(null);
  const no = (): void => setSaid(UNBUILT);
  const sending = useRef(false);
  const gone = useRef(new AbortController());
  useEffect(() => () => gone.current.abort(), []);
  const waiting = read.host.asked || read.host.part.state === "installing";
  useEffect(() => waiting ? ctx.live.every(INSTALL_MS, () => {
    if (ctx.live.visible()) reload();
  }) : undefined, [waiting]);
  const install = (): void => {
    if (sending.current) return;
    sending.current = true;
    setSaid(null);
    void askRenew(ctx.client, ctx.confirm, gone.current.signal, ctx.onSignedOut).then((problem) => {
      sending.current = false;
      if (gone.current.signal.aborted) return;
      setSaid(problem);
      reload();
    });
  };
  const actions: ServerActions = { check: no, copyNow: no, install, look: async () => [],
    rollback: async () => {
      no();
      return false;
    }, makeMove: no, download: no, guide: () => ctx.go(GUIDE_PATH), reload };
  return h(Fragment, null, [
    said === null ? null : h("p", { key: "said", className: "unbuilt", role: "status" }, said),
    h(ServerPage, { key: "server", data: { load: "ok", ...serverState(read, ctx.timeZone) }, actions }),
  ]);
}

/** The guide for another computer. Making its one-time code is a write (phase 7). */
function Guide(props: { readonly ctx: ScreenContext }) {
  const [said, setSaid] = useState<string | null>(null);
  return h(ComputerGuide, { address: globalThis.location?.origin ?? "<this dashboard's address>", code: null,
    said, manages: false, onCode: () => setSaid(UNBUILT), back: props.ctx.link("/host") });
}

function ServerScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const page = props.ctx.path === GUIDE_PATH ? Guide : ServerHealth;
  return h(Fragment, null, h(page, { ctx: props.ctx }));
}

function ServerHealth(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => ctx.client.api.server(null),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { ctx, read: loaded.value, reload }));
  // the page draws its own loading and failed states
  const data: ServerData = { load: loaded.load };
  const idle = (): void => undefined;
  return h(Fragment, null, h(ServerPage, { data, actions: { check: idle, copyNow: idle, install: idle,
    look: async () => [],
    rollback: async () => false, makeMove: idle, download: idle, reload } }));
}

export const screen: Screen | null = ServerScreen;
