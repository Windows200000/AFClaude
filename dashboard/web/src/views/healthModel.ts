// What the Health page says, worked out from what the server knows: the whole state in one line, the
// problems in the order to deal with them, the groups of checks, who sees what, and words for times and
// sizes. The shapes follow `afclaude host check`, `afclaude runner status` and the backup list.
import type { StatusLevel } from "../theme.ts";
import { ago } from "./explain.ts";
import type { Role } from "./types.ts";

/** hostcheck.py's check names (e2e runs only by name and is not shown). */
export type CheckName = "bridge" | "kit" | "tmux" | "claude" | "logged_in" | "mcp" | "claude_version" | "doctor"
  | "usage" | "disk" | "clock" | "owner_login" | "machine" | "working_root" | "claude_config";
export type CheckStatus = "ok" | "warn" | "fail" | "skip";

export interface HostCheck {
  readonly name: CheckName;
  readonly status: CheckStatus;
}

export interface Disk {
  readonly place: "data" | "claude" | "projects";
  readonly freeBytes: number;
}

export interface Job {
  readonly name: string;
  readonly lastAt: string | null;
  readonly nextAt: string | null;
  /** Failures in a row. */
  readonly fails: number;
}

export interface HealthFacts {
  readonly now: string;
  readonly timeZone: string;
  readonly checkedAt: string;
  readonly checks: readonly HostCheck[];
  readonly disks: readonly Disk[];
  /** The settings host_disk_warn_gb and host_disk_fail_gb, in bytes. */
  readonly diskWarnBytes: number;
  readonly diskFailBytes: number;
  readonly heartbeatAt: string;
  readonly jobs: readonly Job[];
  readonly backup: { readonly at: string | null; readonly verifiedAt: string | null; readonly bytes: number;
    readonly kept: number };
  /** backup_problems, source "backup": set while the daily copy fails. */
  readonly backupProblem: { readonly since: string; readonly failures: number; readonly cause: "disk" | "other" } | null;
  /** Source "wal_archive": only set after several failures in a row (D-366). */
  readonly walProblem: { readonly since: string; readonly failures: number } | null;
  readonly walCheckedAt: string | null;
  readonly databaseBytes: number;
}

/** The runner beats every few seconds; this long without one and it is not running. */
export const HEARTBEAT_LIMIT_MS = 5 * 60_000;
/** A part that failed this often in a row is a problem; fewer usually pass by themselves. */
export const FAILS_LIMIT = 3;

export function running(facts: HealthFacts): boolean {
  return Date.parse(facts.now) - Date.parse(facts.heartbeatAt) < HEARTBEAT_LIMIT_MS;
}

export function sizeWords(bytes: number): string {
  if (bytes >= 1e9) {
    const gb = bytes / 1e9;
    return `${gb >= 10 ? Math.round(gb) : Math.round(gb * 10) / 10} GB`;
  }
  return `${Math.max(1, Math.round(bytes / 1e6))} MB`;
}

/** "now", "in 5 minutes", "in 2 days". A time already past reads "due". */
export function until(at: string, now: string): string {
  const ms = Date.parse(at) - Date.parse(now);
  if (ms < 0) return "due";
  const minutes = Math.round(ms / 60_000);
  if (minutes < 1) return "now";
  const [count, unit] = minutes < 60 ? [minutes, "minute"] : minutes < 1440 ? [Math.round(minutes / 60), "hour"]
    : [Math.round(minutes / 1440), "day"];
  return `in ${count} ${unit}${count === 1 ? "" : "s"}`;
}

export const CHECK_WORDS: Readonly<Record<CheckName, { readonly name: string; readonly what: string }>> = {
  claude: { name: "Claude Code installed", what: "Does the work. Without it nothing can start." },
  logged_in: { name: "Claude Code signed in", what: "Lets AFClaude use your plan. Signed out, nothing runs." },
  tmux: { name: "tmux", what: "Keeps each chat running on the server, also when nobody is looking." },
  bridge: { name: "Connection to the server", what: "Carries AFClaude's orders to the server. Without it nothing starts." },
  kit: { name: "AFClaude's helpers on the server", what: "The small programs AFClaude calls on the server, in the right version." },
  mcp: { name: "AFClaude inside Claude", what: "Lets a chat ask you questions and report what it did." },
  disk: { name: "Free disk space", what: "A full disk stops chats and safety copies." },
  claude_version: { name: "Claude Code version", what: "A version that is too old may not understand what AFClaude asks." },
  doctor: { name: "Claude Code's own check", what: "What Claude Code finds wrong with its own installation." },
  usage: { name: "Reading your usage", what: "AFClaude plans with it, so that your limits are left to you." },
  clock: { name: "Server clock", what: "A wrong clock would start work at the wrong hours." },
  owner_login: { name: "Your own Claude sign-in", what: "The sign-in your own chats use, so they can be continued." },
  machine: { name: "Same server as set up", what: "Catches a copy of AFClaude running on another server by mistake." },
  working_root: { name: "Folder for projects", what: "Where your projects live. AFClaude works only there." },
  claude_config: { name: "AFClaude's Claude settings", what: "Its own settings and safety rules for the chats it starts." },
};

export const DISK_WORDS: Readonly<Record<Disk["place"], string>> = {
  data: "AFClaude's data",
  claude: "Claude's folder",
  projects: "Your projects",
};

/** The background work in parts a reader can tell apart; `jobs` are the runner's job names. */
export const PARTS: readonly { readonly id: string; readonly name: string; readonly what: string;
  readonly jobs: readonly string[] }[] = [
  { id: "start", name: "Starting work", what: "Starts what is due, at the hours you set.",
    jobs: ["window_start", "dispatcher", "at", "fillup", "last_stretch", "deferred_start", "sprint"] },
  { id: "watch", name: "Watching the work", what: "Notices a chat that hangs, fills up or waits for an answer.",
    jobs: ["watch", "prompt_watch", "run_readings", "compaction", "compaction_check"] },
  { id: "usage", name: "Reading your usage", what: "So that AFClaude stops in time and leaves you your share.",
    jobs: ["sampler", "usage_review"] },
  { id: "stopped", name: "Finding stopped chats", what: "Finds chats that hit a limit, to continue them.",
    jobs: ["stall_scan"] },
  { id: "messages", name: "Messages", what: "Brings your messages to the chats and notices to your phone.",
    jobs: ["inbox", "inbox_verify", "phone_push", "proposal_alert"] },
  { id: "copies", name: "Safety copies", what: "Makes the daily copy and checks the continuous one.",
    jobs: ["backup", "wal_check"] },
  { id: "server", name: "Checking the server", what: "Runs the checks on this page.", jobs: ["host_check"] },
  { id: "upkeep", name: "Tidying up", what: "Keeps the dashboard's numbers fresh and clears out old logs.",
    jobs: ["quickview", "status_snapshot", "docs_import", "refusals_import", "prune_logs", "prune_runs"] },
];

export interface Part {
  readonly id: string;
  readonly name: string;
  readonly what: string;
  readonly lastAt: string | null;
  readonly nextAt: string | null;
  readonly fails: number;
}

export function parts(facts: HealthFacts): readonly Part[] {
  const known = new Set(PARTS.flatMap((part) => part.jobs));
  const other = facts.jobs.filter((job) => !known.has(job.name)).map((job) => job.name);
  const all = other.length === 0 ? PARTS
    : [...PARTS, { id: "other", name: "Other work", what: "Work this page has no name for yet.", jobs: other }];
  return all.flatMap((part) => {
    const jobs = facts.jobs.filter((job) => part.jobs.includes(job.name));
    if (jobs.length === 0) return [];
    const times = (pick: (job: Job) => string | null): string[] => jobs.map(pick)
      .filter((at): at is string => at !== null).sort((a, b) => Date.parse(a) - Date.parse(b));
    return [{ id: part.id, name: part.name, what: part.what, lastAt: times((job) => job.lastAt).pop() ?? null,
      nextAt: times((job) => job.nextAt)[0] ?? null, fails: Math.max(...jobs.map((job) => job.fails)) }];
  });
}

export type Group = "server" | "work" | "backups" | "database";

export interface Problem {
  readonly id: string;
  readonly level: "error" | "warn";
  readonly group: Group;
  readonly title: string;
  readonly means: string;
  readonly todo: string;
  /** Only when typing it really is the fix. */
  readonly command?: string;
}

/** What each check's failing means; a check that only warns says the same, one step calmer. */
const CHECK_PROBLEMS: Readonly<Record<CheckName, Omit<Problem, "id" | "level" | "group">>> = {
  logged_in: { title: "Claude is signed out", means: "Nothing runs until it is signed in again.",
    todo: "On the server, sign in with your Claude account, then let AFClaude work again.",
    command: "claude auth login" },
  claude: { title: "Claude Code doesn't answer", means: "Nothing can start.",
    todo: "Install Claude Code on the server, or install it again." },
  tmux: { title: "tmux doesn't work", means: "No chat can be started or looked into.",
    todo: "Install tmux on the server, or restart it while no chat is running." },
  bridge: { title: "The server can't be reached", means: "AFClaude can't start or watch anything.",
    todo: "See that the server is up and AFClaude's connection to it is still allowed." },
  kit: { title: "AFClaude's helpers are out of date", means: "Some work may fail or be skipped.",
    todo: "Run AFClaude's setup again on the server." },
  mcp: { title: "Chats can't reach AFClaude", means: "Their questions and reports don't arrive.",
    todo: "Run AFClaude's setup again on the server." },
  disk: { title: "Disk space is low", means: "When it runs out, chats stop and safety copies fail.",
    todo: "Delete what you no longer need on the server." },
  claude_version: { title: "Claude Code is too old", means: "Some of what AFClaude asks may fail.",
    todo: "Update Claude Code on the server." },
  doctor: { title: "Claude Code reports trouble with itself", means: "Chats may behave oddly.",
    todo: "Run its own check on the server and follow what it says.", command: "claude doctor" },
  usage: { title: "Your usage can't be read", means: "AFClaude can't tell how much it may use.",
    todo: "See that Claude Code is signed in, then check again." },
  clock: { title: "The server's clock is wrong", means: "Work may start at the wrong time.",
    todo: "Turn on automatic time on the server." },
  owner_login: { title: "Your own sign-in doesn't work", means: "Your own stopped chats can't be continued.",
    todo: "Sign in to Claude Code on the server with your own user.", command: "claude auth login" },
  machine: { title: "This looks like another server", means: "Two copies of AFClaude could do the same work twice.",
    todo: "If you moved AFClaude, finish the move; if not, stop the copy." },
  working_root: { title: "The folder for projects is not usable", means: "No project can be worked on.",
    todo: "See that the folder exists and belongs to AFClaude's user." },
  claude_config: { title: "AFClaude's Claude settings changed", means: "Its chats may lack their safety rules.",
    todo: "Run AFClaude's setup again on the server." },
};

/** The order to deal with them in: what stops everything first. */
const ORDER: readonly string[] = ["stopped", "logged_in", "bridge", "claude", "tmux", "disk", "backup",
  "continuous"];

function place(problem: Problem): number {
  const at = ORDER.indexOf(problem.id);
  return (problem.level === "error" ? 0 : 1000) + (at < 0 ? ORDER.length : at);
}

export function problems(facts: HealthFacts): readonly Problem[] {
  const found: Problem[] = [];
  if (!running(facts)) {
    found.push({ id: "stopped", level: "error", group: "work", title: "AFClaude's background work is not running",
      means: `Nothing starts or is watched. Last sign of life ${ago(facts.heartbeatAt, facts.now)}.`,
      todo: "Restart AFClaude on the server. Your data stays." });
  }
  for (const check of facts.checks) {
    if (check.status !== "warn" && check.status !== "fail") continue;
    found.push({ id: check.name, level: check.status === "fail" ? "error" : "warn", group: "server",
      ...CHECK_PROBLEMS[check.name] });
  }
  for (const part of parts(facts)) {
    // the safety copies speak for themselves below
    if (part.fails < FAILS_LIMIT || part.id === "copies") continue;
    found.push({ id: `part-${part.id}`, level: "warn", group: "work", title: `${part.name} keeps failing`,
      means: `It failed ${part.fails} times in a row. It goes on trying.`,
      todo: "If it is still so in an hour, restart AFClaude on the server." });
  }
  if (facts.backupProblem !== null) {
    const { since, cause } = facts.backupProblem;
    found.push({ id: "backup", level: "error", group: "backups", title: "The daily safety copy is failing",
      means: `${facts.backup.at === null ? `It has failed since ${ago(since, facts.now)}`
        : `The last good copy was made ${ago(facts.backup.at, facts.now)}`}. Work goes on, but a mistake since then could not be undone.`,
      todo: cause === "disk" ? "The disk is too full for it: delete what you no longer need."
        : "See that the server has room and is healthy. AFClaude tries again by itself." });
  } else if (facts.backup.at !== null && facts.backup.verifiedAt === null) {
    found.push({ id: "backup", level: "warn", group: "backups", title: "The last safety copy was not verified",
      means: "It was made, but nobody has seen that it can be read back.",
      todo: "Wait for tomorrow's copy. If it stays so, restart AFClaude." });
  }
  if (facts.walProblem !== null) {
    found.push({ id: "continuous", level: "error", group: "backups", title: "The continuous copy is failing",
      means: `It failed ${facts.walProblem.failures} times in a row. Until it works, only the daily copy protects you.`,
      todo: "Restart AFClaude on the server. Work goes on meanwhile." });
  }
  return found.sort((a, b) => place(a) - place(b));
}

/** D-436: whoever else may look is told only why nothing runs. */
export function seen(found: readonly Problem[], role: Role): readonly Problem[] {
  return role === "owner" ? found : found.filter((problem) => problem.id === "logged_in");
}

export interface Whole {
  readonly level: StatusLevel;
  readonly words: string;
}

export function whole(found: readonly Problem[]): Whole {
  if (found.length === 0) return { level: "ok", words: "All fine" };
  if (found.some((problem) => problem.level === "error")) {
    return { level: "error", words: "Something is broken" };
  }
  return { level: "warn", words: `${found.length} thing${found.length === 1 ? "" : "s"} to look at` };
}

/** A group's line while folded, from the problems in it. */
export function groupState(group: Group, found: readonly Problem[]): Whole {
  const own = found.filter((problem) => problem.group === group);
  if (own.length === 0) return { level: "ok", words: "fine" };
  const level = own.some((problem) => problem.level === "error") ? "error" : "warn";
  return { level, words: level === "error" ? "broken" : "look at this" };
}
