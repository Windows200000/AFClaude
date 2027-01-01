// The Server page's verdict, worked out from what the server knows: the problems in the order to deal with
// them, each with its fix, and words for sizes. The shapes follow `afclaude host check`, `afclaude runner
// status` and the backup list.
import { ago } from "./explain.ts";

/** hostcheck.py's check names (e2e runs only by name and is not shown). */
export type CheckName = "bridge" | "kit" | "tmux" | "claude" | "logged_in" | "mcp" | "claude_version" | "doctor"
  | "usage" | "disk" | "clock" | "owner_login" | "machine" | "working_root" | "claude_config"
  | "memory";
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
  /** Null: the checks never ran. */
  readonly checkedAt: string | null;
  readonly checks: readonly HostCheck[];
  readonly disks: readonly Disk[];
  /** The settings host_disk_warn_gb and host_disk_fail_gb, in bytes. */
  readonly diskWarnBytes: number;
  readonly diskFailBytes: number;
  /** Null: the background work never reported. */
  readonly heartbeatAt: string | null;
  readonly jobs: readonly Job[];
  readonly backup: { readonly at: string | null; readonly verifiedAt: string | null; readonly bytes: number;
    readonly kept: number };
  /** backup_problems, source "backup": set while the daily copy fails. */
  readonly backupProblem: { readonly since: string; readonly failures: number; readonly cause: "disk" | "other" } | null;
  /** Source "wal_archive": only set after several failures in a row (D-366). */
  readonly walProblem: { readonly since: string; readonly failures: number } | null;
  readonly walCheckedAt: string | null;
  /** Null: not known. */
  readonly databaseBytes: number | null;
  /** Parts that were never looked at, are old or can't be read: none of them counts as fine (D-235). */
  readonly doubts?: readonly Problem[];
  /** How the part on the server and its memory protection stand, so the cards say what the section below says. */
  readonly onServer?: { readonly platform: "docker" | "coolify" | "kubernetes"; readonly part: string };
  /** The stored check results are too old to stand as fine. */
  readonly checksOld?: boolean;
}

/** The runner beats every few seconds; this long without one and it is not running. */
export const HEARTBEAT_LIMIT_MS = 5 * 60_000;
/** A part that failed this often in a row is a problem; fewer usually pass by themselves. */
export const FAILS_LIMIT = 3;

export function running(facts: HealthFacts): boolean {
  return facts.heartbeatAt !== null && Date.parse(facts.now) - Date.parse(facts.heartbeatAt) < HEARTBEAT_LIMIT_MS;
}

export function sizeWords(bytes: number): string {
  if (bytes >= 1e9) {
    const gb = bytes / 1e9;
    return `${gb >= 10 ? Math.round(gb) : Math.round(gb * 10) / 10} GB`;
  }
  return `${Math.max(1, Math.round(bytes / 1e6))} MB`;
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
  memory: { name: "Memory protection", what: "Stops a command of Claude's from using up the server's memory." },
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
    jobs: ["window_start", "dispatcher", "at", "fillup", "last_stretch", "deferred_start", "sprint", "pace"] },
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

export interface Problem {
  readonly id: string;
  readonly level: "error" | "warn";
  readonly title: string;
  readonly means: string;
  readonly todo: string;
  /** Only when typing it really is the fix. */
  readonly command?: string;
}

/** What each check's failing means; a check that only warns says the same, one step calmer. */
const CHECK_PROBLEMS: Readonly<Record<CheckName, Omit<Problem, "id" | "level">>> = {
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
  memory: { title: "The memory protection is not fully on", means: "A command that runs away could freeze the server.",
    todo: "Update AFClaude's part on the server; if that changes nothing, restart the server." },
  working_root: { title: "The folder for projects is not usable", means: "No project can be worked on.",
    todo: "See that the folder exists and belongs to AFClaude's user." },
  claude_config: { title: "AFClaude's Claude settings changed", means: "Its chats may lack their safety rules.",
    todo: "Run AFClaude's setup again on the server." },
};

/** The part on the server and its memory protection are said by their own section: these two cards agree with it. */
function onServerWords(name: CheckName, facts: HealthFacts): Partial<Omit<Problem, "id" | "level">> {
  const on = facts.onServer;
  if (on === undefined) return {};
  if (name === "memory" && on.platform === "kubernetes") {
    return { title: "The memory protection is not managed here",
      todo: "Set resources.limits.memory for AFClaude's containers in Kubernetes." };
  }
  if (name !== "kit") return {};
  const below = "See Part on the server below.";
  if (on.part === "failed") return { title: "The update on the server failed", todo: below };
  if (on.part === "old") return { title: "AFClaude's helpers are too old", means: "No new chats start.", todo: below };
  if (on.part === "newer" || on.part === "cannot") return { todo: below };
  return {};
}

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
    found.push({ id: "stopped", level: "error", title: "AFClaude's background work is not running",
      means: `Nothing starts or is watched. ${facts.heartbeatAt === null ? "It has never reported."
        : `Last sign of life ${ago(facts.heartbeatAt, facts.now)}.`}`,
      todo: "Restart AFClaude on the server. Your data stays." });
  }
  for (const check of facts.checks) {
    if (check.status !== "warn" && check.status !== "fail") continue;
    found.push({ id: check.name, level: check.status === "fail" ? "error" : "warn",
      ...CHECK_PROBLEMS[check.name], ...onServerWords(check.name, facts) });
  }
  for (const part of parts(facts)) {
    // the safety copies speak for themselves below
    if (part.fails < FAILS_LIMIT || part.id === "copies") continue;
    found.push({ id: `part-${part.id}`, level: "warn", title: `${part.name} keeps failing`,
      means: `It failed ${part.fails} times in a row. It goes on trying.`,
      todo: "If it is still so in an hour, restart AFClaude on the server." });
  }
  if (facts.backupProblem !== null) {
    const { since, cause } = facts.backupProblem;
    found.push({ id: "backup", level: "error", title: "The daily safety copy is failing",
      means: `${facts.backup.at === null ? `It has failed since ${ago(since, facts.now)}`
        : `The last good copy was made ${ago(facts.backup.at, facts.now)}`}. Work goes on, but a mistake since then could not be undone.`,
      todo: cause === "disk" ? "The disk is too full for it: delete what you no longer need."
        : "See that the server has room and is healthy. AFClaude tries again by itself." });
  } else if (facts.backup.at !== null && facts.backup.verifiedAt === null) {
    found.push({ id: "backup", level: "warn", title: "The last safety copy was not verified",
      means: "It was made, but nobody has seen that it can be read back.",
      todo: "Wait for tomorrow's copy. If it stays so, restart AFClaude." });
  }
  if (facts.walProblem !== null) {
    found.push({ id: "continuous", level: "error", title: "The continuous copy is failing",
      means: `It failed ${facts.walProblem.failures} times in a row. Until it works, only the daily copy protects you.`,
      todo: "Restart AFClaude on the server. Work goes on meanwhile." });
  }
  // what is already said as a problem is not said a second time as unknown
  found.push(...(facts.doubts ?? []).filter((doubt) => !found.some((problem) => problem.id === doubt.id)));
  return found.sort((a, b) => place(a) - place(b));
}
